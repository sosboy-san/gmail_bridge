"""Build the packaged V2 context, test the resulting OCI archives, and publish by digest."""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

IMAGE = "docker.io/sosboy/gmail-bridge"
SUFFIXES = {"api": "", "gateway": "-gateway", "pocket-id": "-pocket-id",
            "sender": "-sender", "receiver": "-receiver"}
ARCHES = ("amd64", "arm64")
VERSION = re.compile(r"2\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:beta|rc)\.[1-9][0-9]*)?")
BETA1_REVISION = "eb66d956a554196b790f4b760e997d952df9c614"
IMMUTABLE_RULE = r"^2\.[0-9]+\.[0-9]+(-(beta|rc)\.[0-9]+)?(-(gateway|pocket-id|sender|receiver))?$"
HUB_REPOSITORY = "https://hub.docker.com/v2/namespaces/sosboy/repositories/gmail-bridge"


def load(path):
    return json.loads(path.read_bytes())


def run(*command, **options):
    return subprocess.run(command, check=True, **options)


def image_tags(version):
    if not VERSION.fullmatch(version):
        raise ValueError(f"Invalid V2 version: {version}")
    return {name: IMAGE + ":" + version + suffix for name, suffix in SUFFIXES.items()}


def build_plan(server, version, revision):
    expected = image_tags(version)
    if load(server / "REVIEW.json")["version"] != version:
        raise ValueError("Server metadata does not match the selected release version")
    local_compose = load(server / "compose.json")
    hub_compose = load(server / "compose.hub.json")
    local = local_compose.pop("services")
    hub = hub_compose.pop("services")
    if set(local) != set(expected) or set(hub) != set(expected):
        raise ValueError("The two Compose files must define the five V2 services")
    if local_compose != hub_compose:
        raise ValueError("Compose networks, volumes or project options differ")
    context = server / "context"
    manifest = load(server / "SOURCE_MANIFEST.json")["context"]
    actual = {p.relative_to(context).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in context.rglob("*") if p.is_file()}
    if actual.keys() != manifest.keys():
        raise ValueError("Generated context file list differs from SOURCE_MANIFEST.json")
    if actual != manifest and (version, revision) != ("2.0.0-beta.1", BETA1_REVISION):
        raise ValueError("Generated context differs from SOURCE_MANIFEST.json")
    if actual != manifest:
        print("Using exact historical beta.1 Git checkout despite its legacy manifest hash discrepancies.")
    plan = {}
    for name, image in expected.items():
        if hub[name].get("image", "").removeprefix("docker.io/") != image.removeprefix("docker.io/"):
            raise ValueError(f"Wrong Compose Hub tag for {name}; regenerate distribution for this tag")
        if ({key: value for key, value in local[name].items() if key != "build"} !=
                {key: value for key, value in hub[name].items() if key != "image"}):
            raise ValueError(f"Different runtime configuration for {name} in the two Compose files")
        spec = local[name]["build"]
        if (set(spec) - {"context", "dockerfile", "target"} or spec["context"] != "./context"
                or spec["dockerfile"] not in manifest):
            raise ValueError(f"Unsupported generated build definition: {name}")
        plan[name] = [str(context / spec["dockerfile"]), spec.get("target")]
    return context, plan


def archive(directory, name):
    return "oci-archive:" + str(directory / f"{name}.tar")


def manifest_digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def candidate_digests(directory):
    result = {}
    for name in SUFFIXES:
        raw = run("skopeo", "inspect", "--raw", archive(directory, name), capture_output=True).stdout
        manifests = json.loads(raw)["manifests"]
        platforms = sorted((item["platform"]["os"], item["platform"]["architecture"])
                           for item in manifests)
        if platforms != [("linux", arch) for arch in ARCHES]:
            raise RuntimeError(f"Unexpected OCI platforms for {name}: {platforms}")
        result[name] = manifest_digest(raw)
    return result


def build(server, directory, version, revision):
    context, plan = build_plan(server, version, revision)
    for name, (dockerfile, target) in plan.items():
        target_args = ["--target", target] if target else []
        run("docker", "buildx", "build", "--platform", "linux/amd64,linux/arm64",
            "--provenance=false", "--sbom=false", "--file", dockerfile, *target_args,
            "--label", f"org.opencontainers.image.version={version}",
            "--label", f"org.opencontainers.image.revision={revision}",
            "--output", f"type=oci,dest={directory / (name + '.tar')}", str(context))


def wait_for(command, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError(f"Smoke check timed out: {command}")


def check_workers(compose, *, before_setup=False):
    after = time.time()
    receive = (
        "import json,time; d=json.load(open('/data/control/worker-receiver.json')); "
        f"assert {after!r}<d['checked_at']<=time.time() and d['phase']=='SETUP_WAITING'; "
    )
    if before_setup:
        receive += "from pathlib import Path; assert not any(Path('/data/install').iterdir()); "
    wait_for((*compose, "exec", "-T", "receiver", "python", "-c", receive))
    wait_for((*compose, "exec", "-T", "sender", "python", "-c",
              "from pathlib import Path; from phase3.fresh_send import run_fresh_sender; "
              "assert b'--role\\0sender\\0' in Path('/proc/1/cmdline').read_bytes()"))


def installation_id(compose):
    return run(*compose, "exec", "-T", "api", "python", "-c",
               "import json; print(json.load(open('/data/install/installation-id.json'))['id'])",
               text=True, capture_output=True).stdout.strip()


def check_api(compose):
    wait_for((*compose, "exec", "-T", "gateway", "wget", "-q", "-O", "/dev/null",
              "http://127.0.0.1:8080/setup/"))


def worker_starts(compose):
    return [run("docker", "inspect", "--format", "{{.Id}} {{.State.StartedAt}}",
                run(*compose, "ps", "-q", role, text=True, capture_output=True).stdout.strip(),
                text=True, capture_output=True).stdout.strip()
            for role in ("sender", "receiver")]


def check_startup_recovery(compose, arch):
    # Start the workers before any API process, with the same empty data volume.
    run(*compose, "up", "-d", "--no-build", "sender", "receiver")
    check_workers(compose, before_setup=True)
    starts = worker_starts(compose)
    run(*compose, "up", "-d", "--no-build")
    check_api(compose)
    check_workers(compose)
    identity = installation_id(compose)
    if not identity or starts != worker_starts(compose):
        raise RuntimeError("Workers restarted during initial API startup")
    print(f"PASS linux/{arch}: delayed API, workers recovered without restart")

    run(*compose, "stop", "api")
    check_workers(compose)
    run(*compose, "start", "api")
    check_api(compose)
    if identity != installation_id(compose) or starts != worker_starts(compose):
        raise RuntimeError("API restart changed identity or restarted a worker")
    print(f"PASS linux/{arch}: API-only restart, original workers and state")

    run(*compose, "down", "--volumes")
    run(*compose, "up", "-d", "--no-build")
    check_api(compose)
    check_workers(compose)
    identity = installation_id(compose)
    if not identity:
        raise RuntimeError("Concurrent startup did not initialize the volume")
    print(f"PASS linux/{arch}: concurrent cold startup on empty volumes")

    # Model abrupt host shutdown and Docker starting the stack from the same disks.
    run(*compose, "kill")
    run(*compose, "down")
    run(*compose, "up", "-d", "--no-build")
    check_api(compose)
    check_workers(compose)
    if identity != installation_id(compose):
        raise RuntimeError("Restart on persistent volumes replaced installation state")
    print(f"PASS linux/{arch}: simulated host restart on persistent volumes")


def smoke(server, directory, arch, revision):
    compose_config = load(server / "compose.json")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        # Import the tested platform from each exact archive, without a registry.
        for name, service in compose_config["services"].items():
            tag = f"gmb-v2-ci/{name}:{arch}"
            tar = path / f"{name}.tar"
            run("skopeo", "--override-os", "linux", "--override-arch", arch, "copy",
                archive(directory, name), f"docker-archive:{tar}:{tag}")
            run("docker", "load", "-i", str(tar))
            tar.unlink()
            actual = run("docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}",
                         tag, text=True, capture_output=True).stdout.strip()
            if actual != f"linux/{arch}":
                raise RuntimeError(f"Loaded wrong platform for {name}: {actual}")
            del service["build"]
            service.update(image=tag, platform=f"linux/{arch}", pull_policy="never", restart="no")
        del compose_config["services"]["gateway"]["ports"]
        compose_config["networks"]["authorization"]["internal"] = True
        compose_file = path / "compose.json"
        compose_file.write_text(json.dumps(compose_config), encoding="utf-8")
        project = f"gmb-v2-ci-{arch}-{path.name.lower().replace('_', '-')}"
        compose = ("docker", "compose", "-p", project, "-f", str(compose_file))
        try:
            run(*compose, "config", "--quiet")
            if revision == BETA1_REVISION:
                # The original published tag remains available for verification.
                run(*compose, "up", "-d", "--no-build", "gateway", "pocket-id", "api")
                check_api(compose)
                run(*compose, "up", "-d", "--no-build", "sender", "receiver")
                check_workers(compose)
            else:
                check_startup_recovery(compose, arch)
            run(*compose, "exec", "-T", "api", "python", "-c",
                "from pathlib import Path; Path('/run/setup/pocket-origin').write_text('https://bridge.test')")
            wait_for((*compose, "exec", "-T", "pocket-id", "wget", "-q", "-O", "/dev/null",
                      "http://127.0.0.1:1411/.well-known/jwks.json"))
            print(f"PASS linux/{arch}: gateway, API, sender, receiver, Pocket ID")
        except (RuntimeError, subprocess.CalledProcessError):
            logs = subprocess.run([*compose, "logs", "--tail", "35"], check=False,
                                  capture_output=True, text=True).stdout
            for line in logs.splitlines():
                if "BRIDGE_INITIAL_PASSWORD=" not in line:
                    print(line)
            raise
        finally:
            run(*compose, "down", "--volumes")


def missing_images(digests, observed):
    conflicts = [name for name in SUFFIXES if observed[name] not in (None, digests[name])]
    if conflicts:
        raise RuntimeError(f"Existing immutable Docker Hub tags differ: {', '.join(conflicts)}")
    return [name for name in SUFFIXES if observed[name] is None]


def remote_digest(image):
    result = subprocess.run(["skopeo", "inspect", "--raw", f"docker://{image}"],
                            capture_output=True, check=False)
    if result.returncode == 0:
        return manifest_digest(result.stdout)
    if re.search(rb': manifest unknown(?:[:"\s]|$)', result.stderr):
        return None
    raise RuntimeError(result.stderr.decode(errors="replace").strip())


def require_hub_immutability():
    with urlopen(HUB_REPOSITORY, timeout=15) as response:
        settings = json.load(response)["immutable_tags_settings"]
    if not settings["enabled"] or IMMUTABLE_RULE not in settings["rules"]:
        raise RuntimeError("Enable the documented V2-only immutable tag rule on Docker Hub before publication")


def publish(directory, version, revision):
    tags = image_tags(version)
    verified = load(directory / "verified.json")
    digests = candidate_digests(directory)
    if verified != {"version": version, "revision": revision, "digests": digests}:
        raise RuntimeError("The artifacts do not match the tested release")
    missing = missing_images(digests, {name: remote_digest(tag) for name, tag in tags.items()})
    if missing:
        require_hub_immutability()
    for name in missing:
        # Recheck each destination immediately before the non-conditional registry write.
        current = remote_digest(tags[name])
        if current == digests[name]:
            continue
        if current is not None:
            raise RuntimeError(f"Destination changed before upload: {tags[name]}")
        run("skopeo", "copy", "--all", "--preserve-digests",
            archive(directory, name), f"docker://{tags[name]}")
        if remote_digest(tags[name]) != digests[name]:
            raise RuntimeError(f"Digest verification failed: {tags[name]}")
    for name, tag in tags.items():
        if remote_digest(tag) != digests[name]:
            raise RuntimeError(f"Final digest verification failed: {tag}")
        print(tag, digests[name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify", "publish"))
    parser.add_argument("--server", type=Path)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    image_tags(args.version)
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("Expected a full Git commit SHA")
    if args.command == "publish":
        publish(args.artifacts, args.version, args.revision)
        return
    if args.server is None:
        parser.error("--server is required for verification")
    args.artifacts.mkdir()
    build(args.server, args.artifacts, args.version, args.revision)
    digests = candidate_digests(args.artifacts)
    for arch in ARCHES:
        smoke(args.server, args.artifacts, arch, args.revision)
    data = {"version": args.version, "revision": args.revision, "digests": digests}
    (args.artifacts / "verified.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import docker_publish_v2 as release  # noqa: E402


class TagPolicyTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required to run the actual workflow script")
    def test_github_and_python_tag_policies_agree(self):
        workflow = (ROOT / ".github/workflows/docker-publish-v2.yml").read_text()
        self.assertIn("tags: ['v2.*']", workflow)
        self.assertIn("default: false", workflow)
        self.assertIn("environment: dockerhub-v2", workflow)
        self.assertIn("group: docker-release-v2\n", workflow)
        block = workflow.split("script: |\n", 1)[1].split("\n  verify:", 1)[0]
        selected = release.BETA1_REVISION
        good = ("v2.0.0-beta.1", "v2.0.0-rc.1", "v2.0.0", "v2.14.5")
        bad = ("main", "v1.9.1", "v3.0.0", "v2.00.1", "v2.0.0-beta.0", "v2.0.0-rc.01",
               "v2.0.0-beta.1+build", "v2.0.0-beta.1-sender", "v2.0.0-beta.1\n")
        cases = [(tag, event, False, False) for tag in (*good, *bad, "v2.9.9")
                 for event in ("push", "workflow_dispatch")]
        cases += [(good[0], "workflow_dispatch", True, reviewers) for reviewers in (False, True)]
        for tag, event, publish, reviewers in cases:
            with self.subTest(tag=tag, event=event, publish=publish, reviewers=reviewers):
                fixture = json.dumps({"tag": tag, "sha": selected, "event": event,
                                      "exists": tag != "v2.9.9", "publish": publish,
                                      "reviewers": reviewers})
                script = f"""
const f = {fixture};
process.env.PUBLISH_REQUESTED = String(f.publish);
const context = {{eventName: f.event, ref: f.event === 'push' ? 'refs/tags/' + f.tag : 'refs/heads/main',
  payload: {{inputs: {{tag: f.tag}}}}, repo: {{}}}};
const github = {{rest: {{repos: {{listTags: {{}}, getEnvironment: async () => ({{
  data: {{protection_rules: f.reviewers ? [{{type:'required_reviewers',reviewers:[{{}}]}}] : []}}
}})}}}}, paginate: async () => f.exists
  ? [{{name:'v2.99.0',commit:{{sha:'0'.repeat(40)}}}}, {{name:f.tag,commit:{{sha:f.sha}}}}] : []}};
const result = {{}};
const core = {{setOutput: (name, value) => result[name] = value}};
(async () => {{
  try {{ {block}; console.log(JSON.stringify(result)); }}
  catch {{ console.log('{{"rejected":true}}'); }}
}})();
"""
                result = subprocess.check_output(["node", "-e", script], text=True)
                accepted = tag in good and (not publish or reviewers)
                expected = {"version": tag[1:], "sha": selected} if accepted else {"rejected": True}
                self.assertEqual(json.loads(result), expected)
                if tag in bad:
                    with self.assertRaises(ValueError):
                        release.image_tags(tag.removeprefix("v"))

    def test_exact_five_names_for_beta_rc_and_stable(self):
        for version in ("2.0.0-beta.1", "2.0.0-rc.2", "2.0.0"):
            expected = [f"docker.io/sosboy/gmail-bridge:{version}{suffix}"
                        for suffix in ("", "-gateway", "-pocket-id", "-sender", "-receiver")]
            self.assertEqual(list(release.image_tags(version).values()), expected)


class ComposeTest(unittest.TestCase):
    def test_build_definition_and_hub_tag_alignment(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp)
            context = server / "context"
            context.mkdir()
            local = {}
            hub = {}
            manifest = {}
            for role, image in release.image_tags("2.0.0").items():
                filename = f"{role}.Dockerfile"
                source = b"FROM scratch\n"
                (context / filename).write_bytes(source)
                manifest[filename] = hashlib.sha256(source).hexdigest()
                local[role] = {"build": {"context": "./context", "dockerfile": filename,
                                         "target": role}}
                hub[role] = {"image": image.removeprefix("docker.io/")}
            (server / "SOURCE_MANIFEST.json").write_text(json.dumps({"context": manifest}))
            (server / "compose.json").write_text(json.dumps({"services": local}))
            (server / "REVIEW.json").write_text(json.dumps({"version": "2.0.0"}))
            hub_file = server / "compose.hub.json"
            hub_file.write_text(json.dumps({"services": hub}))
            _, plan = release.build_plan(server, "2.0.0", "a" * 40)
            self.assertEqual(plan["receiver"], [str(context / "receiver.Dockerfile"), "receiver"])
            with self.assertRaisesRegex(ValueError, "Server metadata"):
                release.build_plan(server, "2.0.1", "a" * 40)
            hub["receiver"]["restart"] = "no"
            hub_file.write_text(json.dumps({"services": hub}))
            with self.assertRaisesRegex(ValueError, "Different runtime configuration"):
                release.build_plan(server, "2.0.0", "a" * 40)
            del hub["receiver"]["restart"]
            hub["receiver"]["image"] = "sosboy/gmail-bridge:latest"
            hub_file.write_text(json.dumps({"services": hub}))
            with self.assertRaisesRegex(ValueError, "Wrong Compose Hub tag"):
                release.build_plan(server, "2.0.0", "a" * 40)

    def test_packaged_release_context(self):
        server = ROOT / "v2/server"
        review = server / "REVIEW.json"
        if not review.is_file():
            self.skipTest("Requires a packaged release context")
        version = json.loads(review.read_bytes())["version"]
        revision = release.BETA1_REVISION if version == "2.0.0-beta.1" else "a" * 40
        _, plan = release.build_plan(server, version, revision)
        self.assertEqual({name: (Path(path).name, target) for name, (path, target) in plan.items()}, {
            "api": ("Dockerfile", "api"), "sender": ("Dockerfile", "sender"),
            "receiver": ("Dockerfile", "receiver"), "gateway": ("Dockerfile.gateway", None),
            "pocket-id": ("Dockerfile.pocket", None),
        })


class PublicationTest(unittest.TestCase):
    def test_partial_publish_and_conflict(self):
        digests = {name: f"test-{name}" for name in release.SUFFIXES}
        observed = {**digests, "sender": None, "receiver": None}
        self.assertEqual(release.missing_images(digests, observed), ["sender", "receiver"])
        self.assertEqual(release.missing_images(digests, digests), [])
        with self.assertRaisesRegex(RuntimeError, "gateway"):
            release.missing_images(digests, {**observed, "gateway": "other"})

    def test_publish_rechecks_destination_and_resumes_without_rewriting(self):
        version = "2.0.0-beta.2"
        revision = "b" * 40
        tags = release.image_tags(version)
        digests = {name: f"candidate-{name}" for name in tags}
        remote = {tags[name]: digest for name, digest in digests.items() if name != "receiver"}

        def copy(*args):
            self.assertEqual(args[:5], ("skopeo", "copy", "--all", "--preserve-digests",
                                        release.archive(directory, "receiver")))
            self.assertEqual(args[5], "docker://" + tags["receiver"])
            remote[tags["receiver"]] = digests["receiver"]

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "verified.json").write_text(json.dumps(
                {"version": version, "revision": revision, "digests": digests}))
            with (
                patch.object(release, "candidate_digests", return_value=digests),
                patch.object(release, "remote_digest", side_effect=remote.get),
                patch.object(release, "require_hub_immutability") as protection,
                patch.object(release, "run", side_effect=copy) as upload,
                patch("builtins.print"),
            ):
                release.publish(directory, version, revision)
                release.publish(directory, version, revision)
                upload.assert_called_once()
                protection.assert_called_once()
                remote[tags["api"]] = "external-change"
                with self.assertRaisesRegex(RuntimeError, "immutable Docker Hub tags differ"):
                    release.publish(directory, version, revision)
                upload.assert_called_once()

    def test_only_confirmed_manifest_unknown_is_absent(self):
        for message in ('manifest unknown: manifest unknown', 'manifest unknown"', "unauthorized", "connection timeout",
                        "toomanyrequests: rate limit", "repository not found"):
            result = subprocess.CompletedProcess([], 1, b"", f'Error reading manifest: {message}\n'.encode())
            with self.subTest(message=message), patch.object(release.subprocess, "run", return_value=result):
                if message.startswith("manifest unknown"):
                    self.assertIsNone(release.remote_digest("example:tag"))
                else:
                    with self.assertRaises(RuntimeError):
                        release.remote_digest("example:tag")

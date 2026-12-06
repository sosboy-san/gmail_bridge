"""Rebuild a V2 distribution bundle with the preceding release's guide layout."""

import argparse
import hashlib
import io
import json
import posixpath
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from docker_publish_v2 import build_plan


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        self.targets.extend(value for name, value in attrs if name in ("href", "src") and value)


def check_links(files):
    for name, content in files.items():
        if not name.endswith(".html"):
            continue
        links = Links()
        links.feed(content.decode("utf-8"))
        for target in links.targets:
            url = urlsplit(target)
            if url.scheme or url.netloc or not url.path:
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path)))
            if path not in files:
                raise ValueError(f"Missing bundled link: {name} -> {target}")


def write_zip(path, files):
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr(name, data)
    with ZipFile(path) as archive:
        if archive.testzip() or set(archive.namelist()) != files.keys():
            raise ValueError(f"Distribution archive verification failed: {path}")


def package(source, template, output):
    server = source / "server"
    metadata = json.loads((server / "REVIEW.json").read_bytes())
    version = metadata["version"]
    extension = json.loads((source / "extension/manifest.json").read_bytes())["version"]
    if extension != metadata["extension_version"]:
        raise ValueError("The extension and server metadata disagree")
    build_plan(server, version, revision="")
    inner = {}
    for path in server.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            if path.parent == server:
                data = data.replace(b"\r\n", b"\n")
            inner[path.relative_to(server).as_posix()] = data
    release_name = f"gmail-bridge2-server-v{version}.zip"
    with ZipFile(template) as previous:
        files = {name: previous.read(name) for name in previous.namelist() if not name.endswith("/")}
    old = [name for name in files if name.startswith("artifacts/gmail-bridge2-server-v")]
    if len(old) != 1:
        raise ValueError("Expected one previous server ZIP in the bundle")
    old = old[0]
    prior_version = old.removeprefix("artifacts/gmail-bridge2-server-v").removesuffix(".zip")
    del files[old]
    for name in ("manual.html", "manual.en.html", "settings.html", "settings.en.html"):
        files[f"docs/{name}"] = (source / "docs" / name).read_bytes()
    for name in ("index.html", "index.en.html"):
        files[name] = files[name].decode("utf-8").replace(prior_version, version).encode("utf-8")
    extension_path = f"artifacts/gmail-bridge2-extension-v{extension}.zip"
    with ZipFile(io.BytesIO(files[extension_path])) as extension_zip:
        name = next(name for name in extension_zip.namelist() if Path(name).name == "manifest.json")
        if extension_zip.testzip() or json.loads(extension_zip.read(name))["version"] != extension:
            raise ValueError("Invalid bundled extension ZIP")
    if f"artifacts/gmail-bridge2-extension-v{extension}.crx" not in files:
        raise ValueError("Missing matching extension CRX")
    for name in ("index.html", "index.en.html", "docs/manual.html", "docs/manual.en.html",
                 "docs/settings.html", "docs/settings.en.html"):
        if version.encode() not in files[name]:
            raise ValueError(f"Missing current server version in {name}")
    output.mkdir()
    write_zip(output / release_name, inner)
    files[f"artifacts/{release_name}"] = (output / release_name).read_bytes()
    check_links(files)
    bundle_name = f"gmail-bridge2-download-v{version}.zip"
    write_zip(output / bundle_name, files)
    lines = [f"{hashlib.sha256((output / name).read_bytes()).hexdigest()}  {name}"
             for name in (bundle_name, release_name)]
    (output / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("template", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package(args.source, args.template, args.output)

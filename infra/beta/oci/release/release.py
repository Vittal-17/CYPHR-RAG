"""Export reviewed runtime files and verify offline build inputs."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
import gzip
from hashlib import sha256 as new_sha256
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import urllib.request
from urllib.parse import urlsplit
from zipfile import ZipFile


INPUTS = Path(__file__).resolve().parent
BACKEND_FILES = (
    "auth.py", "config.py", "database.py", "embeddings.py", "llm_providers.py",
    "main.py", "provider_privacy.py", "requirements.txt", "services.py",
)
OCI_FILES = (
    "Dockerfile", "Dockerfile.dockerignore", "api.Caddyfile",
    "compose.yaml", "release.env.example", "runtime.env.example",
)


def sha256(path):
    digest = new_sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=25)


def export(repo, revision, output):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Use an explicit full Git commit SHA")
    if run_git(repo, "rev-parse", f"{revision}^{{commit}}").decode().strip() != revision:
        raise ValueError("Source does not resolve to an exact commit")
    app = run_git(repo, "ls-tree", "-rz", revision, "--", "backend/app").split(b"\0")
    paths = [f"backend/{name}" for name in BACKEND_FILES]
    paths.extend(f"infra/beta/oci/{name}" for name in OCI_FILES)
    for entry in filter(None, app):
        info, raw_path = entry.decode().split("\t", 1)
        if not info.startswith("100644 blob ") or not re.fullmatch(
            r"backend/app/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.py", raw_path,
        ):
            raise ValueError(f"Unexpected runtime source entry: {raw_path}")
        paths.append(raw_path)
    paths.sort()
    if len(paths) <= len(BACKEND_FILES) + len(OCI_FILES):
        raise ValueError("Runtime app files are missing")
    for path in paths:
        if not run_git(repo, "ls-tree", revision, "--", path).startswith(b"100644 blob "):
            raise ValueError(f"Runtime file is missing or not a regular blob: {path}")
    archive = run_git(repo, "-c", "tar.umask=0022", "archive", "--format=tar", revision, "--", *paths)
    with output.open("xb") as stream, gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as compressed:
        compressed.write(archive)
    print(f"{revision} {len(paths)} files SHA-256 {sha256(output)}")


def verify_context(directory, source_path=INPUTS / "source.json"):
    source = json.loads(source_path.read_text())
    expected = source["files"]
    found = {}
    for path in directory.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Context contains a symlink or special file")
        mode = 0o755 if path.is_dir() else 0o644
        if stat.S_IMODE(path.stat().st_mode) != mode:
            raise ValueError(f"Unexpected build context permissions: {path.relative_to(directory)}")
        if path.is_file():
            found[path.relative_to(directory).as_posix()] = sha256(path)
    if directory.is_symlink() or found != expected:
        raise ValueError("Build context differs from the exact reviewed Git export")
    print(f"{len(expected)} clean runtime files verified")


def wheel_inputs(metadata_dir, architecture):
    data = json.loads((metadata_dir / "wheels.json").read_text())
    machine = {"arm64": "aarch64", "amd64": "x86_64"}[architecture]
    if data["target"] != {
        "arch": machine, "os": "Linux", "implementation": "CPython", "python": "3.12.16", "glibc": "2.36",
    }:
        raise ValueError("Unexpected wheel target")
    packages = data["packages"]
    lock = "".join(f"{name}=={p['version']} --hash=sha256:{p['sha256']}\n" for name, p in sorted(packages.items()))
    if lock != (metadata_dir / "requirements.lock").read_text():
        raise ValueError("Wheel manifest and lock differ")
    names = set()
    for package in packages.values():
        filename = package["filename"]
        if (not re.fullmatch(r"[A-Za-z0-9_.+!-]+\.whl", filename)
                or filename in names
                or not re.fullmatch(r"[0-9a-f]{64}", package["sha256"])
                or not 1 <= package["size"] <= 20 * 1024 * 1024):
            raise ValueError("Invalid wheel manifest record")
        names.add(filename)
    return packages, lock


class RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected PyPI wheel redirect")


def download_wheels(directory, metadata_dir=INPUTS, architecture="arm64"):
    packages, lock = wheel_inputs(metadata_dir, architecture)
    directory.mkdir(mode=0o700)
    def acquire(package):
        url = urlsplit(package["url"])
        if (url.scheme != "https" or url.netloc != "files.pythonhosted.org"
                or url.query or url.fragment or Path(url.path).name != package["filename"]):
            raise ValueError("Wheel URL is outside approved public PyPI files")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RejectRedirect())
        with opener.open(package["url"], timeout=15) as response:
            data = response.read(package["size"] + 1)
        target = directory / package["filename"]
        target.write_bytes(data)
        check_file(target, package)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(acquire, packages.values()):
            pass
    (directory / "requirements.lock").write_text(lock)


def check_file(path, package):
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != package["size"]
            or sha256(path) != package["sha256"]):
        raise ValueError(f"Wheel integrity check failed: {path.name}")


def requirement_lines(path):
    return [root for line in path.read_text().splitlines() if (root := line.split("#", 1)[0].strip())]


def verify_wheels(directory, requirements, metadata_dir=INPUTS, architecture="arm64", test_requirements=None):
    packages, lock = wheel_inputs(metadata_dir, architecture)
    expected = {"requirements.lock", *(p["filename"] for p in packages.values())}
    if directory.is_symlink() or {p.name for p in directory.iterdir()} != expected:
        raise ValueError("Wheelhouse has missing or unexpected entries")
    saved_lock = directory / "requirements.lock"
    if saved_lock.is_symlink() or saved_lock.read_text() != lock:
        raise ValueError("Wheelhouse lock differs from the reviewed lock")

    # The operator needs only stdlib Python. Import the reviewed pure-Python
    # packaging wheel directly after checking its bytes.
    packaging = packages["packaging"]
    package_path = directory / packaging["filename"]
    check_file(package_path, packaging)
    sys.path.insert(0, str(package_path.resolve()))
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.tags import compatible_tags, cpython_tags, parse_tag
    from packaging.utils import canonicalize_name, parse_wheel_filename
    from packaging.version import Version

    machine, elf_machine = {"arm64": ("aarch64", 183), "amd64": ("x86_64", 62)}[architecture]
    platforms = [f"manylinux_2_{v}_{machine}" for v in range(36, 16, -1)] + [f"manylinux2014_{machine}"]
    if architecture == "amd64":
        platforms += ["manylinux2010_x86_64", "manylinux1_x86_64"]
    tags = set(cpython_tags((3, 12), platforms=platforms))
    tags.update(compatible_tags((3, 12), interpreter="cp312", platforms=platforms))
    marker_env = {
        "implementation_name": "cpython", "implementation_version": "3.12.16",
        "os_name": "posix", "platform_machine": machine, "platform_python_implementation": "CPython",
        "platform_release": "", "platform_system": "Linux", "platform_version": "",
        "python_full_version": "3.12.16", "python_version": "3.12", "sys_platform": "linux",
    }
    metadata = {}
    native_wheels = 0
    for name, package in packages.items():
        path = directory / package["filename"]
        check_file(path, package)
        wheel_name, version, _, wheel_tags = parse_wheel_filename(path.name)
        with ZipFile(path) as wheel:
            records = [entry for entry in wheel.namelist() if entry.endswith(".dist-info/METADATA")]
            if len(records) != 1:
                raise ValueError(f"Expected a single metadata record in {path.name}")
            parse = BytesParser(policy=policy.default).parsebytes
            meta = parse(wheel.read(records[0]))
            wheel_info = parse(wheel.read(records[0].removesuffix("METADATA") + "WHEEL"))
            binary_tags = set().union(*(parse_tag(tag) for tag in wheel_info.get_all("Tag", [])))
            if wheel_tags != binary_tags:
                raise ValueError(f"Filename and internal WHEEL tags differ: {path.name}")
            libraries = [entry for entry in wheel.namelist() if re.search(r"\.so(?:\.[0-9]+)*$", entry)]
            for library in libraries:
                with wheel.open(library) as stream:
                    header = stream.read(20)
                if not header.startswith(b"\x7fELF\x02\x01") or int.from_bytes(header[18:20], "little") != elf_machine:
                    raise ValueError(f"Expected an {machine} ELF shared object in {path.name}")
            native_wheels += bool(libraries)
        dependencies = sorted(meta.get_all("Requires-Dist", []))
        extras = sorted(meta.get_all("Provides-Extra", []))
        requires_python = meta.get("Requires-Python", "")
        if (wheel_name != name or canonicalize_name(meta["Name"]) != name
                or version != Version(package["version"]) or version != Version(meta["Version"])
                or not tags & wheel_tags or not SpecifierSet(requires_python).contains("3.12.16")
                or dependencies != package["requires_dist"] or extras != package["provides_extra"]
                or requires_python != package["requires_python"]):
            raise ValueError(f"Wheel tags or dependency metadata differ: {path.name}")
        metadata[name] = ([Requirement(req) for req in dependencies], set(map(canonicalize_name, extras)))

    roots = requirement_lines(requirements)
    if test_requirements is not None:
        include, *test_roots = requirement_lines(test_requirements)
        runtime_include = requirements.resolve().relative_to(test_requirements.resolve().parent)
        if include != f"-r {runtime_include.as_posix()}":
            raise ValueError("Test requirements must include the reviewed runtime root file")
        roots.extend(test_roots)
    queue = deque(Requirement(root) for root in roots)
    visited = set()
    while queue:
        req = queue.popleft()
        if req.marker and not req.marker.evaluate({**marker_env, "extra": ""}):
            continue
        name = canonicalize_name(req.name)
        if req.url or name not in packages or not req.specifier.contains(packages[name]["version"]):
            raise ValueError(f"Uncovered dependency: {req}")
        dependencies, provided = metadata[name]
        for extra in {"", *map(canonicalize_name, req.extras)}:
            if (name, extra) in visited:
                continue
            visited.add((name, extra))
            if extra and extra not in provided:
                raise ValueError(f"Missing extra for {name}: {extra}")
            for dep in dependencies:
                if not dep.marker or dep.marker.evaluate({**marker_env, "extra": extra}):
                    # Already evaluated in the parent package's extra context.
                    child = Requirement(str(dep))
                    child.marker = None
                    queue.append(child)
    if {name for name, _ in visited} != packages.keys():
        raise ValueError("Lock contains distributions outside the backend dependency closure")
    print(f"{len(packages)} wheels verified for Linux {architecture} CPython 3.12, "
          f"including {native_wheels} with {machine} ELF objects")


def verify_base(layout, architecture, metadata=INPUTS / "python-base.json"):
    base = json.loads(metadata.read_text())[architecture]
    manifest_digest = base["manifest_digest"]
    index = json.loads((layout / "index.json").read_text())
    if json.loads((layout / "oci-layout").read_text()) != {"imageLayoutVersion": "1.0.0"}:
        raise ValueError("Invalid OCI layout version")
    if [descriptor["digest"] for descriptor in index["manifests"]] != [manifest_digest]:
        raise ValueError("OCI layout does not select the pinned platform manifest")

    def blob(digest):
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise ValueError("Unexpected OCI digest algorithm")
        path = layout / "blobs/sha256" / digest.split(":")[1]
        if path.is_symlink() or sha256(path) != digest.split(":")[1]:
            raise ValueError("OCI base digest differs")
        return path

    manifest = json.loads(blob(manifest_digest).read_text())
    layers = [layer["digest"] for layer in manifest["layers"]]
    if manifest["config"]["digest"] != base["config_digest"] or layers != base["layer_digests"]:
        raise ValueError("OCI config or layers differ from reviewed provenance")
    config = json.loads(blob(base["config_digest"]).read_text())
    if config["os"] != "linux" or config["architecture"] != architecture or (
        "PYTHON_VERSION=3.12.16" not in config["config"]["Env"]
    ):
        raise ValueError("OCI operating system, platform or Python version differ")
    expected = {"index.json", "oci-layout", *(
        f"blobs/sha256/{digest[7:]}" for digest in [manifest_digest, base["config_digest"], *layers]
    )}
    found = set()
    for path in layout.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("OCI layout contains a symlink or special file")
        if path.is_file():
            found.add(path.relative_to(layout).as_posix())
    if layout.is_symlink() or found != expected:
        raise ValueError("OCI layout has missing or unexpected entries")
    for layer in layers:
        blob(layer)
    print(f"Verified linux/{architecture} base {manifest_digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    source = sub.add_parser("export")
    source.add_argument("repo", type=Path)
    source.add_argument("revision")
    source.add_argument("output", type=Path)
    context = sub.add_parser("verify-context")
    context.add_argument("directory", type=Path)
    context.add_argument("--source", type=Path, default=INPUTS / "source.json")
    download = sub.add_parser("download-wheels")
    download.add_argument("directory", type=Path)
    wheels = sub.add_parser("verify-wheels")
    wheels.add_argument("directory", type=Path)
    wheels.add_argument("requirements", type=Path)
    wheels.add_argument("--test-requirements", type=Path)
    for command in (wheels, download):
        command.add_argument("--architecture", choices=["arm64", "amd64"], default="arm64")
        command.add_argument("--metadata-dir", type=Path, default=INPUTS)
    base = sub.add_parser("verify-base")
    base.add_argument("layout", type=Path)
    base.add_argument("--architecture", choices=["arm64", "amd64"], default="arm64")
    base.add_argument("--metadata", type=Path, default=INPUTS / "python-base.json")
    args = parser.parse_args()
    if args.command == "export":
        export(args.repo, args.revision, args.output)
    elif args.command == "verify-context":
        verify_context(args.directory, args.source)
    elif args.command == "download-wheels":
        download_wheels(args.directory, args.metadata_dir, args.architecture)
    elif args.command == "verify-wheels":
        verify_wheels(args.directory, args.requirements, args.metadata_dir, args.architecture, args.test_requirements)
    elif args.command == "verify-base":
        verify_base(args.layout, args.architecture, args.metadata)


if __name__ == "__main__":
    main()

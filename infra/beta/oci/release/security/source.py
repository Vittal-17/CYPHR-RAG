"""Export the candidate from the pinned Git commit and reviewed runtime overlay."""

import argparse
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

SECURITY = Path(__file__).resolve().parent
sys.path.insert(0, str(SECURITY.parent))
import release


def export(repo, output, r1=False):
    source_path = SECURITY / "source.json"
    source = json.loads(source_path.read_text())
    lines = json.loads((SECURITY / "runtime-overlay.json").read_text())
    overlay = ("\n".join(lines) + "\n").encode()
    if sha256(overlay).hexdigest() != source["overlay_sha256"]:
        raise ValueError("Reviewed runtime overlay digest differs")
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        archive = root / "original.tar.gz"
        context = root / "context"
        context.mkdir()
        release.export(repo, source["commit"], archive)
        # The archive was just constructed from the pinned Git allowlist.
        with tarfile.open(archive) as original:
            original.extractall(context, filter="data")
            for entry in original.getmembers():
                if entry.isdir():
                    (context / entry.name).chmod(0o755)
        release.verify_context(context)
        subprocess.run(["git", "apply", "--unidiff-zero", "--whitespace=error-all"],
                       cwd=context, input=overlay, check=True, timeout=10)
        (context / "backend/requirements.txt").unlink()
        for relative_path in source["files"]:
            (context / relative_path).chmod(0o644)
        release.verify_context(context, source_path)
        if r1:
            profile = SECURITY / "r1"
            source_path = profile / "source.json"
            r1_source = json.loads(source_path.read_text())
            if r1_source["parent_source_sha256"] != release.sha256(SECURITY / "source.json"):
                raise ValueError("R1 parent source digest differs")
            fragment_path = profile / "debian-install.Dockerfile"
            if r1_source["dockerfile_fragment_sha256"] != release.sha256(fragment_path):
                raise ValueError("R1 Dockerfile fragment digest differs")
            dockerfile = context / "infra/beta/oci/Dockerfile"
            marker = b"FROM ${PYTHON_IMAGE}\n\n"
            original_dockerfile = dockerfile.read_bytes()
            if original_dockerfile.count(marker) != 1:
                raise ValueError("R1 base installation marker differs")
            dockerfile.write_bytes(original_dockerfile.replace(marker, marker + fragment_path.read_bytes() + b"\n"))
            source = r1_source
            release.verify_context(context, source_path)
        with output.open("xb") as stream, gzip.GzipFile(
            filename="", mode="wb", fileobj=stream, mtime=0
        ) as compressed, tarfile.open(fileobj=compressed, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
            directories = {parent.as_posix() for name in source["files"]
                           for parent in Path(name).parents if parent != Path(".")}
            for directory in sorted(directories):
                entry = tarfile.TarInfo(directory)
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o755
                archive.addfile(entry)
            for relative_path in sorted(source["files"]):
                data = (context / relative_path).read_bytes()
                entry = tarfile.TarInfo(relative_path)
                entry.mode = 0o644
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
    print(f"Candidate archive SHA-256 {release.sha256(output)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--r1", action="store_true")
    args = parser.parse_args()
    export(args.repo, args.output, args.r1)

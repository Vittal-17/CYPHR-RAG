"""Exercise release input admission with synthetic, local package files."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest


RELEASE = Path(__file__).resolve().parents[2] / "infra/beta/oci/release"
sys.path.insert(0, str(RELEASE / "security/r1"))
from inputs import verify_debs
from release import verify_base


@pytest.fixture
def package_input(tmp_path):
    directory = tmp_path / "debs"
    directory.mkdir()
    package = directory / "fixture_1_arm64.deb"
    package.write_bytes(b"synthetic package bytes")
    metadata = tmp_path / "debs.json"
    record = {
        "name": package.name,
        "architecture": "arm64",
        "size": package.stat().st_size,
        "sha256": sha256(package.read_bytes()).hexdigest(),
    }
    metadata.write_text(json.dumps({arch: {"packages": {"fixture": record}} for arch in ("amd64", "arm64")}))
    return directory, package, metadata


def test_debian_input_accepts_exact_architecture_and_bytes(package_input):
    directory, _, metadata = package_input
    verify_debs(directory, "arm64", metadata)
    with pytest.raises(ValueError, match="architecture"):
        verify_debs(directory, "amd64", metadata)


@pytest.mark.parametrize(("change", "expected"), [
    ("digest", "digest differs"),
    ("size", "length"),
    ("missing", "missing or unexpected"),
    ("extra", "missing or unexpected"),
    ("symlink", "file type"),
])
def test_debian_input_rejects_changes(package_input, change, expected):
    directory, package, metadata = package_input
    if change == "digest":
        package.write_bytes(package.read_bytes().upper())
    elif change == "size":
        package.write_bytes(b"shorter")
    elif change == "missing":
        package.unlink()
    elif change == "extra":
        (directory / "extra.deb").touch()
    else:
        target = metadata.parent / "moved.deb"
        package.rename(target)
        package.symlink_to(target)
    with pytest.raises(ValueError, match=expected):
        verify_debs(directory, "arm64", metadata)


def test_base_profile_rejects_other_platform_without_opening_blobs(tmp_path):
    profile = RELEASE / "security/r1/python-base.json"
    arm64 = json.loads(profile.read_text())["arm64"]
    (tmp_path / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    (tmp_path / "index.json").write_text(json.dumps({"manifests": [{"digest": arm64["manifest_digest"]}]}))
    with pytest.raises(ValueError, match="pinned platform manifest"):
        verify_base(tmp_path, "amd64", profile)


def test_r1_source_artifact_changes_only_the_verified_install_step(tmp_path):
    repo = RELEASE.parents[3]
    script = RELEASE / "security/source.py"
    old, candidate = tmp_path / "prior.tar.gz", tmp_path / "candidate.tar.gz"
    subprocess.run([sys.executable, str(script), str(repo), str(old)], check=True, timeout=25)
    subprocess.run([sys.executable, str(script), str(repo), str(candidate), "--r1"], check=True, timeout=25)
    with tarfile.open(old) as baseline, tarfile.open(candidate) as patched:
        names = [item.name for item in patched if item.isfile()]
        assert names == [item.name for item in baseline if item.isfile()]
        differences = [name for name in names if baseline.extractfile(name).read() != patched.extractfile(name).read()]
        assert differences == ["infra/beta/oci/Dockerfile"]
        dockerfile = patched.extractfile(differences[0]).read()
        step = (RELEASE / "security/r1/debian-install.Dockerfile").read_bytes()
        assert step in dockerfile
        assert dockerfile.index(step) < dockerfile.index(b"USER 10001:10001")

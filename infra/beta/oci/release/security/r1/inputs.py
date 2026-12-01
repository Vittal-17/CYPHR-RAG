"""Verify the exact Debian security package set before an offline build."""

import argparse
import json
from pathlib import Path
import re
import sys

PROFILE = Path(__file__).resolve().parent
sys.path.insert(0, str(PROFILE.parent.parent))
from release import sha256


def verify_debs(directory, architecture, metadata=PROFILE / "debs.json"):
    packages = json.loads(metadata.read_text())[architecture]["packages"]
    expected = {record["name"] for record in packages.values()}
    if len(expected) != len(packages) or directory.is_symlink() or not directory.is_dir():
        raise ValueError("Invalid Debian package manifest or input directory")
    if {path.name for path in directory.iterdir()} != expected:
        raise ValueError("Debian inputs contain missing or unexpected entries")
    for record in packages.values():
        name = record["name"]
        if not re.fullmatch(r"[a-zA-Z0-9.+_%~-]+\.deb", name):
            raise ValueError("Invalid Debian package filename")
        if record["architecture"] not in (architecture, "all"):
            raise ValueError("Debian package architecture differs")
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != record["size"]:
            raise ValueError(f"Unexpected file type or length for {name}")
        if sha256(path) != record["sha256"]:
            raise ValueError(f"Debian package digest differs for {name}")
    print(f"Verified {len(packages)} Debian security packages for {architecture}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("architecture", choices=("arm64", "amd64"))
    args = parser.parse_args()
    verify_debs(args.directory, args.architecture)

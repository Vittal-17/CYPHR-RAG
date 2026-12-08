"""Durable, checksummed storage for hosted evaluation evidence.

A campaign's scorecard, checkpoint journal and attempts are copied into the
repository under ``docs/remediation/evidence/<campaign>/`` and sealed with a
``MANIFEST.json`` plus a ``MANIFEST.sha256`` that ``sha256sum -c`` accepts, so a
result can never exist only under ``/tmp``.
"""

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs" / "remediation" / "evidence"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def campaign_id(prefix, now=None):
    """A sortable campaign directory name; no host or clock data beyond UTC."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}-{stamp}"


def _write(path, data):
    temporary = path.with_name(f".{path.name}.tmp")
    with open(temporary, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def seal(target):
    """Write MANIFEST.json and MANIFEST.sha256 over every artifact already in target."""
    target = Path(target)
    artifacts = sorted(
        path for path in target.rglob("*")
        if path.is_file() and not path.is_symlink() and path.name not in {"MANIFEST.json", "MANIFEST.sha256"}
    )
    entries = [
        {"path": path.relative_to(target).as_posix(), "bytes": path.stat().st_size, "sha256": digest(path.read_bytes())}
        for path in artifacts
    ]
    manifest = {
        "root": target.name,
        "sealed_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": entries,
    }
    body = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    _write(target / "MANIFEST.json", body)
    _write(target / "MANIFEST.sha256", f"{digest(body)}  MANIFEST.json\n".encode())
    return {"root": str(target), "files": len(entries), "sha256": digest(body)}


def publish(source, campaign):
    """Mirror a campaign's artifacts to the durable evidence root and seal both copies."""
    source = Path(source).resolve()
    if not source.is_dir():
        raise ValueError(f"Not a campaign directory: {source}")
    durable = (EVIDENCE / campaign).resolve()
    if source != durable:
        if source in durable.parents:
            raise ValueError(f"Refusing to nest the durable copy inside {source}")
        durable.mkdir(parents=True, exist_ok=True)
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Refusing to publish a symlink: {path}")
            if path.is_file():
                destination = durable / path.relative_to(source)
                destination.parent.mkdir(parents=True, exist_ok=True)
                _write(destination, path.read_bytes())
    sealed = seal(durable)
    if durable != source:
        seal(source)
    return {**sealed, "durable": str(durable), "source": str(source)}

"""Durable, checksummed storage for hosted evaluation evidence.

A campaign's scorecard and journal are published into
``docs/remediation/evidence/<campaign>/`` under a ``MANIFEST.json`` plus a
``MANIFEST.sha256`` that ``sha256sum -c`` accepts, so a result never exists only
under ``/tmp``.

Publication is transactional. Artifacts are byte-copied into a staging directory
beside the campaign, sealed and verified there, and only then swapped into
place. An interrupted publication therefore leaves either the previous verified
copy or the complete new one, never a mixture: the previous copy survives until
the replacement has verified. A verified ``execution: complete`` campaign is
immutable.

Artifacts are copied and checked byte for byte. JSONL journals also record a
digest per line, so attempt and journal identity is proven rather than assumed.
"""

import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs" / "remediation" / "evidence"
REQUIRED_ARTIFACTS = ("scorecards.json",)
SEAL_FILES = {"MANIFEST.json", "MANIFEST.sha256"}
CAMPAIGN_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
COMPLETE = "complete"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def campaign_name(name):
    """A campaign name that is safe as a single path component."""
    text = str(name)
    if not CAMPAIGN_NAME.match(text):
        raise ValueError(f"Invalid campaign name: {text!r}")
    return text


def campaign_id(prefix, now=None):
    """A sortable campaign name that CAMPAIGN_NAME accepts as generated."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-t%H%M%Sz")
    return campaign_name(f"{prefix}-{stamp}")


def campaign_dir(campaign, root=None):
    """The campaign path, validated before any symlink could redirect it."""
    name = campaign_name(campaign)
    root = Path(EVIDENCE if root is None else root)
    if root.is_symlink():
        raise ValueError(f"Refusing an evidence root that is a symlink: {root}")
    root = root.resolve()
    candidate = root / name
    if candidate.is_symlink():                      # checked before resolve()
        raise ValueError(f"Refusing a symlinked campaign path: {candidate}")
    resolved = candidate.resolve()
    if resolved.parent != root or resolved.name != name:
        raise ValueError(f"Refusing a campaign path outside {root}: {candidate}")
    if candidate.exists() and not candidate.is_dir():
        raise ValueError(f"Not a campaign directory: {candidate}")
    return resolved


def require_campaign(source):
    """Reject a directory that is not a campaign before it is copied or sealed."""
    source = Path(source)
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"Not a campaign directory: {source}")
    missing = [name for name in REQUIRED_ARTIFACTS if not (source / name).is_file()]
    if missing:
        raise ValueError(f"Not a campaign directory (missing {', '.join(missing)}): {source}")
    return source


def execution(directory):
    """The recorded execution state of a campaign, or None when unreadable."""
    try:
        data = json.loads((Path(directory) / "scorecards.json").read_bytes())
    except (OSError, ValueError):
        return None
    return data.get("execution") if isinstance(data, dict) else None


def _lines(data):
    return [line for line in data.split(b"\n") if line]


def _artifact(target, path):
    data = path.read_bytes()
    entry = {"path": path.relative_to(target).as_posix(), "bytes": len(data), "sha256": digest(data)}
    if entry["path"].endswith(".jsonl"):
        lines = _lines(data)
        entry["lines"] = len(lines)
        entry["line_sha256"] = [digest(line) for line in lines]
    return entry


def _artifacts(target):
    """Every artifact under a campaign directory, refusing symlinks and seal files."""
    listed = []
    for path in sorted(Path(target).rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Refusing to publish a symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(target)
        if len(relative.parts) == 1 and relative.name in SEAL_FILES:
            continue
        listed.append(path)
    return listed


def seal(target):
    """Write MANIFEST.json and MANIFEST.sha256 over the artifacts present."""
    target = Path(target)
    entries = [_artifact(target, path) for path in _artifacts(target)]
    manifest = {
        "root": target.name,
        "sealed_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "execution": execution(target),
        "files": entries,
    }
    body = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    (target / "MANIFEST.json").write_bytes(body)
    (target / "MANIFEST.sha256").write_text(f"{digest(body)}  MANIFEST.json\n")
    return {"root": target.name, "files": len(entries), "sha256": digest(body),
            "entries": [entry["path"] for entry in entries]}


def _entry_path(target, relative):
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError(f"Unsafe manifest path: {relative!r}")
    parts = PurePosixPath(relative).parts
    if PurePosixPath(relative).is_absolute() or ":" in parts[0] or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe manifest path: {relative!r}")
    current = Path(target)
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing a symlinked artifact path: {current}")
    path = current / parts[-1]
    if path.is_symlink():
        raise ValueError(f"Refusing a symlinked artifact: {path}")
    return path


def verify(target, root=None):
    """Verify a sealed campaign: its manifest, every artifact byte, and its extent."""
    target = Path(target)
    expected = target.name if root is None else root
    if target.is_symlink() or not target.is_dir():
        raise ValueError(f"Not a campaign directory: {target}")
    if not (target / "MANIFEST.json").is_file() or not (target / "MANIFEST.sha256").is_file():
        raise ValueError(f"Campaign is not sealed: {target}")
    body = (target / "MANIFEST.json").read_bytes()
    fields = (target / "MANIFEST.sha256").read_text().split()
    if fields != [digest(body), "MANIFEST.json"]:
        raise ValueError(f"Manifest checksum mismatch: {target}")
    manifest = json.loads(body)
    if not isinstance(manifest, dict) or manifest.get("root") != expected:
        raise ValueError(f"Manifest describes a different campaign: {target}")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"Manifest lists no artifacts: {target}")
    listed = set()
    for entry in entries:
        relative = entry.get("path") if isinstance(entry, dict) else None
        path = _entry_path(target, relative)
        if not path.is_file():
            raise ValueError(f"Missing artifact: {relative}")
        data = path.read_bytes()
        if len(data) != entry.get("bytes") or digest(data) != entry.get("sha256"):
            raise ValueError(f"Artifact does not match the manifest: {relative}")
        if relative.endswith(".jsonl"):
            lines = _lines(data)
            if entry.get("lines") != len(lines) or entry.get("line_sha256") != [digest(line) for line in lines]:
                raise ValueError(f"Journal lines do not match the manifest: {relative}")
        listed.add(relative)
    for path in target.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unlisted symlink in a sealed campaign: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(target).as_posix()
        if len(path.relative_to(target).parts) == 1 and relative in SEAL_FILES:
            continue
        if relative not in listed:
            raise ValueError(f"Unlisted artifact in a sealed campaign: {relative}")
    return {"root": expected, "files": len(listed), "sha256": digest(body),
            "entries": sorted(listed), "execution": manifest.get("execution")}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _sync(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _copy_campaign(source, staged):
    """Copy artifacts byte for byte; seals are recomputed, never copied."""
    for path in sorted(Path(source).rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Refusing to publish a symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if len(relative.parts) == 1 and relative.name in SEAL_FILES:
            continue
        if relative.name.endswith(".lock"):
            # Process locks are not evidence and must not travel with a campaign.
            continue
        _write(staged / relative, path.read_bytes())


def _same_campaign(first, second):
    left = {entry["path"]: entry["sha256"] for entry in seal_entries(first)}
    right = {entry["path"]: entry["sha256"] for entry in seal_entries(second)}
    return left == right


def seal_entries(target):
    """The artifact entries of an already sealed campaign."""
    return json.loads((Path(target) / "MANIFEST.json").read_bytes())["files"]


def _recover(durable):
    """Restore a verified previous copy left behind by an interrupted swap."""
    if durable.exists():
        return
    for candidate in sorted(durable.parent.glob(f".{durable.name}.previous-*")):
        if candidate.is_symlink() or not candidate.is_dir():
            continue
        try:
            verify(candidate, root=durable.name)
        except ValueError:
            continue
        os.replace(candidate, durable)
        _sync(durable.parent)
        return


def _swap(staged, durable):
    previous = None
    if durable.exists():
        previous = durable.with_name(f".{durable.name}.previous-{os.urandom(4).hex()}")
        os.replace(durable, previous)
    try:
        os.replace(staged, durable)
    except BaseException:
        if previous is not None:
            os.replace(previous, durable)
        raise
    _sync(durable.parent)
    return previous


def publish(source, campaign, *, replace=False):
    """Publish a campaign into durable storage without risking the verified copy.

    ``source`` may be any completed or resumable campaign directory, typically a
    private run directory. The durable copy is replaced only when ``replace`` is
    set, only after its replacement has verified, and never once it records
    ``execution: complete``. Republishing identical bytes is idempotent.
    """
    source = require_campaign(Path(source).resolve())
    durable = campaign_dir(campaign)
    _recover(durable)
    root = durable.parent
    root.mkdir(parents=True, exist_ok=True)
    staging_root = Path(tempfile.mkdtemp(prefix=f".{durable.name}.staging-", dir=root))
    try:
        staged = staging_root / durable.name
        staged.mkdir()
        _copy_campaign(source, staged)
        seal(staged)
        verify(staged)
        if durable.exists():
            existing = verify(durable)
            if _same_campaign(staged, durable):
                return {**existing, "durable": str(durable), "unchanged": True}
            if existing["execution"] == COMPLETE or execution(durable) == COMPLETE:
                raise ValueError(f"Refusing to replace a completed campaign: {durable}")
            if not replace:
                raise ValueError(f"Durable campaign already exists: {durable}")
            previous = _swap(staged, durable)
        else:
            previous = None
            os.replace(staged, durable)
            _sync(root)
        try:
            result = verify(durable)
        except BaseException:
            if previous is not None:
                failed = durable.with_name(f".{durable.name}.failed-{os.urandom(4).hex()}")
                os.replace(durable, failed)
                os.replace(previous, durable)
                _sync(root)
                shutil.rmtree(failed, ignore_errors=True)
            raise
        if previous is not None:
            shutil.rmtree(previous, ignore_errors=True)
        return {**result, "durable": str(durable), "unchanged": False}
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)

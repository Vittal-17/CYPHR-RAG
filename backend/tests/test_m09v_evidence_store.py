"""Durable evidence storage: a hosted result must never live only under /tmp."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.evals.evidence_store import digest, publish, seal


def checksums(directory):
    return {path.name: digest(path.read_bytes()) for path in sorted(directory.iterdir())}


def test_seal_checksums_every_artifact_and_survives_sha256sum_check(tmp_path):
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "scorecards.json").write_text('{"execution": "complete"}\n')
    (campaign / "nested").mkdir()
    (campaign / "nested" / "attempts.jsonl").write_text('{"ordinal": 1}\n')

    sealed = seal(campaign)

    manifest = json.loads((campaign / "MANIFEST.json").read_text())
    assert [entry["path"] for entry in manifest["files"]] == ["nested/attempts.jsonl", "scorecards.json"]
    assert all(entry["bytes"] and len(entry["sha256"]) == 64 for entry in manifest["files"])
    assert sealed["files"] == 2
    assert hashlib.sha256((campaign / "MANIFEST.json").read_bytes()).hexdigest() == sealed["sha256"]

    check = subprocess.run(["sha256sum", "-c", "MANIFEST.sha256"], cwd=campaign, capture_output=True, text=True)
    assert check.returncode == 0 and "OK" in check.stdout


def test_seal_detects_a_tampered_artifact(tmp_path):
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "scorecards.json").write_text("{}\n")
    seal(campaign)
    (campaign / "scorecards.json").write_text('{"execution": "complete"}\n')

    check = subprocess.run(["sha256sum", "-c", "MANIFEST.sha256"], cwd=campaign, capture_output=True, text=True)
    assert check.returncode == 0  # the manifest itself is intact...
    manifest = json.loads((campaign / "MANIFEST.json").read_text())
    recorded = next(entry["sha256"] for entry in manifest["files"] if entry["path"] == "scorecards.json")
    assert recorded != digest((campaign / "scorecards.json").read_bytes())


def test_publish_mirrors_out_of_tmp_results_into_durable_storage(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = tmp_path / "scratch-campaign"
    source.mkdir()
    (source / "scorecards.json").write_text('{"execution": "complete"}\n')

    sealed = publish(source, "m09v-test")

    durable = tmp_path / "evidence" / "m09v-test"
    assert sealed["durable"] == str(durable) and sealed["files"] == 1
    assert (durable / "scorecards.json").read_text() == (source / "scorecards.json").read_text()
    assert checksums(durable)["scorecards.json"] == checksums(source)["scorecards.json"]
    assert (durable / "MANIFEST.sha256").is_file()


def test_publish_refuses_a_symlinked_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = tmp_path / "scratch"
    source.mkdir()
    (source / "real.json").write_text("{}\n")
    (source / "link.json").symlink_to(source / "real.json")

    with pytest.raises(ValueError, match="symlink"):
        publish(source, "m09v-test")


def test_control_only_driver_run_seals_a_durable_copy(tmp_path, monkeypatch):
    import asyncio
    import socket

    from tests.evals import hosted_generation, m09v_current

    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 27029)) != 0:
            pytest.skip("The frozen paired control needs the atlas-local store on 127.0.0.1:27029")
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    monkeypatch.setattr(hosted_generation, "CAMPAIGN", dict(hosted_generation.CAMPAIGN))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    out = tmp_path / "scratch"

    assert asyncio.run(m09v_current.run(out, campaign="m09v-control-test")) == 0

    durable = tmp_path / "evidence" / "m09v-control-test"
    with pytest.raises(ValueError, match="already exists without a resumable checkpoint"):
        asyncio.run(m09v_current.run(tmp_path / "scratch", campaign="ignored"))
    assert (durable / "scorecards.json").is_file() and (durable / "MANIFEST.sha256").is_file()
    manifest = json.loads((durable / "MANIFEST.json").read_text())
    assert manifest["root"] == "m09v-control-test"
    assert {"scorecards.json", "claim-review.jsonl"} <= {entry["path"] for entry in manifest["files"]}

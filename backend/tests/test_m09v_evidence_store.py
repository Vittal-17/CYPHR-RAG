"""Durable evidence storage: a hosted result must never live only under /tmp."""

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.evals import evidence_store
from tests.evals.evidence_store import campaign_dir, campaign_id, campaign_name, digest, publish, seal, verify


def checksums(directory):
    return {path.name: digest(path.read_bytes()) for path in sorted(directory.iterdir())}


def scratch_campaign(tmp_path, name="scratch-campaign", execution="incomplete", journal=None):
    source = tmp_path / name
    source.mkdir()
    (source / "scorecards.json").write_text(json.dumps({"execution": execution, "run": name}) + "\n")
    (source / "claim-review.jsonl").write_text(journal if journal is not None else '{"ordinal": 1}\n{"ordinal": 2}\n')
    (source / "checkpoint.lock").write_text("")
    return source


def test_campaign_id_is_a_name_the_rules_accept():
    moment = evidence_store.datetime(2026, 12, 8, 5, 13, tzinfo=evidence_store.timezone.utc)
    name = campaign_id("m09v-current", now=moment)
    assert campaign_name(name) == name == "m09v-current-20261208-t051300z"
    assert campaign_id("a", now=moment) < campaign_id("a", now=moment.replace(hour=6))


@pytest.mark.parametrize("name", ["../escape", "Upper", "has space", "-leading", "", "a/b", "."])
def test_campaign_name_rejects_anything_but_a_safe_component(name):
    with pytest.raises(ValueError):
        campaign_name(name)


def test_campaign_dir_refuses_a_symlinked_campaign_path(tmp_path):
    root = tmp_path / "evidence"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root.mkdir()
    (root / "campaign").symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(ValueError, match="symlinked campaign path"):
        campaign_dir("campaign", root=root)


def test_campaign_dir_refuses_a_symlinked_evidence_root(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "evidence").symlink_to(real, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        campaign_dir("campaign", root=tmp_path / "evidence")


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


def test_verify_rejects_a_tampered_artifact_and_an_unlisted_file(tmp_path):
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "scorecards.json").write_text("{}\n")
    seal(campaign)
    assert verify(campaign)["files"] == 1

    (campaign / "scorecards.json").write_text('{"execution": "complete"}\n')
    with pytest.raises(ValueError, match="does not match the manifest"):
        verify(campaign)

    seal(campaign)
    (campaign / "smuggled.json").write_text("{}\n")
    with pytest.raises(ValueError, match="Unlisted artifact"):
        verify(campaign)


def test_verify_rejects_a_manifest_entry_outside_the_campaign(tmp_path):
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "scorecards.json").write_text("{}\n")
    (tmp_path / "outside.json").write_text("{}\n")
    seal(campaign)
    manifest = json.loads((campaign / "MANIFEST.json").read_bytes())
    manifest["files"].append({"path": "../outside.json", "bytes": 3, "sha256": digest(b"{}\n")})
    body = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    (campaign / "MANIFEST.json").write_bytes(body)
    (campaign / "MANIFEST.sha256").write_text(f"{digest(body)}  MANIFEST.json\n")

    with pytest.raises(ValueError, match="Unsafe manifest path"):
        verify(campaign)


def test_publish_mirrors_out_of_tmp_results_into_durable_storage(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = scratch_campaign(tmp_path)

    sealed = publish(source, "m09v-test")

    durable = tmp_path / "evidence" / "m09v-test"
    assert sealed["durable"] == str(durable) and sealed["files"] == 2
    assert (durable / "scorecards.json").read_bytes() == (source / "scorecards.json").read_bytes()
    assert checksums(durable)["scorecards.json"] == checksums(source)["scorecards.json"]
    assert (durable / "MANIFEST.sha256").is_file()
    assert not (durable / "checkpoint.lock").exists()


def test_publish_preserves_journal_and_attempt_bytes_exactly(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = scratch_campaign(tmp_path)
    journal = '{"ordinal": 1, "note": "same"}\n{"ordinal": 1, "note": "same"}\n{"ordinal": 2}\n'
    (source / "claim-review.jsonl").write_bytes(journal.encode())

    publish(source, "m09v-test")

    durable = tmp_path / "evidence" / "m09v-test"
    assert (durable / "claim-review.jsonl").read_bytes() == journal.encode()
    entry = next(item for item in json.loads((durable / "MANIFEST.json").read_text())["files"]
                 if item["path"] == "claim-review.jsonl")
    assert entry["lines"] == 3
    assert entry["line_sha256"][0] == entry["line_sha256"][1]  # duplicate attempts keep their identity
    verify(durable)


def test_publish_refuses_a_symlinked_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = scratch_campaign(tmp_path)
    (source / "real.json").write_text("{}\n")
    (source / "link.json").symlink_to(source / "real.json")

    with pytest.raises(ValueError, match="symlink"):
        publish(source, "m09v-test")


def test_publish_refuses_a_directory_that_is_not_a_campaign(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = tmp_path / "scratch"
    source.mkdir()
    (source / "notes.txt").write_text("not a campaign\n")

    with pytest.raises(ValueError, match="Not a campaign directory"):
        publish(source, "m09v-test")


def test_publish_never_overwrites_a_completed_campaign(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    publish(scratch_campaign(tmp_path, "first", execution="complete"), "m09v-test")
    durable = tmp_path / "evidence" / "m09v-test"
    before = checksums(durable)

    with pytest.raises(ValueError, match="completed campaign"):
        publish(scratch_campaign(tmp_path, "second"), "m09v-test", replace=True)

    assert checksums(durable) == before
    assert json.loads((durable / "scorecards.json").read_text()) == {"execution": "complete", "run": "first"}


def test_publish_keeps_the_previous_copy_when_the_replacement_fails_to_verify(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    publish(scratch_campaign(tmp_path, "first"), "m09v-test")
    durable = tmp_path / "evidence" / "m09v-test"
    before = checksums(durable)

    original, calls = evidence_store.verify, {"durable": 0}

    def failing(path):
        if Path(path).resolve() == durable.resolve():
            calls["durable"] += 1
            if calls["durable"] == 2:  # the staged swap verified; the landed copy does not
                raise ValueError("simulated post-swap corruption")
        return original(path)

    monkeypatch.setattr(evidence_store, "verify", failing)
    with pytest.raises(ValueError, match="simulated post-swap corruption"):
        publish(scratch_campaign(tmp_path, "second"), "m09v-test", replace=True)
    monkeypatch.setattr(evidence_store, "verify", original)

    assert checksums(durable) == before
    verify(durable)


def test_an_interrupted_swap_is_recovered_from_the_previous_verified_copy(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    publish(scratch_campaign(tmp_path, "first"), "m09v-test")
    durable = tmp_path / "evidence" / "m09v-test"
    before = checksums(durable)
    previous = durable.with_name(".m09v-test.previous-0000")
    durable.rename(previous)  # the swap moved the verified copy away and never landed

    def interrupted(source, staged):
        raise RuntimeError("publication interrupted")

    monkeypatch.setattr(evidence_store, "_copy_campaign", interrupted)
    with pytest.raises(RuntimeError, match="publication interrupted"):
        publish(scratch_campaign(tmp_path, "second"), "m09v-test", replace=True)

    assert not previous.exists()
    assert checksums(durable) == before
    verify(durable)


def test_publishing_identical_bytes_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
    source = scratch_campaign(tmp_path)
    publish(source, "m09v-test")
    durable = tmp_path / "evidence" / "m09v-test"
    manifest = digest((durable / "MANIFEST.json").read_bytes())

    again = publish(source, "m09v-test")

    assert again["unchanged"] is True
    assert digest((durable / "MANIFEST.json").read_bytes()) == manifest


def test_control_only_driver_run_seals_a_durable_copy(tmp_path, monkeypatch):
    from tests.evals import m09v_current

    monkeypatch.setattr("tests.evals.evidence_store.EVIDENCE", tmp_path / "evidence")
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
    assert out.is_dir() and not (out / "MANIFEST.json").exists()  # the run directory stays private

"""Offline controls for admitting later five-model waves."""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from tests.evals import m09_later_waves as later
from tests.evals import m09_model_comparison as study
from tests.test_m09_model_comparison import allowances


@pytest.fixture(scope="module")
def inputs():
    return asyncio.run(study.prepare())


@pytest.fixture
def window():
    return datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)


def quota_record(plan, wave, now):
    return {"wave": wave, "manifest_sha256": later.wave_one.MANIFEST,
            "approval_utc": "2026-12-02T11:56:00+00:00", "approval_expiry_utc": "2026-12-05T11:56:00+00:00",
            "providers": allowances(study.wave_plan(plan, wave), now)}


def predecessor(plan, wave, now):
    record = quota_record(plan, wave, now)
    windows = {key: record[key] for key in ("approval_utc", "approval_expiry_utc")}
    windows.update({provider: {key: row[key] for key in ("valid_from_utc", "valid_until_utc")}
                    for provider, row in record["providers"].items()})
    return {"wave": wave, "mode": "live", "status": "partial", "quota_windows": windows,
            "started_utc": now.isoformat(), "finished_utc": (now + timedelta(hours=1)).isoformat(),
            "attempts": [{"provider": "gemini", "http_status": 503, "outcome": "http_failure"}],
            "disabled": {"gemini": "http_failure", "groq": "rate_limited"}}


def test_new_windows_admit_only_original_later_slots(inputs, window):
    plan, _ = inputs
    first = predecessor(plan, 1, window - timedelta(days=1))
    second = predecessor(plan, 2, window)
    second["disabled"]["oss-120b"] = "provider_envelope_failure"
    second["disabled"]["freellm"] = "quota_headers_unverified"
    used = {tuple(row[field] for field in ("case", "context", "arm", "repeat"))
            for row in study.wave_trials(plan, 1)}
    for wave, prior, now in ((2, first, window), (3, second, window + timedelta(days=1))):
        allowance = quota_record(plan, wave, now)
        scoped, profiles, windows, disabled = later.admission(wave, first, prior, allowance, now, plan,
                                                              later.CONTINUATION)
        assert scoped["schedule"] == study.wave_trials(plan, wave)
        keys = {tuple(row[field] for field in ("case", "context", "arm", "repeat")) for row in scoped["schedule"]}
        assert len(keys) == 100 and used.isdisjoint(keys)
        used.update(keys)
        assert {row["arm"] for row in scoped["schedule"]} == study.MODELS.keys()
        assert profiles["freellm"]["discover"] and profiles["freellm"]["balance_requests"] == 1
        assert windows["approval_expiry_utc"] == first["quota_windows"]["approval_expiry_utc"]
        assert disabled == ({} if wave == 2 else {"oss-120b": "provider_envelope_failure",
                                                   "freellm": "quota_headers_unverified"})
    first["attempts"][-1]["http_status"] = 403
    assert later.admission(2, first, first, quota_record(plan, 2, window), window, plan,
                           later.CONTINUATION)[-1] == {"gemini": "http_failure"}


def test_reject_unapproved_expired_or_inadequate_windows(inputs, window):
    plan, _ = inputs
    first = predecessor(plan, 1, window - timedelta(days=1))
    allowance = quota_record(plan, 2, window)
    with pytest.raises(ValueError, match="Explicit owner approval"):
        later.admission(2, first, first, allowance, window, plan, None)
    for key, value, error in (("mode", "mock", "not eligible"), ("status", "stopped", "not eligible")):
        with pytest.raises(ValueError, match=error):
            later.admission(2, first, {**first, key: value}, allowance, window, plan, later.CONTINUATION)
    expiry = study.timestamp(allowance["approval_expiry_utc"])
    with pytest.raises(ValueError, match="authorization expired"):
        later.admission(2, first, first, allowance, expiry, plan, later.CONTINUATION)
    with pytest.raises(ValueError, match="outside its declared window"):
        later.admission(2, first, first, allowance, window - timedelta(seconds=1), plan, later.CONTINUATION)
    with pytest.raises(ValueError, match="original authorization window"):
        later.admission(2, first, first, {**allowance, "approval_expiry_utc": (expiry + timedelta(hours=1)).isoformat()},
                        window, plan, later.CONTINUATION)
    overlapping = deepcopy(first)
    overlapping["quota_windows"]["groq"]["valid_until_utc"] = (window + timedelta(minutes=10)).isoformat()
    with pytest.raises(ValueError, match="Distinct provider quota windows"):
        later.admission(2, first, overlapping, allowance, window, plan, later.CONTINUATION)
    same_day = window + timedelta(hours=3)
    second = predecessor(plan, 2, window)
    with pytest.raises(ValueError, match="new daily window"):
        later.admission(3, first, second, quota_record(plan, 3, same_day), same_day, plan, later.CONTINUATION)
    allowance["providers"]["groq"]["total_tokens_remaining"] -= 1
    with pytest.raises(ValueError, match="daily allowances"):
        later.admission(2, first, first, allowance, window, plan, later.CONTINUATION)


def test_live_admission_rejects_changed_allowance_or_prior_binding(inputs, window, tmp_path, monkeypatch):
    plan, cases = inputs
    first = predecessor(plan, 1, window - timedelta(days=1))
    second = predecessor(plan, 2, window)
    monkeypatch.setattr(study, "PRIVATE", tmp_path)
    monkeypatch.setattr(later, "read_allowance", lambda wave: (quota_record(plan, wave, window), "current"))
    monkeypatch.setattr(later, "wave_snapshot", lambda *_: (second, {}))
    with pytest.raises(ValueError, match="allowance digest"):
        later.live(2, later.CONTINUATION, "changed", plan, cases, first)
    with pytest.raises(ValueError, match="predecessor and allowance"):
        later.live(3, later.CONTINUATION, "current", plan, cases, first)
    (tmp_path / "wave-2").mkdir()
    with pytest.raises(ValueError, match="no redispatch"):
        later.live(2, later.CONTINUATION, "current", plan, cases, first)


def test_snapshot_rejects_changed_attempt_identity_or_request(inputs, window, tmp_path):
    plan, cases = inputs
    trial = study.wave_trials(plan, 2)[0]
    case = cases[trial["case"], trial["context"]]
    raw = later.canonical(study.request_body(trial["arm"], case.request.messages))
    assert later.digest(raw) == trial["request_sha256"]
    tmp_path.chmod(0o700)
    state = {**predecessor(plan, 2, window), "schema": study.SCHEMA,
             "manifest_sha256": later.wave_one.MANIFEST, "completed_cases": [],
             "attempts": [{**trial, "attempt": 1, "exact": {"request": {"sha256": later.digest(raw),
                                                                         "bytes": len(raw)}}}]}
    journal = study.StudyJournal(tmp_path, state, plan["limits"]["max_run_artifact_bytes"])
    journal.save()
    request = tmp_path / "001.request.bin"
    study.atomic_write(request, raw)
    assert later.wave_snapshot(tmp_path, plan, 2)[1][request.name] == raw
    study.atomic_write(request, raw + b" ")
    with pytest.raises(ValueError, match="artifact changed"):
        later.wave_snapshot(tmp_path, plan, 2)
    study.atomic_write(request, raw)
    state["attempts"][0]["repeat"] = 2
    journal.save()
    with pytest.raises(ValueError, match="identity or order changed"):
        later.wave_snapshot(tmp_path, plan, 2)

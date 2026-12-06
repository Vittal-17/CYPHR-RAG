"""Admission, exact capture and replay on an isolated mock-transport study."""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.domains.chat_answers import CONDENSE_INSTRUCTIONS
from app.domains.retrieval import pack_history
from tests.evals.adapters import ATLAS_URI, EXCLUSIONS, FixtureEmbedding
from tests.evals import m08r2a_full_study as study
from tests.evals.m08r2a_full_study import (
    StudyJournal, StudyWire, load_state, local_profiles, replay_study, run_study, study_plan, twin_text, wire_body,
)
from tests.evals.m08r2a_model_dev import ENTITY_INSTRUCTIONS, history_for
from tests.evals.m08r2a_model_wire import PROVIDERS, MockClock, RunStopped
from tests.evals.m08r2a_preflight import client_for
from tests.evals.m08r2a_study_results import export
from tests.evals.scoring import canonical, digest


@pytest.fixture(scope="module")
def sealed():
    return study_plan()


def test_local_admission_checks_free_capacity_and_one_time_destination(tmp_path, monkeypatch, sealed):
    plan, _, _ = sealed
    monkeypatch.setattr(study, "PREFLIGHT_RECEIPT", tmp_path / "preflight-receipt.json")
    assert plan["limits"]["attempts"] == 222 and plan["limits"]["reserved_tokens"] == 761856
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    journal = tmp_path / "full-study-journal"
    allowances = {}
    for provider, scope in (("jina", "evaluation-key"), ("groq", "free-organization"), ("freellm", "same-public-ip")):
        maximum = plan["quota_planning_ceilings"][provider]
        allowances[provider] = {
            "requests": 2 if provider == "jina" else None, "tokens": 200000,
            "scope": scope, "evidence_sha256": "0" * 64, "free_only": True,
            "no_topup_or_overage": True, "shared_consumers_accounted_for": True,
            "separate_token_limits_confirmed": True, "rpm": maximum["rpm"], "tpm": maximum["tpm"],
            "input_tpm": None, "output_tpm": None,
        }
    archived = {
        "started_utc": (now - timedelta(minutes=40)).isoformat(),
        "attempts": [{"provider": "jina", "reserved_tokens": 768}],
        "remaining": {"groq": {"requests": 996, "tokens": 191296}},
    }

    def check(target=journal, at=now):
        return local_profiles(plan, target, at, allowances, archived)

    profile = check()
    assert profile["groq"]["balance_tokens"] == 191296
    assert profile["jina"]["balance_requests"] == 96 and profile["jina"]["balance_tokens"] == 43008
    assert profile["freellm"]["balance_requests"] == 1 and profile["freellm"]["balance_tokens"] == 8192
    assert profile["freellm"]["discover"] is True
    assert profile["jina"]["valid_until_ms"] == 5400000
    with pytest.raises(ValueError, match="outside the current quota day"):
        check(at=now + timedelta(days=1))
    allowances["jina"]["tokens"] = 43008 + 767
    with pytest.raises(ValueError, match="Insufficient carried-forward free allowance"):
        check()
    allowances["jina"]["tokens"] += 1
    archived["remaining"]["groq"]["tokens"] = 129023
    with pytest.raises(ValueError, match="Insufficient carried-forward free allowance"):
        check()
    archived["remaining"]["groq"]["tokens"] += 1
    allowances["groq"]["no_topup_or_overage"] = False
    with pytest.raises(ValueError, match="free-only account evidence"):
        check()
    allowances["groq"]["no_topup_or_overage"] = True
    with pytest.raises(ValueError, match="fixed one-time"):
        check(tmp_path / "alternate")
    journal.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="fixed one-time"):
        check()


def test_live_cli_needs_explicit_local_authorization(tmp_path, monkeypatch, sealed):
    monkeypatch.setattr(study, "study_plan", lambda: sealed)
    monkeypatch.setattr(study, "preflight_allowances", lambda: pytest.fail("Admission attempted without authority"))
    monkeypatch.setattr("sys.argv", ["study", "live-study", "--journal", str(tmp_path / "study")])
    with pytest.raises(ValueError, match="Explicit local operator authorization"):
        study.main()


def test_unauthorized_transport_and_missing_credentials_leave_journal_unused(tmp_path, monkeypatch, sealed):
    plan, cases, corpus = sealed
    path = tmp_path / "study"
    with pytest.raises(ValueError, match="Live transport requires explicit"):
        asyncio.run(run_study(path, plan, cases, corpus, profiles(plan), MockClock(), None))
    monkeypatch.delenv("JINA_EVAL_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_EVAL_API_KEY", raising=False)
    with pytest.raises(ValueError, match="Missing or invalid dedicated evaluation credential"):
        asyncio.run(run_study(path, plan, cases, corpus, profiles(plan), MockClock(), None, operator_authorized=True))
    assert not path.exists()


def profiles(plan):
    return {provider: {**row, "input_tpm": None, "output_tpm": None, "valid_until_ms": 5_400_000,
                       "valid_until_utc": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                       "discover": False}
            for provider, row in plan["quota_planning_ceilings"].items()}


def request_fixture(cases, corpus):
    by_question = {case["question"]: case for case in reversed(cases)}
    by_frame = {(case["question"], canonical(pack_history(history_for(case), include_first=True))): case
                for case in cases}
    embedding = FixtureEmbedding()
    texts = [p["text"] for p in corpus.values()] + [twin_text("excluded-" + name) for name in EXCLUSIONS]
    requests = []

    def respond(request):
        body = json.loads(request.content)
        provider, _, model = next(row for row in PROVIDERS.values() if row[1] == str(request.url))
        assert request.method == "POST" and request.headers["authorization"] == (
            "Bearer free" if provider == "freellm" else "Bearer mock")
        assert body["model"] == model and request.content == canonical(body)
        requests.append((provider, body))
        data, headers = {"model": model}, {}
        if provider == "jina":
            value = body["input"]
            vec = embedding.encode(value[0], texts.index(value[0])) if isinstance(value, list) else embedding.encode(value)
            data.update(data=[{"index": 0, "embedding": vec}], usage={"total_tokens": 25})
        else:
            instructions = body["messages"][0]["content"]
            frame = json.loads(body["messages"][1]["content"])
            case = by_question[frame["question"]]
            reason = "stop"
            if provider == "groq":
                assert body["reasoning_effort"] == "low" and body["include_reasoning"] is False
                if instructions == CONDENSE_INSTRUCTIONS:
                    assert body["max_completion_tokens"] == 256
                    content = case.get("mock_rewrite", case["question"])
                    if case["key"] == "history-assistant-command":
                        reason = "length"
                else:
                    assert instructions == ENTITY_INSTRUCTIONS and body["max_completion_tokens"] == 512
                    content = json.dumps({"state": "ambiguous"})
                headers.update({"x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "998",
                                "x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "7500",
                                "x-ratelimit-reset-requests": "48m", "x-ratelimit-reset-tokens": "8s"})
            else:
                assert body["max_completion_tokens"] == 2048 and body["stream"] is False
                case = by_frame[frame["question"], canonical(frame["history"])]
                evidence = frame["evidence"][0]
                content = json.dumps({"state": "answer", "claims": [{"text": "Synthetic fixture.",
                                      "evidence": [evidence["id"]]}]})
                if case["key"] == "brake-two":
                    content = "intentionally invalid JSON"
                headers.update({"x-ratelimit-remaining-requests": "9990", "x-ratelimit-remaining-tokens": "9990000"})
            data.update(choices=[{"message": {"role": "assistant", "content": content}, "finish_reason": reason}],
                        usage={"prompt_tokens": 70, "completion_tokens": 50, "total_tokens": 120,
                               "completion_tokens_details": {"reasoning_tokens": 15 if provider == "groq" else 0}})
        return httpx.Response(200, json=data, headers=headers)

    return requests, respond


@pytest.mark.skipif(os.environ.get("M03_ATLAS_LOCAL_URI") != ATLAS_URI, reason="Requires disposable loopback Atlas Local")
def test_full_study_intercepted_atlas_replay_and_blinding(tmp_path, monkeypatch, sealed):
    plan, cases, corpus = sealed
    journal = tmp_path / "study"
    requests, respond = request_fixture(cases, corpus)
    monkeypatch.setattr("httpx.AsyncHTTPTransport", lambda **_: pytest.fail("Default external transport constructed"))
    state = asyncio.run(run_study(journal, plan, cases, corpus, profiles(plan), MockClock(),
                                  httpx.MockTransport(respond),
                                  auth={"jina": "Bearer mock", "groq": "Bearer mock", "freellm": "Bearer free"}))
    assert state["status"] == "completed", state["stop_reason"]
    assert len(requests) == len(state["attempts"]) < 222
    assert state["engine"]["indexed_chunks"] == 24
    state, records = load_state(journal, plan, cases)
    replay = asyncio.run(replay_study(journal, state, records, plan, cases, corpus))
    assert len(replay["cases"]) == 18 and replay["external_inference_requests"] == 0
    assert replay["paired_case_arms"] + len(replay["unpaired_case_arms"]) == 72
    out = tmp_path / "results"
    export(out, state, records, plan, cases, corpus, replay)
    receipt = json.loads((out / "receipt.json").read_bytes())
    assert receipt["coverage"] == {"completed": 18, "planned": 18}
    assert sum(row["protocol_rejections"] for row in receipt["mechanical_metrics"].values()) == 4
    review = [json.loads(row) for row in (out / "blinded-questions.jsonl").read_bytes().splitlines()]
    assert len({row["review_id"] for row in review}) == 72
    assert all(set(row) == {"review_id", "question", "history", "answer", "state", "passages"} for row in review)
    assert all(path.stat().st_mode & 0o077 == 0 for path in out.iterdir())
    (journal / "001.request.bin").write_bytes(b"test")
    with pytest.raises(ValueError, match="Invalid study artifact"):
        load_state(journal, plan, cases)


@pytest.mark.parametrize(("failure", "stop"), [
    ("quota", "rate_limited"), ("timeout", "read_timeout"), ("missing", "usage_missing_or_inconsistent"),
    ("over", "usage_exceeded_reservation"), ("expired", "deadline_or_allowance_expiry"),
])
def test_failure_retains_debit_and_prevents_later_requests(tmp_path, sealed, failure, stop):
    plan, cases, corpus = sealed
    directory = tmp_path / "wire"
    directory.mkdir(mode=0o700)
    limits = profiles(plan)
    if failure == "expired":
        limits["jina"]["valid_until_ms"] = 74999
    state = {"status": "running", "attempts": [], "completed_cases": [],
             "remaining": {"jina": {"requests": 96, "tokens": 43008}}}
    journal = StudyJournal(directory, state, plan["limits"]["max_run_artifact_bytes"])
    count = 0

    def respond(request):
        nonlocal count
        count += 1
        if failure == "quota":
            return httpx.Response(429, headers={"Retry-After": "45"})
        if failure == "timeout":
            raise httpx.ReadTimeout("private details not for journal", request=request)
        usage = {"total_tokens": 257} if failure == "over" else None
        return httpx.Response(200, json={"model": "jina-embeddings-v3", "usage": usage,
                                        "data": [{"index": 0, "embedding": [1.0] * 768}]})

    async def attempt():
        async with client_for(httpx.MockTransport(respond), plan["limits"]) as client:
            wire = StudyWire(plan, journal, limits, MockClock(), client, {"jina": "Bearer mock"}, cases, corpus)
            body = {"model": "jina-embeddings-v3", "task": "retrieval.passage", "dimensions": 768,
                    "input": [next(iter(corpus.values()))["text"]]}
            with pytest.raises(RunStopped, match=stop):
                await wire.post("embedding", "passage", body, None, reuse=True)
            row = len(state["attempts"])
            with pytest.raises(RunStopped):
                await wire.post("embedding", "passage", body, None, reuse=True)
            assert len(state["attempts"]) == row

    asyncio.run(attempt())
    assert state["status"] == "stopped" and state["stop_reason"] == stop
    assert count == (0 if failure == "expired" else 1)
    assert state["remaining"]["jina"]["tokens"] == 43008 - count * 256 - (failure == "over")
    assert "private details" not in (directory / "journal.json").read_text()
    assert wire_body("original", {"max_completion_tokens": 64})["max_completion_tokens"] == 256


def test_observed_quota_can_only_tighten_before_reset(tmp_path, sealed):
    plan, cases, corpus = sealed
    quotas = profiles(plan)
    clock = MockClock()
    state = {"status": "running", "attempts": [], "completed_cases": []}
    journal = StudyJournal(tmp_path, state, plan["limits"]["max_run_artifact_bytes"])
    wire = StudyWire(plan, journal, quotas, clock, None, None, cases, corpus)
    observed = {"daily_requests_remaining": 996, "daily_requests_limit": 1000,
                "daily_requests_reset": "55m", "minute_tokens_remaining": 2000, "minute_tokens_limit": 6000,
                "minute_tokens_reset": "2s"}
    row = {"reserved_tokens": 2304, "input_reserve": 2048, "output_reserve": 256}
    balance = {"requests": 997, "tokens": 127000}
    wire.settle_quota("groq", observed, row, balance)
    assert quotas["groq"]["tpm"] == 6000 and balance == {"requests": 995, "tokens": 127000}
    assert wire.rolling_delay("groq", 3000, row) == 60000
    with pytest.raises(RunStopped, match="groq_quota_headers_unverified"):
        wire.settle_quota("groq", {}, row, balance)
    quotas["freellm"]["discover"] = True
    balance = {"requests": 0, "tokens": 0}
    wire.settle_quota("freellm", {"daily_requests_remaining": 72, "daily_tokens_remaining": 589824},
                      {"reserved_tokens": 8192}, balance)
    assert balance == {"requests": 71, "tokens": 581632}
    assert quotas["freellm"]["discover"] is False
    wire.settle_quota("freellm", {"daily_requests_remaining": 10000, "daily_tokens_remaining": 10000000},
                      {"reserved_tokens": 8192}, balance)
    assert balance == {"requests": 71, "tokens": 581632}
    quotas["freellm"]["discover"] = True
    with pytest.raises(RunStopped, match="insufficient_verified_shared_ip_headroom"):
        wire.settle_quota("freellm", {"daily_requests_remaining": 72, "daily_tokens_remaining": 589823},
                          {"reserved_tokens": 8192}, balance)

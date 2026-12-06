"""Test quota policy and stopped-run recovery using only HTTPX mock responses."""

import asyncio

import httpx
import pytest

from tests.evals.m08r2a_model_dev import load_plan
from tests.evals.m08r2a_model_wire import (
    MockWire, RunStopped, fresh_journal, mock_allowances, read_journal, seal_interrupted,
)
from tests.evals.scoring import canonical, digest


def body_and_reply(plan, stage, role):
    spec = plan["models"][stage]
    model = spec["model"]
    if stage == "embedding":
        input_text = "synthetic passage" if role == "query" else ["synthetic passage"]
        body = {"model": model, "input": input_text, "task": spec[f"{role}_task"], "dimensions": 768}
        return body, {"model": model, "data": [{"index": 0, "embedding": [1] + [0] * 767}]}
    body = {"model": model, "messages": [], "temperature": spec["temperature"],
            "max_completion_tokens": plan["limits"]["output_tokens_by_role"][role]}
    body["include_reasoning" if stage == "utility" else "stream"] = False
    return body, {"model": model, "choices": [{"finish_reason": "stop", "message": {"content": "test"}}]}


def sending(wire, stage, role, *, case=None, body_override=None, response_override=None):
    body, response = body_and_reply(wire.plan, stage, role)
    return wire.post(stage, role, body_override or body, response_override or response, case=case,
                     reuse=role in {"query", "passage", "r1"})


@pytest.fixture
def configured(tmp_path):
    plan, _, _ = load_plan()
    return plan, mock_allowances(plan), tmp_path / "run"


@pytest.mark.parametrize(("key", "value"), [
    ("free_only", False), ("confirmed_meter", None), ("confirmed_shared_budget", False),
    ("balance_tokens", 0), ("balance_requests", None),
])
def test_missing_or_paid_allowance_is_rejected_before_journal(configured, key, value):
    plan, allowances, path = configured
    allowances["freellm"][key] = value
    with pytest.raises(ValueError):
        with fresh_journal(path, plan, allowances):
            pytest.fail("Unexpected admission")
    assert not path.exists()


@pytest.mark.parametrize(("profile", "start_ms"), [
    ({}, [0, 3000, 6000, 60000]),
    ({"rpm": 2}, [0, 3000, 60000, 63000]),
    ({"input_tpm": 4096}, [0, 3000, 60000, 63000]),
    ({"output_tpm": 256}, [0, 60000, 120000, 180000]),
])
def test_rolling_groq_combined_requests_and_separate_meters(configured, profile, start_ms):
    plan, allowances, path = configured
    allowances["groq"].update(profile)
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        async def run():
            wire = MockWire(plan, journal, profiles)
            for _ in range(4):
                await sending(wire, "utility", "entity")
            assert [row["start_ms"] for row in wire.ledger] == start_ms
        asyncio.run(run())


@pytest.mark.parametrize("limit", ["balance_tokens", "balance_requests"])
def test_actual_groq_daily_balance_and_cache_hits_survive_stop(configured, limit):
    plan, allowances, path = configured
    allowances["groq"][limit] = 2112 if limit == "balance_tokens" else 1
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        async def run():
            wire = MockWire(plan, journal, profiles)
            response = await sending(wire, "utility", "r1", case="one")
            same = await sending(wire, "utility", "r1", case="one")
            assert same == response and wire.cache_hits["r1"] == 1
            with pytest.raises(RunStopped, match="no_verified_allowance"):
                await sending(wire, "utility", "r1", case="other")
        asyncio.run(run())
    saved = read_journal(path, plan)
    assert saved["stop_reason"] == "no_verified_allowance"
    assert len(saved["attempts"]) == 1 and saved["attempts"][0]["reserved_tokens"] == 2112
    with pytest.raises(FileExistsError):
        with fresh_journal(path, plan, allowances):
            pytest.fail("Unexpected reopen")


def test_freellm_shared_ip_header_lowers_quota_and_exact_header_is_sent(configured):
    plan, allowances, path = configured
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        def respond(request, raw):
            assert request.headers["authorization"] == "Bearer free"
            return httpx.Response(200, content=raw, headers={"X-RateLimit-Remaining-Requests": "2",
                                                           "X-RateLimit-Remaining-Tokens": "6"})
        wire = MockWire(plan, journal, profiles, respond=respond)
        asyncio.run(sending(wire, "generation", "generation"))
        with pytest.raises(RunStopped, match="no_verified_allowance"):
            asyncio.run(sending(wire, "generation", "generation"))
    saved = read_journal(path, plan)
    assert saved["remaining"]["freellm"] == {"requests": 2, "tokens": 6}
    assert saved["attempts"][0]["usage"] is None  # Full unknown-usage debit remains in the journal.


@pytest.mark.parametrize(("error", "code", "outcome"), [
    (429, "rate_limited", "rate_limited"),
    (302, "http_failure", "http_failure"),
    (503, "http_failure", "http_failure"),
    ("read", "read_timeout", "transport_failure"),
    ("total", "attempt_timeout", "transport_failure"),
    ("bad-json", "malformed_response_or_storage_failure", "malformed_response_or_storage_failure"),
    ("bad-model", "malformed_response_or_storage_failure", "malformed_response_or_storage_failure"),
    ("no-quota-headers", "shared_ip_headers_unverified", "shared_ip_headers_unverified"),
])
def test_failed_attempt_is_durable_charged_and_never_retried(configured, error, code, outcome):
    plan, allowances, path = configured
    calls = []
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        def respond(request, raw):
            calls.append(request)
            if error == "read":
                raise httpx.ReadTimeout("Do not expose private details")
            if error == "total":
                raise TimeoutError("Do not expose timeout details")
            if error == "bad-json":
                return httpx.Response(200, content=b'{"duplicate":1,"duplicate":{} }')
            if error == "bad-model":
                return httpx.Response(200, content=raw.replace(b"free-ai", b"other-model"))
            if error == "no-quota-headers":
                return httpx.Response(200, content=raw)
            return httpx.Response(error, headers={"Retry-After": "45", "Location": "https://example.invalid/"})
        wire = MockWire(plan, journal, profiles, respond=respond)
        with pytest.raises(RunStopped, match=code):
            asyncio.run(sending(wire, "generation", "generation"))
        with pytest.raises(RunStopped, match="journal_closed"):
            asyncio.run(sending(wire, "generation", "generation"))
    saved = read_journal(path, plan)
    row, = saved["attempts"]
    assert len(calls) == 1 and row["outcome"] == outcome and row["usage"] is None
    assert row["reserved_tokens"] == 8192 and saved["remaining"]["freellm"]["tokens"] == 10_000_000 - 8192
    assert row.get("retry_after_seconds") == (45 if error == 429 else None)
    assert b"private details" not in (path / "journal.json").read_bytes()


@pytest.mark.parametrize(("usage", "observed", "stop"), [
    (None, None, False),
    ({"prompt_tokens": 32, "completion_tokens": 22, "total_tokens": 54,
      "completion_tokens_details": {"reasoning_tokens": 19}}, 54, False),
    ({"prompt_tokens": 32, "completion_tokens": 22, "total_tokens": 54,
      "completion_tokens_details": {"reasoning_tokens": 23}}, None, False),
    ({"prompt_tokens": 32, "completion_tokens": 400, "total_tokens": 20}, None, True),
])
def test_hidden_reasoning_and_uncertain_usage_never_refund_reserves(configured, usage, observed, stop):
    plan, allowances, path = configured
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        wire = MockWire(plan, journal, profiles)
        _, response = body_and_reply(plan, "utility", "entity")
        response["usage"] = usage
        response["choices"][0]["message"]["reasoning"] = "do not store"
        if stop:
            with pytest.raises(RunStopped, match="usage_exceeded_reservation"):
                asyncio.run(sending(wire, "utility", "entity", response_override=response))
        else:
            data = asyncio.run(sending(wire, "utility", "entity", response_override=response))
            assert "reasoning" not in data["choices"][0]["message"]
    saved = read_journal(path, plan)
    row, = saved["attempts"]
    assert (row["usage"] or {}).get("total_tokens") == observed
    assert saved["remaining"]["groq"]["tokens"] == 200000 - 2304


def test_elapsed_reservation_expiry_stops_before_dispatch(configured):
    plan, allowances, path = configured
    allowances["freellm"]["valid_until_ms"] = 74000
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        wire = MockWire(plan, journal, profiles)
        with pytest.raises(RunStopped, match="deadline_or_allowance_expiry"):
            asyncio.run(sending(wire, "generation", "generation"))
        assert wire.ledger == []


def test_oversized_request_rejects_and_keeps_all_allowance(configured):
    plan, allowances, path = configured
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        wire = MockWire(plan, journal, profiles)
        body, _ = body_and_reply(plan, "embedding", "query")
        body["input"] = "é" * 257
        with pytest.raises(RunStopped, match="request_boundary_rejected"):
            asyncio.run(sending(wire, "embedding", "query", body_override=body))
    state = read_journal(path, plan)
    assert state["attempts"] == [] and state["remaining"]["jina"]["tokens"] == 43008


@pytest.mark.parametrize("cancelled", [False, True])
def test_total_deadline_or_cancellation_consumes_admitted_attempt(configured, cancelled):
    plan, allowances, path = configured
    plan["limits"]["attempt_seconds"] = 0.01
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        async def run():
            started = asyncio.Event()

            async def block(_request, _raw):
                started.set()
                await asyncio.Event().wait()

            wire = MockWire(plan, journal, profiles, respond=block)
            task = asyncio.create_task(sending(wire, "generation", "generation"))
            await asyncio.wait_for(started.wait(), timeout=1)
            if cancelled:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(RunStopped, match="attempt_timeout"):
                    await asyncio.wait_for(task, timeout=1)

        asyncio.run(run())
    state = read_journal(path, plan)
    assert state["stop_reason"] == ("uncertain_cancellation" if cancelled else "attempt_timeout")
    assert state["remaining"]["freellm"]["tokens"] == 10_000_000 - 8192


def test_orphaned_inflight_record_can_only_be_sealed(configured):
    plan, allowances, path = configured
    with fresh_journal(path, plan, allowances) as (journal, _):
        journal.state["attempts"] = [{"attempt": 1, "outcome": "in_flight", "reserved_tokens": 8192}]
        journal.state["remaining"]["freellm"]["tokens"] -= 8192
        journal.save()
        # Capture the state that would survive a process kill before the context exits.
        interrupted = (path / "journal.json").read_bytes()
    (path / "journal.json").write_bytes(interrupted)
    recovered = seal_interrupted(path, plan)
    assert recovered["status"] == "stopped" and recovered["stop_reason"] == "interrupted"
    assert recovered["attempts"][0]["outcome"] == "interrupted_in_flight"
    assert recovered["remaining"]["freellm"]["tokens"] == 10_000_000 - 8192


def test_response_tampering_prevents_offline_cache_use(configured):
    plan, allowances, path = configured
    with fresh_journal(path, plan, allowances) as (journal, profiles):
        wire = MockWire(plan, journal, profiles)
        asyncio.run(sending(wire, "embedding", "query"))
    state = read_journal(path, plan)
    row, = state["attempts"]
    cache = path / "001.response.json"
    assert digest(cache.read_bytes()) == row["saved_sha256"]
    cache.write_bytes(canonical({"bad": "replacement"}))
    with pytest.raises(ValueError, match="response hash mismatch"):
        read_journal(path, plan)

import asyncio
import json

import httpx
import pytest

from tests.evals import hosted_generation as hosted
from tests.evals.adapters import corpus_store
from tests.evals.m09v import evaluate_arm, replay_case, review_records
from tests.evals.m09v_checkpoint import Checkpoint, checkpoint_bytes, checkpoint_lock
from tests.evals.scoring import digest
from tests.test_m09v_hosted_generation import request_data


def test_checkpoint_recovers_uncommitted_completion_through_production_validator(tmp_path, monkeypatch):
    async def run():
        def offline(_, chunks, records, dimensions):
            return corpus_store("offline", chunks, records, dimensions)

        async def no_wait(_):
            pass

        monkeypatch.setattr(asyncio, "sleep", no_wait)
        corpus = hosted.frozen_corpus()
        boundary = hosted.SyntheticBoundary()
        control, traces = await evaluate_arm(corpus, boundary, store_factory=offline)
        binding = {"case_order": list(traces), "isolation_probes": control["isolation_probes"], "cases": {
            cid: {"prompt_sha256": digest(trace.payload), "reserved_tokens": hosted.payload_reservation(trace.payload)}
            for cid, trace in traces.items()
        }}
        path = tmp_path / "checkpoint.json"
        seed = [{"request": 1, "reserved_tokens": 4000, "usage": None}]
        replay = replay_case(corpus, traces)

        def load():
            return Checkpoint(path, binding, [], seed, replay)

        checkpoint = load()
        await checkpoint.begin()
        case_id = next(iter(traces))
        signature = binding["cases"][case_id]
        attempt = {"request": 2, "usage": None, "http_status": None, "reserved_tokens": signature["reserved_tokens"],
                   "started_utc": hosted.utc_now(), "outcome": "in_flight"}
        checkpoint.start_attempt(case_id, signature["prompt_sha256"], attempt)
        checkpoint = load()
        assert checkpoint.budget().requests == 2
        await checkpoint.begin()
        assert checkpoint.attempts[-1]["record"]["outcome"] == "interrupted_in_flight"
        attempt.update(request=3, started_utc=hosted.utc_now())
        checkpoint.start_attempt(case_id, signature["prompt_sha256"], attempt)
        raw = {"model": "free-ai", "usage": None, "choices": [{
            "finish_reason": "stop", "message": {
                "content": '{"state":"partial_answer","claims":[{"text":"A detail.","evidence":["C1"]}]}', "refusal": None,
            },
        }]}
        checkpoint.finish_attempt({**attempt, "outcome": "completion_received", "http_status": 200,
                                   "response_model": "free-ai", "ended_utc": hosted.utc_now()}, raw)

        checkpoint = load()
        await checkpoint.begin()
        outbound = []

        def respond(wire):
            outbound.append(wire.content)
            return httpx.Response(200, json={"model": "free-ai", "choices": [{"message": {"content": "bad"}}]})

        async with hosted.hosted_http(transport=httpx.MockTransport(respond)) as http:
            adapter = hosted.HostedCompletion(http, boundary, checkpoint.budget(), checkpoint)
            arm, _ = await evaluate_arm(corpus, boundary, hosted=adapter, controls=traces,
                                        store_factory=offline, journal=checkpoint)
        checkpoint.finish({"reason": "Stopped after two consecutive failures", "resume_allowed": True})
        assert len(outbound) == 2 and outbound == [trace.payload for trace in list(traces.values())[1:3]]
        assert [row["state"] for row in arm["cases"]] == ["partial_answer", "abstain", "abstain"]
        assert arm["failure"]["reason"] == "Stopped after two consecutive failures"
        assert len(list(review_records([arm]))) == 1
        assert load().budget().requests == 5
        assert load().budget().token_allowance_consumed == 4000 + sum(
            entry["record"]["reserved_tokens"] for entry in checkpoint.attempts)
        assert [segment["stop"]["reason"] for segment in load().segments] == [
            "interrupted", "interrupted", "Stopped after two consecutive failures",
        ]

        with pytest.raises(ValueError, match="Duplicate"):
            checkpoint.commit_case(arm["cases"][0])

    asyncio.run(run())


@pytest.mark.parametrize("change", ["hash", "binding", "prompt", "model", "duplicate", "reservation", "number", "artifact"])
def test_checkpoint_rejects_tampering(tmp_path, change):
    path = tmp_path / "checkpoint.json"
    binding = {"case_order": ["one", "two"], "protocol": {"model": "free-ai"}, "frozen_sha256": {"artifact": "fixed"},
               "cases": {"one": {"prompt_sha256": "first", "reserved_tokens": 10}, "two": {"prompt_sha256": "second"}}}
    checkpoint = Checkpoint(path, binding, [], [], None)
    checkpoint.segments.append({"number": 1, "started_utc": hosted.utc_now(), "ended_utc": None, "stop": None})
    checkpoint.start_attempt("one", "first", {"request": 1, "started_utc": hosted.utc_now(), "outcome": "in_flight",
                                              "reserved_tokens": 10, "usage": None})
    envelope = json.loads(path.read_bytes())
    state = envelope["state"]
    if change == "binding":
        binding["protocol"]["transport"] = "changed"
    elif change == "model":
        state["binding"]["protocol"]["model"] = "changed"
    elif change == "artifact":
        state["binding"]["frozen_sha256"]["artifact"] = "changed"
    elif change == "duplicate":
        state["runs"][0]["cases"] = [{"id": "one"}, {"id": "one"}]
    elif change == "reservation":
        state["attempts"][0]["record"]["reserved_tokens"] = 11
    elif change == "number":
        state["attempts"][0]["record"]["request"] = 2
    else:
        state["attempts"][0]["prompt_sha256"] = "changed"
    if change != "hash":
        envelope["sha256"] = digest(checkpoint_bytes(state))
    path.write_bytes(checkpoint_bytes(envelope))
    with pytest.raises(ValueError):
        Checkpoint(path, binding, [], [], None)


@pytest.mark.parametrize(("exception", "code"), [
    (httpx.ConnectTimeout, "connect_timeout"), (httpx.ReadTimeout, "read_timeout"),
    (httpx.WriteTimeout, "write_timeout"), (httpx.RemoteProtocolError, "protocol_error"),
    (httpx.ConnectError, "connect_error"), (TimeoutError, "attempt_timeout"),
])
def test_sanitized_transport_classification(exception, code):
    assert hosted.transport_error(exception("sensitive details")) == code


def test_rate_limit_stops_without_retry_and_reports_timeout_config():
    async def run():
        boundary, request, _ = await request_data()

        def respond(wire):
            assert wire.extensions["timeout"] == {"connect": 10.0, "read": 60.0, "write": 10.0, "pool": 10.0}
            return httpx.Response(429, headers={"Retry-After": "90"}, content=b"do not copy this body")

        async with hosted.hosted_http(transport=httpx.MockTransport(respond)) as http:
            adapter = hosted.HostedCompletion(http, boundary, hosted.AttemptBudget())
            with pytest.raises(hosted.HostedFailure, match="http_failure"):
                await adapter.create(**request)
        assert len(adapter.attempts) == 1 and not adapter.attempts[0]["retryable"]
        assert "do not copy" not in str(adapter.attempts)

    asyncio.run(run())


def test_concurrent_writers_refused(tmp_path):
    with checkpoint_lock(tmp_path), pytest.raises(ValueError, match="Another"):
        with checkpoint_lock(tmp_path):
            pytest.fail("Concurrent writer opened checkpoint")


def test_independent_attempts_wait_three_seconds(monkeypatch):
    async def run():
        now = 100.0

        async def sleep(seconds):
            nonlocal now
            now += seconds

        monkeypatch.setattr(hosted, "monotonic", lambda: now)
        monkeypatch.setattr(hosted.asyncio, "sleep", sleep)
        budget = hosted.AttemptBudget()
        await budget.reserve(400)
        now += 0.5
        await budget.reserve(400)
        assert budget.last_started == 103.0
        assert budget.requests == 2 and budget.token_allowance_consumed == 800

    asyncio.run(run())

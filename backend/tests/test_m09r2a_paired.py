"""Mock coverage for the one-shot comparison and its exact data boundary."""

import asyncio
import json
from collections import Counter
from datetime import datetime, timezone

import httpx
import pytest

from tests.evals import m09r2a_paired as paired
from tests.evals.m08r2a_model_wire import MockClock
from tests.evals.scoring import digest


@pytest.fixture(scope="module")
def sealed():
    return paired.load()


def test_sealed_schedule_counterbalances_and_only_changes_grounding(sealed):
    plan, cases, controls, _, _ = sealed
    assert json.loads(paired.MANIFEST.read_bytes()) == plan
    assert len(plan["protected_sha256"]) == 26
    assert set(controls) == {"gate-ordinal", "hidden-toggle"}
    assert plan["limits"]["attempts"] == 64 and plan["limits"]["reserved_tokens"] == 524288
    positions = Counter((index % 4, slot["policy"], slot["repeat"])
                        for index, slot in enumerate(plan["schedule"]))
    assert set(positions.values()) == {4} and len(positions) == 16
    for key, case in cases.items():
        old, new = case.bodies.values()
        assert {k: v for k, v in old.items() if k != "messages"} == {
            k: v for k, v in new.items() if k != "messages"}
        assert old["model"] == "free-ai" and old["max_completion_tokens"] == 2048 and old["temperature"] == 0.2
        before, after = [json.loads(body["messages"][1]["content"]) for body in (old, new)]
        assert after == {**before, "history": [row for row in before["history"] if row["speaker"] == "user"]}
        assert before["evidence"] == [row.prompt_data() for row in case.evidence.values()]
        assert len({trial["request_sha256"] for trial in plan["schedule"] if trial["case"] == key}) == 2
    assert paired.offline_boundary_controls()["user_antecedent_lost_after_history_packing"]


def reply(content='{"state":"clarify"}', *, quota=10_000_000, finish="stop", usage=True):
    return httpx.Response(200, headers={"x-ratelimit-remaining-requests": "1000",
                                       "x-ratelimit-remaining-tokens": str(quota)}, json={
        "model": "free-ai", "choices": [{"finish_reason": finish, "message": {"content": content}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020} if usage else None,
    })


def run(tmp_path, sealed, responder):
    plan, cases, _, allowance, _ = sealed
    path = tmp_path / "journal"
    calls = []

    def handle(request):
        assert str(request.url) == plan["models"]["generation"]["endpoint"] and request.method == "POST"
        assert request.headers["authorization"] == "Bearer free"
        assert not request.headers.get("cookie")
        assert digest(request.content) == plan["schedule"][len(calls)]["request_sha256"]
        calls.append(request)
        return responder(request, len(calls))

    profiles = paired.admission(plan, allowance, datetime.now(timezone.utc), mock=True)
    state = asyncio.run(paired.execute(path, plan, cases, profiles, MockClock(), httpx.MockTransport(handle)))
    return path, calls, state


def test_mock_receipt_replays_variation_and_blinds_all_outputs(tmp_path, sealed):
    plan, cases, controls, _, _ = sealed

    def respond(request, index):
        frame = json.loads(json.loads(request.content)["messages"][1]["content"])
        claim = {"text": frame["evidence"][0]["text"], "evidence": ["C1"]}
        if index == 6:
            return reply("bad JSON")
        if index in (2, 4):
            return reply('{"state":"abstain"}')
        return reply(json.dumps({"state": "answer", "claims": [claim]}))

    path, calls, state = run(tmp_path, sealed, respond)
    assert state["status"] == "completed" and len(calls) == 64
    assert sum(row["reserved_tokens"] for row in state["attempts"]) == 524288
    out = tmp_path / "review"
    result = paired.export(path, out, plan, cases, controls)
    assert result["validated_responses"] == 64
    receipt = json.loads((out / "receipt.json").read_bytes())
    assert receipt["reported_usage"]["total_tokens"] == 64 * 1020
    assert sum(row["all_received"]["protocol_rejections"] for row in receipt["outcomes"].values()) == 1
    assert all(row["raw_content_changed"] for policy in receipt["outcomes"].values()
               for row in policy["within_policy_variation"] if row["case"] == plan["schedule"][0]["case"])
    questions = [json.loads(row) for row in (out / "blinded-questions.jsonl").read_text().splitlines()]
    claims = [json.loads(row) for row in (out / "blinded-claims.jsonl").read_text().splitlines()]
    assert len(questions) == 64 and len(claims) == 61
    assert len({row["review_id"] for row in questions + claims}) == 125
    assert all(not {"case", "policy", "repeat", "attempt", "expected_state", "score"}.intersection(row)
               for row in questions + claims)
    first = path / "001.request.bin"
    first.write_bytes(first.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Exact paired request changed"):
        paired.read_results(path, plan, cases)


@pytest.mark.parametrize(("responder", "code"), [
    (lambda request, _: httpx.Response(429, headers={"Retry-After": "8"}), "rate_limited"),
    (lambda request, _: httpx.Response(307, headers={"Location": "https://example.invalid"}), "http_failure"),
    (lambda request, _: httpx.Response(200, json={"model": "different-model"}), "malformed_response_or_storage_failure"),
    (lambda request, _: reply(quota=9000), "insufficient_verified_shared_ip_headroom"),
    (lambda request, _: reply(usage=False), "usage_missing_or_inconsistent"),
])
def test_failures_stop_and_keep_first_debit(tmp_path, sealed, responder, code):
    path, calls, state = run(tmp_path, sealed, responder)
    assert len(calls) == 1 and state["status"] == "stopped" and state["stop_reason"] == code
    assert state["attempts"][0]["reserved_tokens"] == 8192
    plan, cases, controls, _, _ = sealed
    out = tmp_path / "review"
    assert paired.export(path, out, plan, cases, controls)["validated_responses"] == 0
    with pytest.raises(FileExistsError):
        run(tmp_path, sealed, responder)


def test_read_timeout_stops_without_retry_and_unapproved_live_call_is_blocked(tmp_path, sealed):
    def timeout(request, _):
        raise httpx.ReadTimeout("synthetic", request=request)

    _, calls, state = run(tmp_path, sealed, timeout)
    assert len(calls) == 1 and state["stop_reason"] == "read_timeout"
    plan, cases, _, allowance, _ = sealed
    profiles = paired.admission(plan, allowance, datetime.now(timezone.utc), mock=True)
    with pytest.raises(ValueError, match="Explicit local authorization"):
        asyncio.run(paired.execute(tmp_path / "live", plan, cases, profiles, MockClock()))
    assert not (tmp_path / "live").exists()

"""The current diagnostic must exercise the production runtime, not the retired one.

These controls run the real evaluator over an in-process mock transport: the
production retrieval service (comparison coverage on), the V2 answer prompt, the
production isolation probes, a no-dispatch clarification case and the exact
request bytes and reservation the runtime generates.
"""

import asyncio
import json

import httpx
import pytest

from tests.evals.hosted_generation import (
    ENDPOINT, MODEL, HostedCompletion, configure_campaign, frozen_corpus, hosted_http, payload_reservation,
)
from tests.evals.m09v import ControlTrace
from tests.evals.m09v_checkpoint import Checkpoint
from tests.evals.m09v_production import (
    ProductionBoundary, ProductionRetrieval, ProductionTrace, dispatch_order, evaluate_arm, frame_difference,
    reservation, runtime_identity,
)
from tests.evals.protocol import ProtocolFixture
from tests.evals.scoring import digest


def run(coroutine):
    return asyncio.run(coroutine)


def subset_corpus():
    """A bounded corpus: the defect case, a follow-up and a distractor case."""
    corpus = frozen_corpus()
    return {**corpus, "cases": [case for case in corpus["cases"] if case["id"] in
                                {"conflict-02", "follow-01", "attack-01", "fact-01"}]}


def messages(content):
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 6}}


def test_runtime_identity_pins_production_retrieval_and_the_v2_prompt():
    from app.domains.chat_answers import ANSWER_INSTRUCTIONS, ANSWER_INSTRUCTIONS_V2

    identity = runtime_identity()
    assert identity["comparison_coverage"] is True and identity["retrieval"] == "production"
    assert identity["answer_prompt"] == "v2"
    assert identity["answer_instructions_sha256"] == digest(ANSWER_INSTRUCTIONS_V2.encode())
    assert identity["answer_instructions_sha256"] != digest(ANSWER_INSTRUCTIONS.encode())
    assert ProductionRetrieval._comparison_coverage is True
    # The archived lane keeps its historical defaults.
    assert ControlTrace.instructions is ANSWER_INSTRUCTIONS


def test_the_production_control_serves_both_conflict_positions_and_reproduces():
    corpus, boundary = subset_corpus(), ProductionBoundary()
    first, _ = run(evaluate_arm(corpus, boundary, store="offline"))
    second, _ = run(evaluate_arm(corpus, boundary, store="offline"))
    assert first["complete"] and second["complete"]
    assert first["isolation_failures"] == 0 and first["isolation_probes"] == second["isolation_probes"]
    assert [row["ranked"] for row in first["cases"]] == [row["ranked"] for row in second["cases"]]

    row = next(item for item in first["cases"] if item["id"] == "conflict-02")
    assert {"policy2", "station2"} <= set(row["ranked"])
    prompted = {(entry["filename"], entry.get("page_start"), entry["text"])
                for entry in row["prompt_data"]["evidence"]}
    for passage in ("policy2", "station2"):
        source = corpus["evidence"][passage]
        assert (source["filename"], source["page"], source["text"]) in prompted


def test_the_gate_off_runtime_still_lacks_the_conflict_position():
    from tests.evals.m09v import evaluate_arm as historical_arm
    from tests.evals.m09v_production import ProductionBoundary
    from tests.evals.hosted_generation import SyntheticBoundary

    corpus = frozen_corpus()
    gate_off, _ = run(historical_arm(corpus, SyntheticBoundary()))
    production, _ = run(evaluate_arm(corpus, ProductionBoundary(), store="offline"))
    difference = frame_difference(gate_off, production)
    assert difference["gate_off_complete"] and difference["production_complete"]
    conflict = difference["cases"]["conflict-02"]
    assert conflict["ranked"]["production"] == [
        "policy2", "station4", "notes2", "signal3", "lab3", "station2",
    ]
    assert "station2" not in conflict["ranked"]["gate_off"]
    assert conflict["answer_prompt_sha256"]["gate_off"] != conflict["answer_prompt_sha256"]["production"]


def test_the_reservation_counts_requests_not_cases():
    from types import SimpleNamespace

    corpus, boundary = subset_corpus(), ProductionBoundary()
    arm, traces = run(evaluate_arm(corpus, boundary, store="offline"))
    reserved = reservation(traces)

    dispatched = dispatch_order(traces)
    assert arm["complete"] and len(arm["cases"]) == len(corpus["cases"])
    assert set(reserved["per_case"]) == set(dispatched)
    assert reserved["requests"] >= len(dispatched)          # condensation adds requests
    assert sum(item["requests"] for item in reserved["per_case"].values()) == reserved["requests"]
    assert traces["follow-01"].condensation_payloads        # a follow-up costs a second request
    assert reserved["per_case"]["follow-01"]["requests"] == 2

    # A case the runtime answers without a completion costs nothing and is not
    # part of the dispatch order; a case count is never a request count.
    unanswered = {"silent-01": SimpleNamespace(payload=None, condensation_payloads=[])}
    assert reservation(unanswered)["requests"] == 0
    assert reservation(unanswered)["per_case"] == {}
    assert dispatch_order(unanswered) == []


def test_the_current_evaluator_dispatches_exact_bytes_through_the_mock_transport(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.evals.hosted_generation.INTERVAL_SECONDS", 0.0)
    corpus, boundary = subset_corpus(), ProductionBoundary()
    control, traces = run(evaluate_arm(corpus, boundary, store="offline"))
    assert control["complete"] and control["isolation_failures"] == 0

    # The mock answers with exactly what the local protocol returns for the same
    # request, so a dispatch that differs from the control cannot pass unnoticed.
    protocol, expected = ProtocolFixture("v2"), {}
    for case_id in traces:
        for payload in ([traces[case_id].payload] if traces[case_id].payload else []) + traces[case_id].condensation_payloads:
            body = json.loads(payload)
            answer = run(protocol.create(model=MODEL, messages=body["messages"]))
            expected[digest(payload)] = answer.choices[0].message.content

    sent = []

    def handler(request):
        assert str(request.url).startswith(ENDPOINT)
        body = json.loads(request.content)
        sent.append((request.content, body))
        key = digest(request.content)
        assert key in expected, "the runtime posted a request the control never authorized"
        return httpx.Response(200, json=messages(expected[key]))

    dispatch = dispatch_order(traces)
    reserved = reservation(traces)
    binding = {"case_order": dispatch, "isolation_probes": control["isolation_probes"],
               "cases": {case_id: {"prompt_sha256": digest(traces[case_id].payload),
                                   "reserved_tokens": payload_reservation(traces[case_id].payload),
                                   "requests": 1}
                         for case_id in dispatch}}
    configure_campaign(max_requests=reserved["requests"] + 1, max_tokens=reserved["reserved_tokens"] + 4096,
                       retry_limit=0)
    checkpoint = Checkpoint(tmp_path / "checkpoint.json", binding, [], [], None)
    run(checkpoint.begin())

    async def exercise():
        async with hosted_http(transport=httpx.MockTransport(handler)) as http:
            hosted = HostedCompletion(http, boundary, checkpoint.budget(), checkpoint)
            outcome = await evaluate_arm(corpus, boundary, hosted=hosted, controls=traces, store="offline",
                                         journal=checkpoint)
            return outcome, hosted

    (arm, hosted_traces), hosted = run(exercise())
    posted_condensation = [attempt for attempt in hosted.attempts if attempt.get("condensation")]

    from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS

    assert arm["complete"] and arm["isolation_failures"] == 0
    assert [row["id"] for row in arm["cases"]] == [row["id"] for row in control["cases"]]
    assert checkpoint.runs[0]["isolation_probes"] is not None
    assert checkpoint.runs[0]["isolation_probes"] == control["isolation_probes"]

    answer_bytes = {payload for case_id in dispatch for payload in [traces[case_id].payload]}
    condensation = [payload for case_id in traces for payload in traces[case_id].condensation_payloads]
    posted = {content for content, _ in sent}
    assert posted == answer_bytes | set(condensation)          # exact request bytes, nothing else
    assert all(body["messages"][0]["content"] == ANSWER_INSTRUCTIONS_V2
               for content, body in sent if digest(content) in answer_bytes)
    assert all(body["messages"][0]["content"] == CONDENSE_INSTRUCTIONS
               for content, body in sent if digest(content) in set(condensation))

    # Answers are journaled per case; condensation is dispatched and charged but
    # carries no answer-prompt binding, so it is accounted in the transport.
    answer_reserved = sum(reserved["per_case"][case_id]["reserved_tokens"] for case_id in dispatch) - \
        sum(payload_reservation(payload) for case_id in dispatch for payload in traces[case_id].condensation_payloads)
    assert checkpoint.budget().requests == len(dispatch)
    assert checkpoint.budget().token_allowance_consumed == answer_reserved
    assert len(checkpoint.attempts) == len(dispatch)
    assert all(entry["record"]["outcome"] == "completion_received" for entry in checkpoint.attempts)
    assert len(posted_condensation) == len(condensation) > 0
    assert all(attempt.get("condensation") is True for attempt in posted_condensation)
    assert sum(attempt["reserved_tokens"] for attempt in posted_condensation) == \
        sum(payload_reservation(payload) for payload in condensation)
    assert reservation(hosted_traces)["reserved_tokens"] == reserved["reserved_tokens"]
    assert [row["dispatched"] for row in arm["cases"]] == [row["dispatched"] for row in control["cases"]]

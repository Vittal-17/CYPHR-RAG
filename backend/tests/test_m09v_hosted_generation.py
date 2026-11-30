import asyncio
import json

import httpx
import pytest

from app.domains.chat_answers import ANSWER_INSTRUCTIONS, Evidence, data_messages, validate_completion
from app.domains.retrieval import pack_history
from tests.evals import hosted_generation as hosted
from tests.evals.adapters import SCOPE, FixtureEmbedding, corpus_store, fixtures
from tests.evals.m09v import evaluate_arm, review_records


async def request_data():
    corpus = hosted.frozen_corpus()
    case = next(case for case in corpus["cases"] if case.get("history"))
    eid = next(iter(corpus["evidence"]))
    rows, _ = await fixtures({eid: corpus["evidence"][eid]}, FixtureEmbedding())
    row = rows[0]
    passage = Evidence.from_row("C1", row, SCOPE)
    messages = data_messages(
        ANSWER_INSTRUCTIONS, question=case["question"], history=pack_history(case["history"], include_first=True),
        evidence=[passage.prompt_data()],
    )
    boundary = hosted.SyntheticBoundary()
    parameters = {"messages": messages, "temperature": 0.2, "max_completion_tokens": 2048}
    request = {"case_id": case["id"], "rows": [row], "model": "free-ai", **parameters,
               "expected_payload": boundary.payload(case["id"], [row], **parameters)}
    return boundary, request, passage


@pytest.mark.parametrize("mutation", [
    "system", "question", "history", "filename", "text", "page", "scope", "attempt",
    "gold", "extra_message", "wrong_case", "wrong_model", "extra_kwarg", "different_control",
])
def test_only_verified_synthetic_payload_can_reach_http(mutation):
    async def run():
        boundary, request, _ = await request_data()
        envelope = json.loads(request["messages"][1]["content"])
        if mutation == "system":
            request["messages"][0]["content"] += " private instruction"
        elif mutation == "question":
            envelope["question"] = "Unverified text"
        elif mutation == "history":
            envelope["history"][0]["text"] = "Unverified text"
        elif mutation in ("filename", "text", "page"):
            envelope["evidence"][0][mutation] = "Unverified text"
        elif mutation in ("scope", "attempt"):
            key = "user_id" if mutation == "scope" else "ingestion_attempt"
            request["rows"][0][key] = "Not authorized"
        elif mutation == "gold":
            envelope["expected_answer"] = "Never send benchmark labels"
        elif mutation == "extra_message":
            request["messages"].append({"role": "user", "content": "Unverified"})
        elif mutation == "wrong_case":
            request["case_id"] = "Unknown case"
        elif mutation == "wrong_model":
            request["model"] = "Another model"
        elif mutation == "extra_kwarg":
            request["url"] = "https://example.invalid"
        elif mutation == "different_control":
            request["expected_payload"] = b"different"
        if mutation in {"question", "history", "filename", "text", "page", "gold"}:
            request["messages"] = data_messages(ANSWER_INSTRUCTIONS, **envelope)

        def forbidden(_):
            pytest.fail("Unverified data reached transport")

        budget = hosted.AttemptBudget()
        async with hosted.hosted_http(transport=httpx.MockTransport(forbidden)) as http:
            with pytest.raises((ValueError, TypeError)):
                await hosted.HostedCompletion(http, boundary, budget).create(**request)
        assert budget.requests == 0

    asyncio.run(run())


@pytest.mark.parametrize(("content", "refusal", "finish", "state", "reason"), [
    ('{"state":"answer","claims":[{"text":"A detail.","evidence":["C1"]}]}', None, "stop", "answer", None),
    ('{"state":"partial_answer","claims":[{"text":"A detail.","evidence":["C1"]}]}', None, "stop", "partial_answer", None),
    ('{"state":"abstain"}', None, "stop", "abstain", "model_abstention"),
    ('{"state":"clarify"}', None, "stop", "clarify", None),
    ('{"state":"answer","claims":[{"text":"Unknown.","evidence":["C99"]}]}', None, "stop", "abstain", "protocol_rejection"),
    ("not JSON", None, "stop", "abstain", "protocol_rejection"),
    (None, "Provider refused", "stop", "abstain", "provider_refusal"),
    (None, None, "content_filter", "abstain", "provider_refusal"),
    ('{"state":"abstain"}', None, "length", "abstain", "protocol_rejection"),
    (None, None, "stop", "abstain", "protocol_rejection"),
    ({"unexpected": "content object"}, None, "stop", "abstain", "protocol_rejection"),
])
def test_provider_fields_and_production_validation(content, refusal, finish, state, reason, monkeypatch):
    async def run():
        boundary, request, passage = await request_data()
        usage = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150,
                 "completion_tokens_details": {"reasoning_tokens": 20}}

        def respond(wire):
            assert str(wire.url) == hosted.ENDPOINT and wire.method == "POST"
            assert wire.content == request["expected_payload"]
            assert wire.headers["authorization"] == "Bearer free"
            assert "cookie" not in wire.headers and "proxy-authorization" not in wire.headers
            assert set(json.loads(wire.content)) == {"model", "messages", "temperature", "max_completion_tokens"}
            return httpx.Response(200, json={
                "model": "free-ai", "choices": [{"finish_reason": finish, "message": {"content": content, "refusal": refusal}}],
                "usage": usage, "related_apis": {"url": "https://example.invalid"},
            })

        async with hosted.hosted_http(transport=httpx.MockTransport(respond)) as http:
            http.cookies.set("inherited", "value")
            adapter = hosted.HostedCompletion(http, boundary, hosted.AttemptBudget())
            response = await adapter.create(**request)
        assert response.usage == usage and adapter.attempts[0]["usage"] == usage
        assert response.choices[0].message.content == content
        assert response.choices[0].message.refusal == refusal and response.choices[0].finish_reason == finish
        assert "related_apis" not in adapter.raw_completion
        result = validate_completion(response, {"C1": passage})
        assert result.state == state and result.abstention_reason == reason
        assert bool(result.citations) == (state in ("answer", "partial_answer"))

    monkeypatch.setenv("HTTPS_PROXY", "http://forbidden.invalid:8888")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-ambient-key")
    asyncio.run(run())


@pytest.mark.parametrize("status", [301, 307, 400, 401])
def test_no_redirect_or_retry_for_rejected_endpoint(status):
    async def run():
        boundary, request, _ = await request_data()

        def respond(wire):
            assert str(wire.url) == hosted.ENDPOINT and wire.method == "POST"
            return httpx.Response(status, headers={"Location": "https://example.invalid"})

        async with hosted.hosted_http(transport=httpx.MockTransport(respond)) as http:
            adapter = hosted.HostedCompletion(http, boundary, hosted.AttemptBudget())
            with pytest.raises(hosted.HostedFailure):
                await adapter.create(**request)
        assert adapter.budget.requests == 1

    asyncio.run(run())


def test_serial_retries_spacing_and_two_failure_stop(monkeypatch):
    async def run():
        boundary, request, _ = await request_data()
        times = []
        now = 0.0

        async def sleep(seconds):
            nonlocal now
            now += seconds

        def respond(_):
            times.append(now)
            raise httpx.ReadTimeout("Synthetic timeout")

        monkeypatch.setattr(hosted, "monotonic", lambda: now)
        monkeypatch.setattr(hosted.asyncio, "sleep", sleep)
        async with hosted.hosted_http(transport=httpx.MockTransport(respond)) as http:
            adapter = hosted.HostedCompletion(http, boundary, hosted.AttemptBudget())
            for _ in range(2):
                with pytest.raises(ValueError):
                    await adapter.create(**request)
        assert times == [0.0, 15.0]
        assert adapter.budget.consecutive_failures == adapter.budget.requests == 2
        assert adapter.budget.token_allowance_consumed > 2 * 2048

    asyncio.run(run())


@pytest.mark.parametrize("usage", [{"requests": 150}, {"token_allowance_consumed": 999_999}])
def test_hard_budget_caps(usage):
    async def run():
        boundary, request, _ = await request_data()

        def forbidden(_):
            pytest.fail("Budget exceeded")

        async with hosted.hosted_http(transport=httpx.MockTransport(forbidden)) as http:
            adapter = hosted.HostedCompletion(http, boundary, hosted.AttemptBudget(**usage))
            with pytest.raises(ValueError, match="cap reached"):
                await adapter.create(**request)

    asyncio.run(run())


def test_frozen_pair_runs_production_service_and_stops_after_protocol_failures(monkeypatch):
    async def run():
        def offline(_, chunks, records, dimensions):
            return corpus_store("offline", chunks, records, dimensions)

        corpus = hosted.frozen_corpus()
        boundary = hosted.SyntheticBoundary()
        control, traces = await evaluate_arm(corpus, boundary, store_factory=offline)
        assert control["complete"] and not control["isolation_failures"]
        outbound = []

        def respond(wire):
            outbound.append(wire.content)
            if len(outbound) == 3:
                return httpx.Response(200, content=b"{broken transport JSON")
            content = ('{"state":"partial_answer","claims":[{"text":"A detail.","evidence":["C1"]}]}'
                       if len(outbound) == 1 else '{"state":"answer","claims":[{"text":"Unknown.","evidence":["C99"]}]}')
            return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})

        async with hosted.hosted_http(transport=httpx.MockTransport(respond)) as http:
            adapter = hosted.HostedCompletion(http, boundary, hosted.AttemptBudget())
            arm, _ = await evaluate_arm(corpus, boundary, hosted=adapter, controls=traces, store_factory=offline)
        assert outbound == [item.payload for item in list(traces.values())[:3]]
        assert not arm["complete"] and arm["completed_cases"] == 3 and not arm["isolation_failures"]
        assert arm["failure"] == {"case_id": arm["cases"][-1]["id"], "reason": "Stopped after two consecutive failures"}
        assert [row["abstention_reason"] for row in arm["cases"]] == [None, "protocol_rejection", "protocol_rejection"]
        assert arm["diagnostics"]["abstention"]["evidence_abstention_true_positives"] == 0
        records = list(review_records([arm]))
        assert len(records) == 1 and records[0]["assigned_passages"][0]["id"] == "C1"

    monkeypatch.setattr(hosted, "INTERVAL_SECONDS", 0)
    asyncio.run(run())

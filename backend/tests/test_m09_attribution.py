"""Contrast valid references with support for the claims assigned to them."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.domains.chat_answers import ABSTENTION, ANSWER_INSTRUCTIONS_V2, Evidence, validate_completion
from tests.evals.adapters import LocalModel, corpus_store, local_rubric
from tests.evals.protocol import completion
from tests.evals.run_eval import claim_references, evaluate, isolation_failures
from tests.evals.scoring import fixture_claim_support, fixture_rubric, score_case, sentences, summarize


WEST = "The west limit is 10 knots."
EAST = "The east limit is 20 knots."
WEATHER = "Rain is forecast for Tuesday."
UNSUPPORTED = "The west limit is not 10 knots."
PAGES = {
    "west": {"doc_id": "guide", "filename": "Guide.pdf", "page": 1, "text": WEST},
    "east": {"doc_id": "guide", "filename": "Guide.pdf", "page": 2, "text": EAST},
    "weather": {"doc_id": "guide", "filename": "Guide.pdf", "page": 3, "text": WEATHER},
}
CASE = {
    "id": "example", "split": "dev", "category": "factual", "question": "What are the west and east limits?",
    "behavior": "answer", "facts": ["west limit is 10 knots", "east limit is 20 knots"],
    "citations": ["west", "east"], "relevance": {"west": 3, "east": 3},
}


def output(claims):
    return json.dumps({"state": "answer", "claims": [{"text": text, "evidence": refs} for text, refs in claims]})


@pytest.mark.parametrize(("claims", "support", "relevance"), [
    ([(WEST, ["C1"]), (EAST, ["C2"])], ["supported", "supported"], [3, 3]),
    ([(WEST, ["C2"]), (EAST, ["C1"])], ["unsupported", "unsupported"], [3, 3]),
    ([(f"{WEST} {EAST}", ["C1"])], ["partial"], [3]),
    ([(f"{WEST} {EAST}", ["C1", "C2"])], ["supported"], [3, 3]),
    ([(UNSUPPORTED, ["C1"])], ["unsupported"], [3]),
    ([(WEATHER, ["C3"])], ["supported"], [0]),
])
def test_attribution_is_independent_of_reference_validity_and_legacy_scores(claims, support, relevance):
    rows = [{**row, "chunk_id": eid} for eid, row in PAGES.items()]
    evidence = {f"C{index}": Evidence.from_row(f"C{index}", row, {}) for index, row in enumerate(rows, 1)}
    result = validate_completion(completion(output(claims)), evidence)
    assert result.state == "answer"
    assert [(claim.text, claim.evidence_ids) for claim in result.claims] == [(text, tuple(refs)) for text, refs in claims]
    trace = SimpleNamespace(rows=rows, prompt_evidence=[entry.prompt_data() for entry in evidence.values()])
    violations = []
    reports, inputs = claim_references(result, trace, CASE["relevance"], PAGES, violations)
    assert violations == []
    refs = [ref for report in reports for ref in report["references"]]
    assert all(ref["valid"] for ref in refs)
    assert [ref["relevance_grade"] for ref in refs] == relevance
    assert [fixture_claim_support(**claim) for claim in inputs] == support
    if len(claims) == 2:
        answer = " ".join(claim.text for claim in result.claims)
        ranked = list(PAGES)
        assessment = fixture_rubric(CASE, answer, [row["text"] for row in rows])
        scores = score_case(CASE, ranked, answer, [ref.chunk_id for ref in result.citations], assessment, PAGES)
        metrics = summarize([{"ranked": ranked, "relevance": CASE["relevance"], "scores": scores}])["metrics"]
        assert all(metrics[key] == 1.0 for key in ("answer_correctness", "grounding", "citation_precision", "citation_recall"))


@pytest.mark.parametrize(("variant", "reason"), [
    ("swap", None),
    ("partial", None),
    ("forged", "protocol_rejection"),
    ("invalid-json", "protocol_rejection"),
    ("missing-content", "protocol_rejection"),
    ("missing-choices", "protocol_rejection"),
    ("truncated", "protocol_rejection"),
    ("nonfinal", "protocol_rejection"),
    ("refusal", "provider_refusal"),
    ("filtered", "provider_refusal"),
    ("abstain", "model_abstention"),
])
def test_local_adapter_evaluation_uses_production_validation(variant, reason):
    # Use mock HTTP and the offline store. This exercises the atlas-model
    # evaluator's adapter, production retrieval/validation, and judge inputs.
    common = {"port": 7900, "artifact_sha256": "a" * 64, "runtime": "mock transport"}
    config = {
        "generation": {**common, "model": "synthetic-chat"},
        "embedding": {**common, "model": "synthetic-embedding", "dimensions": 3},
        "judge": {**common, "model": "synthetic-judge", "seed": 42},
    }
    judge_claims = []

    def handler(request):
        request_data = json.loads(request.content)
        model = request_data["model"]
        assert request.url.host == "127.0.0.1"
        assert "authorization" not in request.headers
        if model == "synthetic-embedding":
            return httpx.Response(200, json={"model": model, "data": [{"embedding": [1, 0, 0]}]})
        messages = request_data["messages"]
        assert [msg["role"] for msg in messages] == ["system", "user"]
        data = json.loads(messages[1]["content"])
        payload = {"model": model}
        choice = {"finish_reason": "stop", "message": {}}
        if model == "synthetic-judge":
            if "passages" in data:
                judge_claims.append(data)
                verdict = {"assertions": [
                    {"text": text, "entailed": fixture_claim_support(text, data["passages"]) == "supported"}
                    for text in sentences(data["text"])
                ]}
            else:
                answered = data["answer"] != ABSTENTION
                verdict = {"facts": [answered, answered], "abstain": not answered, "clarifies": False}
            choice["message"]["content"] = json.dumps(verdict)
        elif messages[0]["content"] == ANSWER_INSTRUCTIONS_V2:
            if data["question"] != CASE["question"]:
                choice["message"]["content"] = '{"state":"abstain"}'
            else:
                refs = {item["text"]: item["id"] for item in data["evidence"]}
                choice["message"]["content"] = output([(WEST, [refs[EAST]]), (EAST, [refs[WEST]])])
                if variant == "partial":
                    choice["message"]["content"] = output([(f"{WEST} {EAST}", [refs[WEST]])])
                if variant == "forged":
                    choice["message"]["content"] = output([(WEST, ["C999"])])
                if variant == "invalid-json":
                    choice["message"]["content"] = "{"
                if variant in ("missing-content", "refusal"):
                    del choice["message"]["content"]
                if variant == "truncated":
                    choice["finish_reason"] = "length"
                if variant == "nonfinal":
                    choice["finish_reason"] = "tool_calls"
                if variant == "refusal":
                    choice["message"]["refusal"] = "Provider policy refusal"
                if variant == "filtered":
                    choice["finish_reason"] = "content_filter"
                if variant == "abstain":
                    choice["message"]["content"] = '{"state":"abstain"}'
                if variant == "missing-choices":
                    return httpx.Response(200, json=payload)
        else:
            pytest.fail("Unexpected generation request")
        return httpx.Response(200, json={**payload, "choices": [choice]})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await evaluate(
                "atlas-model", {"evidence": PAGES, "cases": [CASE]}, config, http,
                store_factory=lambda _, *args: corpus_store("offline", *args),
            )

    report = asyncio.run(scenario())
    assert not isolation_failures(report)
    row, = report["cases"]
    assert row["abstention_reason"] == reason
    diagnostics = report["diagnostics"]["all"]
    if reason:
        assert row["response"] == ABSTENTION and row["citations"] == [] and row["claim_attribution"] == []
        assert diagnostics["abstention"]["reason_counts"] == {reason: 1}
        assert row["scores"]["clean_abstention"] is (reason == "model_abstention")
        assert judge_claims == []
    elif variant == "swap":
        assert judge_claims == [{"text": WEST, "passages": [EAST]}, {"text": EAST, "passages": [WEST]}]
        assert row["scores"]["correct"]
        assert report["summary"]["all"]["metrics"]["grounding"] == 0
        assert diagnostics["attribution"]["reference_validity"] == 1
        assert diagnostics["attribution"]["question_relevance_among_valid_references"] == 1
        assert diagnostics["attribution"]["claim_support_rate"] == 0
    else:
        assert judge_claims == [{"text": f"{WEST} {EAST}", "passages": [WEST]}]
        assert row["scores"]["correct"]
        assert report["summary"]["all"]["metrics"]["grounding"] == 0.5
        assert diagnostics["attribution"]["support_counts"] == {"supported": 0, "partial": 1, "unsupported": 0}


@pytest.mark.parametrize(("choice", "error"), [
    ({"message": {"content": '{"assertions":[]}'}, "finish_reason": "stop"}, "Invalid attribution rubric"),
    ({"message": {"refusal": "Unable to judge"}, "finish_reason": "stop"}, "Invalid judge completion"),
    ({"message": {"content": '{"assertions":[]}'}, "finish_reason": "length"}, "Invalid judge completion"),
])
def test_judge_cannot_silently_drop_a_claim(choice, error):
    def handler(request):
        data = json.loads(json.loads(request.content)["messages"][1]["content"])
        result = choice if "passages" in data else {
            "message": {"content": '{"facts":[true,true],"abstain":false,"clarifies":false}'},
            "finish_reason": "stop",
        }
        return httpx.Response(200, json={"model": "synthetic-judge", "choices": [result]})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            judge = LocalModel(http, {"port": 7900, "model": "synthetic-judge", "seed": 42})
            await local_rubric(judge, CASE, WEST, [{"text": WEST, "passages": [WEST]}])

    with pytest.raises(ValueError, match=error):
        asyncio.run(scenario())

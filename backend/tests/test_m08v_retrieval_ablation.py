"""M-08V fixture probes and mock-only Jina contract checks."""

import asyncio
import json

import httpx
import pytest

from tests.evals.adapters import local_http
from tests.evals.m08v import JINA_DIMENSIONS, JINA_MODEL, LocalJina, evaluate_case
from tests.evals.m08v_fixtures import CASES, OrderedVectors


@pytest.fixture(scope="module")
def study():
    async def run():
        return {case.name: await evaluate_case("offline", OrderedVectors(), case) for case in CASES}

    return asyncio.run(run())


@pytest.mark.parametrize(("name", "unexpected_context", "candidate_recall"), [
    ("paraphrase", "filler-5", 1.0),
    ("lexical-distractor", "index", 1.0),
    ("short-comparison", "filler-5", 0.5),
])
def test_crowded_comparison_reproduces_lexical_and_short_query_limits(study, name, unexpected_context, candidate_recall):
    arms = study[name]["arms"]
    current = arms["current"]
    assert current["candidates"]["recall"] == candidate_recall
    assert current["context"]["recall"] == 0.5
    assert unexpected_context in current["context"]["ids"]
    assert "vendor" not in current["context"]["ids"]
    assert arms["dense_score"]["context"]["recall"] == 0.5
    assert arms["score_diversity"]["context"]["recall"] == 1.0
    assert arms["score_diversity"]["context"]["source_coverage"] == 1.0
    assert arms["dense_score"]["candidates"] == arms["score_diversity"]["candidates"]


def test_diversity_can_remove_a_legitimate_same_document_conflict(study):
    arms = study["same-document"]["arms"]
    assert arms["current"]["context"]["recall"] == arms["dense_score"]["context"]["recall"] == 1.0
    assert arms["score_diversity"]["context"]["recall"] == 0.5
    assert arms["score_diversity"]["context"]["source_coverage"] == 1.0
    assert "inspection" in arms["score_diversity"]["context"]["ids"]


def test_exact_id_missing_id_named_scope_and_lookup_remain_intact(study):
    for name in ("current", "dense_score", "score_diversity"):
        exact = study["exact-id"]["arms"][name]
        assert exact["exact_ids_requested"] == exact["exact_ids_in_context"] == ["gh-281"]
        assert "exact" in exact["context"]["ids"]
        missing = study["missing-id"]["arms"][name]
        assert missing["exact_ids_requested"] == ["nm-919"] and missing["context"]["ids"] == []
        assert study["named-sources"]["arms"][name]["context"]["ids"] == ["river", "hill"]
        assert study["lookup-control"]["arms"][name]["context"]["recall"] == 1.0


def test_scored_arms_share_bounds_and_exclude_indexed_isolation_twins(study):
    for row in study.values():
        assert all(row["positive_owner_controls"].values())
        assert 1 <= row["common_searches"] <= 2
        for arm in row["arms"].values():
            assert not arm["isolation_violations"]
            assert len(arm["context"]["ids"]) <= row["context_limit"]
            assert arm["context_bytes"] <= row["context_budget_bytes"]


def local_spec(**overrides):
    return {"port": 8123, "model": JINA_MODEL, "dimensions": JINA_DIMENSIONS, "normalization": "unit", **overrides}


def vector(first=1):
    return [first] + [0] * (JINA_DIMENSIONS - 1)


def test_local_jina_uses_pinned_loopback_tasks_with_no_ambient_client_settings():
    async def run():
        messages = []

        def respond(request):
            assert request.method == "POST" and str(request.url) == "http://127.0.0.1:8123/v1/embeddings"
            assert "authorization" not in request.headers
            messages.append(json.loads(request.content))
            return httpx.Response(200, json={"model": JINA_MODEL, "data": [{"index": 0, "embedding": vector()}]})

        async with local_http() as client:
            assert not client.trust_env and not client.follow_redirects
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            model = LocalJina(client, local_spec())
            assert await model.embed_query("A synthetic question") == vector()
            assert await model.embed_page("A synthetic passage", 0) == vector()
        assert messages == [
            {"model": JINA_MODEL, "dimensions": JINA_DIMENSIONS, "task": "retrieval.query", "input": "A synthetic question"},
            {"model": JINA_MODEL, "dimensions": JINA_DIMENSIONS, "task": "retrieval.passage", "input": ["A synthetic passage"]},
        ]

    asyncio.run(run())


@pytest.mark.parametrize(("response_model", "emb", "index", "error"), [
    ("different-model", vector(), 0, "different model"),
    (JINA_MODEL, [1, 0], 0, "embedding vector"),
    (JINA_MODEL, vector(True), 0, "embedding vector"),
    (JINA_MODEL, vector(0), 0, "embedding norm"),
    (JINA_MODEL, vector(2), 0, "unit-length"),
    (JINA_MODEL, vector(), True, "embedding response"),
])
def test_local_jina_rejects_mismatched_model_vector_or_index(response_model, emb, index, error):
    async def run():
        def respond(request):
            return httpx.Response(200, json={"model": response_model, "data": [{"index": index, "embedding": emb}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            with pytest.raises(ValueError, match=error):
                await LocalJina(client, local_spec()).embed_query("Synthetic")

    asyncio.run(run())


def test_local_jina_rejects_redirects_without_a_retry():
    async def run():
        calls = []

        def respond(request):
            calls.append(request)
            return httpx.Response(307, headers={"location": "https://example.invalid/v1/embeddings"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False, follow_redirects=False) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await LocalJina(client, local_spec()).embed_query("Synthetic")
        assert len(calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("port", ["8123", "8123@example.invalid", 80])
def test_local_jina_rejects_nonapproved_port_shapes(port):
    with pytest.raises(ValueError, match="local Jina contract"):
        LocalJina(None, local_spec(port=port))

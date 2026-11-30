import asyncio
import json
import math

import httpx
import pytest

from tests.evals import m08v_execution as execution, m08v_jina as jina
from tests.evals.scoring import canonical, digest


VECTOR = [3, 4] + [0] * 766
SYNTHETIC = [(jina.QUERY, "Synthetic test question"), (jina.PASSAGE, "Synthetic passage")]


def plan(inputs=SYNTHETIC):
    return {jina.request_sha(*row): row for row in inputs}


def response(*, vector=VECTOR, model=jina.JINA_MODEL, index=0, usage=None):
    return httpx.Response(200, json={
        "model": model, "data": [{"index": index, "embedding": vector}],
        "usage": {"total_tokens": 5} if usage is None else usage,
    })


def run_transport(tmp_path, handler, *, limit=100_000, inputs=SYNTHETIC):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            collector = jina.HostedJina(client, "test-only", plan(inputs), limit, tmp_path)
            for task, content in inputs:
                await collector.embed(task, content)
            collector.snapshot("complete")
    asyncio.run(run())


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(jina, "INTERVAL", 0)


def manifest(path):
    return json.loads((path / "vector-manifest.json").read_bytes())


def test_only_pinned_post_preserves_vectors_and_manifest(tmp_path):
    calls = []

    def handle(request):
        expected_task, text = SYNTHETIC[len(calls)]
        assert str(request.url) == jina.ENDPOINT and request.method == "POST"
        assert request.headers["authorization"] == "Bearer test-only"
        data = json.loads(request.content)
        assert data == {"model": jina.JINA_MODEL, "dimensions": 768, "task": expected_task,
                        "input": text if expected_task == jina.QUERY else [text]}
        assert manifest(tmp_path)["attempts"][-1]["outcome"] == "in_flight"
        calls.append(request)
        return response()

    run_transport(tmp_path, handle)
    cache = jina.CachedJina(tmp_path, plan())
    assert asyncio.run(cache.embed_query(SYNTHETIC[0][1])) == VECTOR
    assert asyncio.run(cache.embed_page(SYNTHETIC[1][1], 1)) == VECTOR
    assert cache.used == set(plan()) and len(calls) == 2
    report = manifest(tmp_path)
    assert report["configuration"]["provider_revision"] == "unverified"
    for entry in report["entries"].values():
        assert entry["l2_norm"] == 5
        assert entry["configuration_sha256"] == jina.CONFIG_SHA
        assert entry["output_sha256"] == digest(canonical(VECTOR))
    assert "test-only" not in json.dumps(report)


@pytest.mark.parametrize("status", [301, 307, 401, 402, 429])
def test_redirects_and_terminal_statuses_never_retry(tmp_path, status):
    attempted = []

    def handle(request):
        attempted.append(str(request.url))
        return httpx.Response(status, headers={"location": "https://example.invalid/sink"})

    with pytest.raises(ValueError, match="collection stopped"):
        run_transport(tmp_path, handle)
    assert attempted == [jina.ENDPOINT]
    assert manifest(tmp_path)["attempts"][0]["outcome"] == ("rate_limited" if status == 429 else "http_failure")


@pytest.mark.parametrize("result", [
    {"model": "another-model"}, {"index": 1}, {"index": False}, {"vector": [1]}, {"vector": [0] * 768},
    {"vector": [True] + VECTOR[1:]}, {"vector": ["1"] + VECTOR[1:]}, {"usage": {}}, {"usage": {"total_tokens": True}},
])
def test_invalid_response_stops_after_two_failures(tmp_path, result):
    with pytest.raises(ValueError, match="invalid_response"):
        run_transport(tmp_path, lambda request: response(**result))
    records = manifest(tmp_path)["attempts"]
    assert [row["outcome"] for row in records] == ["invalid_response", "invalid_response"]
    assert len({row["request_sha256"] for row in records}) == 1


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, 10 ** 500])
def test_nonfinite_and_unrepresentable_values_are_rejected(value):
    with pytest.raises(ValueError):
        jina.validated_vector([value] + VECTOR[1:])


def test_transport_failure_is_sanitized_and_success_resets_counter(tmp_path):
    outcomes = iter([False, True, False, True])

    def handler(request):
        if not next(outcomes):
            raise httpx.ReadTimeout("request included fake-private-data", request=request)
        return response()

    run_transport(tmp_path, handler)
    result = manifest(tmp_path)
    assert [row["outcome"] for row in result["attempts"]] == ["read_timeout", "embedded"] * 2
    assert "fake-private-data" not in json.dumps(result)
    jina.CachedJina(tmp_path, plan())


def test_over_reservation_stops_and_counts_actual_usage(tmp_path):
    with pytest.raises(ValueError, match="usage_exceeded_reservation"):
        run_transport(tmp_path, lambda request: response(usage={"total_tokens": 5000}))
    result = manifest(tmp_path)
    assert result["charged_input_tokens"] == 5000
    assert len(result["attempts"]) == 1 and not result["entries"]


def test_budget_refuses_next_attempt_and_request_cap(tmp_path, monkeypatch):
    tokens = jina.reservation(jina.payload(*SYNTHETIC[0]))
    with pytest.raises(ValueError, match="ceiling"):
        run_transport(tmp_path, lambda request: httpx.Response(503), limit=tokens)
    assert len(manifest(tmp_path)["attempts"]) == 1
    monkeypatch.setattr(jina, "MAX_ATTEMPTS", 1)
    with pytest.raises(ValueError, match="ceiling"):
        run_transport(tmp_path, lambda request: httpx.Response(503))
    assert len(manifest(tmp_path)["attempts"]) == 1


def test_private_input_rejected_before_contact(tmp_path):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("network request"))) as client:
            adapter = jina.HostedJina(client, "test-only", plan(), 100_000, tmp_path)
            with pytest.raises(ValueError, match="outside"):
                await adapter.embed(jina.QUERY, "An unapproved document")
    asyncio.run(run())
    assert not list(tmp_path.iterdir())


def test_dedicated_key_and_allowance_required(monkeypatch):
    monkeypatch.delenv("JINA_EVAL_API_KEY", raising=False)
    monkeypatch.setenv("JINA_API_KEY", "production-is-not-an-evaluation-key")
    with pytest.raises(ValueError, match="JINA_EVAL_API_KEY"):
        jina.dedicated_key(100_000, 1)
    monkeypatch.setenv("JINA_EVAL_API_KEY", "test-only")
    with pytest.raises(ValueError, match="free-only"):
        jina.dedicated_key(499, 500)
    assert jina.dedicated_key(500, 500) == "test-only"


def test_transport_has_fixed_trust_settings(monkeypatch):
    real_client = httpx.AsyncClient
    configured = {}

    def inspect(**kwargs):
        configured.update(kwargs)
        return real_client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", inspect)

    async def run():
        async with jina.jina_http():
            pass

    asyncio.run(run())
    assert configured["trust_env"] is configured["follow_redirects"] is False
    assert configured["timeout"].connect == 10 and configured["timeout"].read == 60


@pytest.mark.parametrize("part", ["vector", "input", "configuration", "accounting"])
def test_tampering_rejects_cache(tmp_path, part):
    run_transport(tmp_path, lambda request: response())
    saved = manifest(tmp_path)
    key = next(iter(plan()))
    if part == "vector":
        (tmp_path / f"{key}.json").write_bytes(canonical([5] + VECTOR[1:]))
    else:
        if part == "input":
            saved["entries"][key]["input_sha256"] = "0" * 64
        elif part == "configuration":
            saved["configuration"]["dimensions"] += 1
        else:
            saved["charged_input_tokens"] -= 1
        (tmp_path / "vector-manifest.json").write_bytes(canonical(saved))
    with pytest.raises(ValueError):
        jina.CachedJina(tmp_path, plan())


def test_full_pinned_plan_and_offline_retrieval_diagnostics():
    inputs = asyncio.run(execution.build_plan())
    assert len(inputs) == 146
    assert sum(jina.reservation(jina.payload(*row)) for row in inputs.values()) == 54_422
    embedding = execution.PlanEmbedding()
    report = asyncio.run(execution.evaluate("offline", embedding))
    assert set(inputs) == set(embedding.inputs)
    assert len(report["development"]["cases"]) == 8 and len(report["frozen"]["cases"]) == 54
    for suite in report.values():
        assert all(all(p["positive_owner_controls"].values()) for p in suite["indexes"])
        for row in suite["cases"]:
            dense, diversity = (row["arms"][arm] for arm in ("dense_score", "score_diversity"))
            assert dense["candidate_ranks"] == diversity["candidate_ranks"]
            for arm in row["arms"].values():
                assert not arm["isolation_violations"]
                assert set(arm["relevant_passage_outcomes"]) == set(row["relevant_ids"])
    exact_checks = [row["exact_id_controls"] for row in report["development"]["cases"]
                    if row["exact_id_controls"] is not None]
    assert len(exact_checks) == 2 and all(all(arms.values()) for arms in exact_checks)
    special = next(row for row in report["development"]["cases"] if row["id"] == "same-document")
    assert all(arm["context_coverage"]["cross_document_source_coverage"] is None for arm in special["arms"].values())
    assert all(arm["context_coverage"]["same_document_passage_coverage"] is not None for arm in special["arms"].values())


def test_attempt_pacing_and_total_timeout(tmp_path, monkeypatch):
    clock = [0.]
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(jina, "INTERVAL", 3)
    monkeypatch.setattr(jina, "monotonic", lambda: clock[0])
    monkeypatch.setattr(jina.asyncio, "sleep", sleep)

    def handler(request):
        clock[0] += 1
        return response()

    run_transport(tmp_path, handler)
    assert pauses == [0, 2]

    async def hang(request):
        await asyncio.Event().wait()

    monkeypatch.setattr(jina, "DEADLINE", .01)
    with pytest.raises(ValueError, match="attempt_timeout"):
        run_transport(tmp_path, hang)
    assert [attempt["outcome"] for attempt in manifest(tmp_path)["attempts"]] == ["attempt_timeout"] * 2

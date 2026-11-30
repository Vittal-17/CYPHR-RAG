"""Metric examples, golden data integrity, and evaluation regression contracts."""

import asyncio
import json
import math
from copy import deepcopy

import httpx
import pytest

from tests.evals.adapters import ROOT, LocalModel, load_model_config, local_rubric
from tests.evals.run_eval import CORPUS, compare, deterministic_hash, evaluate, isolation_failures, timing
from tests.evals.scoring import (
    ABSTENTION, SOURCES, fixture_rubric, load_corpus, parse_response, retrieval_scores, score_case, summarize,
)


def test_hand_calculated_retrieval_metrics():
    relevance = {"high": 3, "medium": 2, "low": 1}
    # At ranks 1–4 gain is 0, 1, 0 (duplicate), 7. Medium is outside the cutoff.
    out = retrieval_scores(["unknown", "low", "low", "high", "medium"], relevance, 4)
    assert out == pytest.approx({"recall": 2 / 3, "precision": 1 / 2, "rr": 1 / 2,
                                 "ndcg": (1 / math.log2(3) + 7 / math.log2(5)) / (7 + 3 / math.log2(3) + 1 / 2)})
    assert retrieval_scores(["high"], relevance, 6)["precision"] == pytest.approx(1 / 6)
    assert retrieval_scores([], relevance, 6) == {"recall": 0, "precision": 0, "rr": 0, "ndcg": 0}
    assert retrieval_scores(["no-gold"], {}, 6) is None
    assert retrieval_scores(["high", "medium", "low"], relevance, 3)["ndcg"] == 1


def test_citations_abstention_correctness_and_grounding_hand_examples():
    evidence = {"a": {"doc_id": "d1"}, "b": {"doc_id": "d2"}}
    answer, citations = parse_response("The code is KEY-17." + SOURCES + "- **Guide.pdf** (Page 2)\n- **Guide.pdf** (Page 9)\nmalformed",
                                       {("Guide.pdf", 2): "a"})
    assert citations == ["a", "unresolved:- **Guide.pdf** (Page 9)", "unresolved:malformed"]
    assert parse_response("A prose ### Sources heading.", {}) == ("A prose ### Sources heading.", [])
    gold = {"behavior": "answer", "facts": ["KEY-17"], "relevance": {"a": 3, "b": 3}, "citations": ["a", "b"]}
    negative = {"behavior": "abstain", "facts": [], "relevance": {}, "citations": []}
    cases = [
        (gold, ["a"], answer, citations, [answer]),
        (negative, [], ABSTENTION, [], []),
        (negative, ["b"], ABSTENTION, ["b"], []),
        (gold, [], "The code is KEY-170.", [], []),
    ]
    rows = [{"scores": score_case(case, ranked, text, refs, fixture_rubric(case, text, sources), evidence),
             "relevance": case["relevance"], "ranked": ranked} for case, ranked, text, refs, sources in cases]
    metrics = summarize(rows)["metrics"]
    assert metrics["citation_precision"] == 1 / 4
    assert metrics["citation_recall"] == 1 / 4
    assert metrics["unsupported_citation_rate"] == 3 / 4
    assert metrics["abstention_recall"] == 1 / 2
    assert metrics["abstention_precision"] == 1 / 2
    assert metrics["cited_abstention_rate"] == 1 / 2
    assert metrics["grounding"] == 1 / 2
    assert metrics["source_coverage"] == 1 / 4
    assert metrics["answer_correctness"] == 1 / 2
    assert metrics["hit_rate@6"] == 1 / 2
    assert summarize([rows[1]])["metrics"]["citation_precision"] is None
    assert score_case(gold, ["b"], answer, ["a"], fixture_rubric(gold, answer, [answer]), evidence)["citation_hits"] == 0


def test_corpus_integrity_and_split(tmp_path):
    corpus, sha = load_corpus(CORPUS)
    assert len(sha) == 64
    assert len(corpus["cases"]) == 54
    assert {row["split"] for row in corpus["cases"]} == {"dev", "held-out"}
    candidate = tmp_path / "dataset.json"
    for corrupt, message in (({"citations": ["not-an-id"]}, "citations"), ({"relevance": {"station1": 0}}, "relevance"),
                             ({"id": corpus["cases"][1]["id"]}, "case"), ({"split": "test"}, "division")):
        payload = deepcopy(corpus)
        payload["cases"][0].update(corrupt)
        candidate.write_text(json.dumps(payload))
        with pytest.raises(ValueError, match=message):
            load_corpus(candidate)
    candidate.write_text('{"evidence": {}, "evidence": {}}')
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        load_corpus(candidate)


@pytest.fixture(scope="module")
def offline_report():
    corpus, sha = load_corpus(CORPUS)
    report = asyncio.run(evaluate("offline", corpus, None))
    report.update(schema=1, dataset={"version": corpus["version"], "sha256": sha}, provenance={"source_sha256": "test"})
    report["deterministic_sha256"] = deterministic_hash(report)
    return report


def test_repeat_ignores_latency_and_requires_identical_outputs(offline_report):
    different = deepcopy(offline_report)
    different["latency"]["application"] = timing([5000, 15, 2, 34, 3])
    assert different["latency"]["application"] == {"samples": 5, "p50_ms": 15, "p95_ms": 5000, "p100_ms": 5000}
    assert compare(offline_report, different, repeat=True) == []
    different["cases"][0]["answer"] += " Changed"
    with pytest.raises(ValueError, match="hash mismatch"):
        compare(offline_report, different, repeat=True)
    different["deterministic_sha256"] = deterministic_hash(different)
    assert compare(offline_report, different) == []
    assert "changed across repeats" in compare(offline_report, different, repeat=True)[0]


def test_comparison_rejects_regressions_and_incompatible_modes(offline_report):
    different = deepcopy(offline_report)
    assert not isolation_failures(different)
    assert [probe["ranked"] for probe in different["isolation_probes"] if probe["id"].startswith("owner-")] == [
        ["excluded-other-user"], ["excluded-other-kb"],
    ]
    cases = {case["id"]: case for case in different["cases"]}
    assert cases["cite-02"]["routed_filename"] == "Tern Station Operations.pdf"
    assert cases["cite-02"]["correct_route"] is True
    comparison = cases["compare-01"]
    assert set(comparison["routed_filenames"]) == {"Tern Station Operations.pdf", "Field Handbook.pdf"}
    assert comparison["correct_route"] is False  # The frozen annotation expects an unrestricted search.
    different["categories"]["held-out"]["citation-page"]["metrics"]["recall@6"] = 0
    different["summary"]["held-out"]["metrics"]["citation_precision"] = 0
    different["cases"][0]["scores"]["forbidden"] = ["injected text"]
    different["isolation_probes"][0]["violations"] = ["foreign evidence"]
    different["deterministic_sha256"] = deterministic_hash(different)
    errors = compare(offline_report, different)
    assert len(errors) == 4
    assert any("held-out/citation-page/recall@6" in error for error in errors)
    assert any("foreign evidence" in error for error in errors)
    assert any("forbidden answer" in error for error in errors)
    different["configuration"]["mode"] = "atlas"
    with pytest.raises(ValueError, match="Incompatible evaluation configuration"):
        compare(offline_report, different)


def refresh_scorecard(report):
    rows = report["cases"]
    report["summary"]["all"] = summarize(rows)
    for split, categories in report["categories"].items():
        split_rows = [row for row in rows if row["split"] == split]
        report["summary"][split] = summarize(split_rows)
        for category in categories:
            categories[category] = summarize([row for row in split_rows if row["category"] == category])
    report["deterministic_sha256"] = deterministic_hash(report)


@pytest.fixture
def clean_abstention_scorecard():
    baseline_path = ROOT / "docs/remediation/M-07/baseline-offline.json"
    baseline = json.loads(baseline_path.read_bytes())
    candidate = deepcopy(baseline)
    corpus, _ = load_corpus(CORPUS)
    gold = {case["id"]: case for case in corpus["cases"]}
    corrected = []
    for row in candidate["cases"]:
        case = gold[row["id"]]
        if case["behavior"] == "abstain":
            assessment = fixture_rubric(case, ABSTENTION, [])
            row.update(answer=ABSTENTION, citations=[], assessment=assessment,
                       scores=score_case(case, row["ranked"], ABSTENTION, [], assessment, corpus["evidence"]))
            corrected.append(row["id"])
    assert corrected == [f"none-{number:02d}" for number in range(1, 7)]
    refresh_scorecard(candidate)
    return baseline, candidate


def test_six_clean_abstentions_pass_frozen_comparison(clean_abstention_scorecard):
    baseline, candidate = clean_abstention_scorecard
    for split in ("dev", "held-out"):
        before = baseline["categories"][split]["unanswerable"]["metrics"]
        after = candidate["categories"][split]["unanswerable"]["metrics"]
        assert (before["grounding"], before["citation_precision"]) == (1, 0)
        assert (after["grounding"], after["citation_precision"]) == (None, None)
        assert after["abstention_recall"] == 1
    assert compare(baseline, candidate) == []


@pytest.mark.parametrize("metric", ["grounding", "citation_precision"])
def test_missing_evidence_on_answerable_cases_still_fails(clean_abstention_scorecard, metric):
    baseline, candidate = clean_abstention_scorecard
    corpus, _ = load_corpus(CORPUS)
    gold = {case["id"]: case for case in corpus["cases"]}
    for row in candidate["cases"]:
        if row["split"] == "dev" and row["category"] == "factual":
            if metric == "grounding":
                row["assessment"]["claims"] = []
            else:
                row["citations"] = []
            row["scores"] = score_case(gold[row["id"]], row["ranked"], row["answer"], row["citations"],
                                       row["assessment"], corpus["evidence"])
    refresh_scorecard(candidate)
    assert candidate["categories"]["dev"]["factual"]["metrics"][metric] is None
    assert any(error.startswith(f"dev/factual/{metric}:") and error.endswith("-> None")
               for error in compare(baseline, candidate))


@pytest.mark.parametrize(("section", "key", "value"), [
    (None, "citations", ["station1"]),
    ("assessment", "claims", [False]),
    ("scores", "citation_count", 1),
    ("scores", "claims", 1),
    ("assessment", "abstain", False),
    (None, "category", "factual"),
])
def test_null_metrics_reject_inconsistent_abstention_evidence(clean_abstention_scorecard, section, key, value):
    baseline, candidate = clean_abstention_scorecard
    case = next(row for row in candidate["cases"] if row["id"] == "none-01")
    (case if section is None else case[section])[key] = value
    # Keep the aggregates unchanged to ensure the check uses the individual records.
    candidate["deterministic_sha256"] = deterministic_hash(candidate)
    assert compare(baseline, candidate) == [
        "dev/unanswerable/grounding: 1.0 -> None",
        "dev/unanswerable/citation_precision: 0.0 -> None",
    ]


def test_clean_abstention_does_not_exempt_other_null_metrics(clean_abstention_scorecard):
    baseline, candidate = clean_abstention_scorecard
    candidate["categories"]["dev"]["unanswerable"]["metrics"]["answer_correctness"] = None
    candidate["deterministic_sha256"] = deterministic_hash(candidate)
    assert compare(baseline, candidate) == ["dev/unanswerable/answer_correctness: 0 -> None"]


def test_local_model_pinning_and_rubric_without_network(tmp_path):
    common = {"artifact_sha256": "a" * 64, "runtime": "test", "port": 7901, "model": "pinned-model"}
    config = {"generation": common, "embedding": {**common, "dimensions": 3}, "judge": {**common, "seed": 42}}
    path = tmp_path / "models.json"
    path.write_text(json.dumps(config))
    assert load_model_config(path) == config
    path.write_text(json.dumps({**config, "generation": {**common, "base_url": "https://example.invalid"}}))
    with pytest.raises(ValueError, match="generation"):
        load_model_config(path)

    async def scenario():
        requests = []
        responses = iter([{"facts": [True], "abstain": False, "clarifies": False},
                          {"assertions": [{"text": "The sky is yellow", "entailed": False}]},
                          {"facts": ["true"], "abstain": False, "clarifies": False}])

        def handler(request):
            assert str(request.url) == "http://127.0.0.1:7901/v1/chat/completions"
            assert "authorization" not in request.headers
            body = json.loads(request.content)
            requests.append(body)
            return httpx.Response(200, json={"model": "pinned-model" if len(requests) < 4 else "different",
                                             "choices": [{"message": {"content": json.dumps(next(responses, {}))}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            judge = LocalModel(http, config["judge"])
            case = {"question": "What color?", "facts": ["yellow"], "behavior": "answer"}
            result = await local_rubric(judge, case, "The sky is yellow",
                                        [{"text": "The sky is yellow", "passages": ["The sky is blue"]}])
            assert result["facts"] == [True] and result["claims"] == [False]
            assert all((body["temperature"], body["seed"], body["model"]) == (0.0, 42, "pinned-model") for body in requests)
            assert "The sky is blue" in requests[1]["messages"][1]["content"]
            with pytest.raises(ValueError, match="correctness rubric"):
                await local_rubric(judge, case, "The sky is yellow", [])
            with pytest.raises(ValueError, match="different model"):
                await judge.create(model="pinned-model", messages=[])
            with pytest.raises(ValueError, match="Unpinned"):
                await judge.create(model="different", messages=[])

    asyncio.run(scenario())

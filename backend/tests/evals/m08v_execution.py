"""Collect pinned synthetic Jina embeddings or replay a complete cache on both engines."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from time import perf_counter

from app.domains.chat_answers import CONDENSE_INSTRUCTIONS, Evidence
from app.domains.retrieval import (
    COMPARISON, COMPARISON_CANDIDATES, COMPARISON_SEARCH_CANDIDATES, NEUTRAL_COSINE_SCORE,
    SOURCE_COMPARISON, evidence_cost, normalized, scope_filter,
)
from tests.evals.adapters import EXCLUSIONS, ROOT, SCOPE, FixtureEmbedding, corpus_store, fixtures, service
from tests.evals.archived_routing import ArchivedRouting
from tests.evals.m08v import (
    CaptureRetrieval, RetrievalCapture, ordered_rows, pack_scores, probe_fixture, score_arm, summarize, wire_evidence,
)
from tests.evals.m08v_fixtures import CASES
from tests.evals.m08v_jina import (
    CONFIG, CONFIG_SHA, MAX_ATTEMPTS, PASSAGE, QUERY, CachedJina, HostedJina,
    dedicated_key, jina_http, payload, request_sha, reservation,
)
from tests.evals.protocol import ProtocolFixture
from tests.evals.run_eval import CORPUS, source_metadata
from tests.evals.scoring import canonical, digest, load_corpus, require


PREPARATION = ROOT / "docs/remediation/M-08V/scorecards.json"
PREPARATION_SHA = "94b501eb6be523e3362cfdb884f7307ae3df4af4ab2e3130333f8969514f4671"
# This hash covers only ordered task and input bytes, including the deterministic
# search queries. Relevance labels and expected answers are absent.
PLAN_SHA = "0fb1ae4808a8bc0f5db3707690906a471997c83140fbf00229bc97ce6b434066"


def protected_artifacts():
    raw = PREPARATION.read_bytes()
    require(digest(raw) == PREPARATION_SHA, "Preparation scorecards changed")
    expected = json.loads(raw)["protected_sha256"]
    require(len(expected) == 16, "Protected artifact set changed")
    for name, sha in expected.items():
        require(digest((ROOT / name).read_bytes()) == sha, f"Protected artifact hash mismatch: {name}")
    return expected


class PlanEmbedding(FixtureEmbedding):
    """Dry run of the production routing path to enumerate exact task inputs."""

    def __init__(self):
        self.inputs = {}

    async def embed_page(self, text, position):
        self.inputs[request_sha(PASSAGE, text)] = (PASSAGE, text)
        return await super().embed_page(text, position)

    async def embed_query(self, text):
        self.inputs[request_sha(QUERY, text)] = (QUERY, text)
        return await super().embed_query(text)


class IndexEmbedding:
    """Give indexed exclusion probes the same vector as an authorized passage."""

    def __init__(self, embedding, evidence):
        self.inner = embedding
        self.provider_id, self.model_id, self.dimensions = embedding.provider_id, embedding.model_id, embedding.dimensions
        self.size = len(evidence)
        self.twin = next(reversed(evidence.values()))["text"]

    async def embed_page(self, text, position):
        if position >= self.size:
            text, position = self.twin, self.size - 1
        return await self.inner.embed_page(text, position)


class QueryTrace:
    def __init__(self, embedding):
        self.inner = embedding
        self.provider_id, self.model_id, self.dimensions = embedding.provider_id, embedding.model_id, embedding.dimensions
        self.query = self.vector = None

    async def embed_query(self, text):
        require(self.query is None or self.query == text, "Search query changed within a paired case")
        if self.query is None:
            self.query = text
            self.vector = await self.inner.embed_query(text)
        return self.vector


class ExecutionTrace(RetrievalCapture):
    def __init__(self, collection):
        super().__init__(collection)
        self.fixture = ProtocolFixture()
        self.packing = []

    async def create(self, *, model, messages, **kwargs):
        if messages[0]["content"] == CONDENSE_INSTRUCTIONS:
            return await self.fixture.create(model=model, messages=messages, **kwargs)
        return await super().create(model=model, messages=messages, **kwargs)


class ExecutionRetrieval(ArchivedRouting, CaptureRetrieval):
    def select_evidence(self, candidates, *args, **kwargs):
        packed = super().select_evidence(candidates, *args, **kwargs)
        self.mongo.collection.packing.append((candidates, packed))
        return packed


def suites():
    frozen, _ = load_corpus(CORPUS)
    development = [
        (case.evidence, [{"id": case.name, "question": case.question, "relevance": dict.fromkeys(case.relevant, 1)}])
        for case in CASES
    ]
    return {"development": development, "frozen": [(frozen["evidence"], frozen["cases"])]}


def ranked_rows(rows):
    return [{"chunk_id": row["chunk_id"], "score": row["score"], "doc_id": row["doc_id"],
             "evidence_bytes": evidence_cost(row)} for row in rows]


def coverage(evidence, gold, ids):
    groups = {}
    for cid in sorted(gold):
        groups.setdefault(evidence[cid]["doc_id"], set()).add(cid)
    hits = set(ids)
    repeated = [passages for passages in groups.values() if len(passages) > 1]
    return {
        "same_document_passage_coverage": (sum(len(group & hits) for group in repeated)
                                          / sum(map(len, repeated))) if repeated else None,
        "cross_document_source_coverage": (sum(bool(group & hits) for group in groups.values())
                                           / len(groups)) if len(groups) > 1 else None,
    }


def diagnose(rag, evidence, gold, candidates, context, packing):
    retrieved = {row["chunk_id"]: row for row in candidates}
    selected = {row["chunk_id"] for row in context}
    admitted = {row["chunk_id"] for inputs, _ in packing for row in inputs}
    stages = {}
    for cid in sorted(gold):
        row = retrieved.get(cid)
        if cid in selected:
            stage = "selected"
        elif row is None:
            stage = "candidate_omission"
        elif not Evidence.from_row("C1", row, SCOPE):
            stage = "provenance"
        elif not rag.score_is_eligible(row):
            stage = "score_gate"
        elif cid not in admitted:
            stage = "selection_admission"
        else:
            stage = "context_selection"
        stages[cid] = stage
    return {
        "relevant_passage_outcomes": stages,
        "candidate_coverage": coverage(evidence, gold, retrieved),
        "context_coverage": coverage(evidence, gold, selected),
    }


def first_rank(rows):
    seen = set()
    unique = []
    for row in rows:
        key = row["chunk_id"]
        if key not in seen:
            seen.add(key)
            unique.append(row)
    return unique


async def evaluate_case(collection, registry, embedding, evidence, case):
    trace = ExecutionTrace(collection)
    query = QueryTrace(embedding)
    rag = service(trace, registry, query, trace, service_type=ExecutionRetrieval)
    start = perf_counter()
    answer = await rag.generate_chat_response(case["question"], **SCOPE, chat_history=case.get("history"), structured=True)
    current_ms = (perf_counter() - start) * 1000
    current_candidates, current_context = first_rank(trace.candidates), trace.rows
    current_packing, trace.packing = trace.packing, []
    selection, primary = trace.selection, trace.searches[0] if trace.searches else None
    production_searches = len(trace.searches)
    require(bool(primary) == bool(selection) == (query.vector is not None), "Retrieval trace is incomplete")
    require(wire_evidence(current_context) == trace.prompt_evidence,
            "Packed context differs from the production evidence payload")

    pool, pool_ms = [], 0
    if primary:
        start = perf_counter()
        filters = primary["filter"]
        candidates = await rag.retrieve_candidates(query, query.query, filters, SCOPE, primary["limit"],
                                                   primary["numCandidates"], query_embedding=query.vector)
        cues = normalized(case["question"])
        widen = bool(COMPARISON.search(cues) or SOURCE_COMPARISON.search(cues))
        if widen:
            candidates += await rag.retrieve_candidates(
                query, query.query, filters, SCOPE, COMPARISON_CANDIDATES, COMPARISON_SEARCH_CANDIDATES,
                query_embedding=query.vector, recover_named=False,
            )
        pool = ordered_rows(candidates)
        pool_ms = (perf_counter() - start) * 1000

    _, identifiers, limit, budget = selection or ([], set(), 0, 0)
    gold = set(case["relevance"])

    def arm(candidates, context, packing, elapsed):
        result = score_arm(evidence, gold, candidates, context, identifiers, limit, budget, elapsed)
        require(not context or result["context_bytes"] <= budget, "Serialized evidence exceeds the budget")
        provenance_failures = {
            row["chunk_id"] for row in candidates + context
            if row.get("registry_managed") is not True or row.get("ingestion_attempt") != "published"
            or row.get("page_start", row.get("page")) != row.get("page")
            or row.get("page_end", row.get("page")) != row.get("page")
        }
        result["isolation_violations"] = sorted(provenance_failures.union(result["isolation_violations"]))
        return {
            **result,
            **diagnose(rag, evidence, gold, candidates, context, packing),
            "candidate_ranks": ranked_rows(candidates), "context_ranks": ranked_rows(context),
        }

    arms = {"current": arm(current_candidates, current_context, current_packing, current_ms)}
    eligible = [row for row in pool if rag.score_is_eligible(row) and Evidence.from_row("C1", row, SCOPE)]
    for label in ("dense_score", "score_diversity"):
        trace.packing = []
        start = perf_counter()
        context = pack_scores(rag, eligible, selection, diversify=label == "score_diversity" and widen) if primary else []
        arms[label] = arm(pool, context, trace.packing, (perf_counter() - start) * 1000)

    # Assert exact-ID negative controls independently of ranking/relevance.
    if case["id"] in ("exact-id", "missing-id"):
        positive = case["id"] == "exact-id"
        expected = ["gh-281"] if positive else ["nm-919"]
        exact_id_controls = {
            label: result["exact_ids_requested"] == expected and (
                result["exact_ids_in_context"] == expected if positive else not result["context"]["ids"]
            ) for label, result in arms.items()
        }
    else:
        exact_id_controls = None

    return {
        "id": case["id"], "split": case.get("split", "development"), "category": case.get("category", case["id"]),
        "arms": arms, "relevant_ids": sorted(gold), "filenames": selection[0] if selection else [],
        "context_limit": limit, "context_budget_bytes": budget,
        "query_request_sha256": request_sha(QUERY, query.query) if primary else None,
        "query_vector_sha256": digest(canonical(query.vector)) if primary else None,
        "no_search_reason": (answer.abstention_reason or answer.state) if not primary else None,
        "current_searches": production_searches, "common_searches": len(trace.searches) - production_searches,
        "common_pool_build_ms": round(pool_ms, 3), "exact_id_controls": exact_id_controls,
    }


async def owner_probes(collection, registry, embedding, vector, chunks):
    trace = ExecutionTrace(collection)
    rag = service(trace, registry, embedding, trace, service_type=ExecutionRetrieval)
    owners = {}
    for probe in ("other-user", "other-kb"):
        scope = EXCLUSIONS[probe][0]
        rows = await rag.retrieve_candidates(embedding, "", scope_filter(embedding, scope), scope, 6, 50,
                                             query_embedding=vector)
        expected = next(row for row in chunks if row["chunk_id"] == f"excluded-{probe}")
        owners[probe] = len(rows) == 1 and all(
            rows[0].get(key) == expected[key] for key in (*scope, "chunk_id", "doc_id", "filename", "page", "text")
        ) and Evidence.from_row("C1", rows[0], scope) is not None
    return owners


def coverage_summary(rows):
    result = summarize(rows)
    for label, arm in result.items():
        for stage in ("candidate", "context"):
            for measure in ("same_document_passage_coverage", "cross_document_source_coverage"):
                values = [row["arms"][label][f"{stage}_coverage"][measure] for row in rows]
                measured = [value for value in values if value is not None]
                arm[f"{stage}_{measure}"] = {"cases": len(measured),
                                              "mean": sum(measured) / len(measured) if measured else None}
    return result


async def evaluate(mode, embedding, *, planning=False):
    all_reports = {}
    for split, stores in suites().items():
        rows, probes = [], []
        for evidence, cases in stores:
            if split == "development":
                chunks, records = await probe_fixture(evidence, IndexEmbedding(embedding, evidence))
            else:
                chunks, records = await fixtures(evidence, embedding)
            async with corpus_store(mode, chunks, records, embedding.dimensions) as (collection, registry, engine):
                if planning:
                    for case in cases:
                        trace = ExecutionTrace(collection)
                        rag = service(trace, registry, embedding, trace, service_type=ExecutionRetrieval)
                        await rag.generate_chat_response(case["question"], **SCOPE,
                                                         chat_history=case.get("history"), structured=True)
                    continue
                cases_report = [await evaluate_case(collection, registry, embedding, evidence, case) for case in cases]
                rows.extend(cases_report)
                probes.append({
                    "index": cases[0]["id"], "engine": engine,
                    "vector_sha256": digest(canonical([row["embedding"] for row in chunks])),
                    "positive_owner_controls": await owner_probes(
                        collection, registry, embedding, chunks[len(evidence) - 1]["embedding"], chunks,
                    ),
                })
        if not planning:
            all_reports[split] = {
                "cases": rows, "indexes": probes, "summary": coverage_summary(rows),
                "by_split": {name: coverage_summary([row for row in rows if row["split"] == name])
                             for name in sorted({row["split"] for row in rows})},
                "by_category": {name: coverage_summary([row for row in rows if row["category"] == name])
                                for name in sorted({row["category"] for row in rows})},
            }
    return all_reports


async def build_plan():
    protected_artifacts()
    collector = PlanEmbedding()
    await evaluate("offline", collector, planning=True)
    plan = collector.inputs
    require(digest(canonical(list(plan))) == PLAN_SHA and 0 < len(plan) <= MAX_ATTEMPTS,
            "Synthetic embedding plan changed")
    return plan


async def write_plan(path):
    plan = await build_plan()
    entries = [
        {"task": task, "request_sha256": key, "input_sha256": digest(text.encode()),
         "configuration_sha256": CONFIG_SHA, "reserved_input_tokens": reservation(payload(task, text)),
         "output_sha256": None, "l2_norm": None}
        for key, (task, text) in plan.items()
    ]
    report = {
        "state": "not_collected", "configuration": CONFIG, "configuration_sha256": CONFIG_SHA,
        "plan_sha256": PLAN_SHA, "planned_vectors": len(entries), "attempts": [],
        "minimum_free_input_tokens": sum(item["reserved_input_tokens"] for item in entries),
        "charged_input_tokens": 0, "entries": entries,
    }
    with path.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, ensure_ascii=False, allow_nan=False)
        out.write("\n")


async def collect(directory, allowance):
    plan = await build_plan()
    minimum = sum(reservation(payload(task, text)) for task, text in plan.values())
    key = dedicated_key(allowance, minimum)
    directory.mkdir(mode=0o700)  # Exclusive fresh collection. Existing journals cannot restart.
    async with jina_http() as http:
        collector = HostedJina(http, key, plan, allowance, directory)
        collector.snapshot("collecting")
        try:
            async with asyncio.timeout(1800):
                for task, content in plan.values():
                    await collector.embed(task, content)
        except BaseException:
            collector.snapshot("incomplete")
            raise
        collector.snapshot("complete")


def pair_signature(suites_report):
    return {
        name: {
            "queries": [(row["id"], row["query_request_sha256"], row["query_vector_sha256"]) for row in report["cases"]],
            "indexes": [(row["index"], row["vector_sha256"]) for row in report["indexes"]],
        } for name, report in suites_report.items()
    }


async def replay(directory, out):
    plan = await build_plan()
    reports = {}
    cache = CachedJina(directory, plan)
    async with asyncio.timeout(600):
        for mode in ("offline", "atlas"):
            cache.used.clear()
            reports[mode] = await evaluate(mode, cache)
            require(cache.used == set(plan), "Replay did not consume exactly the pinned inputs")
    require(pair_signature(reports["offline"]) == pair_signature(reports["atlas"]), "Paired embedding bytes changed")
    protected = protected_artifacts()
    manifest = json.loads((directory / "vector-manifest.json").read_bytes())
    require(digest((directory / "vector-manifest.json").read_bytes()) == cache.manifest_sha256,
            "Vector manifest changed during replay")
    normalization = {}
    for task in (QUERY, PASSAGE):
        norms = [entry["l2_norm"] for entry in manifest["entries"].values() if entry["task"] == task]
        normalization[task] = {
            "vectors": len(norms), "min_l2_norm": min(norms), "max_l2_norm": max(norms),
            "within_1e-4_of_unit": sum(abs(norm - 1) <= 1e-4 for norm in norms),
        }
    verification_passed = True
    exact_id_results = {}
    for mode, suites_report in reports.items():
        for suite in suites_report.values():
            for row in suite["cases"]:
                verification_passed &= not any(arm["isolation_violations"] for arm in row["arms"].values())
                if row["exact_id_controls"] is not None:
                    exact_id_results[f"{mode}:{row['id']}"] = row["exact_id_controls"]
            verification_passed &= all(all(row["positive_owner_controls"].values()) for row in suite["indexes"])
    report = {
        "configuration": {"embedding": CONFIG, "paired_input_bytes_verified": True, "normalization": normalization,
                          "score_floor": NEUTRAL_COSINE_SCORE, "supplement": [COMPARISON_CANDIDATES,
                          COMPARISON_SEARCH_CANDIDATES], "generation": "disabled; frozen fixture condensation only"},
        "vector_manifest_sha256": cache.manifest_sha256, "plan_sha256": PLAN_SHA, "protected_sha256": protected,
        "source": source_metadata(), "reports": reports, "scope_and_provenance_verified": verification_passed,
        "exact_id_control_results": exact_id_results,
    }
    with out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, ensure_ascii=False, allow_nan=False)
        output.write("\n")
    return int(not verification_passed or not all(all(arms.values()) for arms in exact_id_results.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--out", type=Path, required=True)
    capture = commands.add_parser("collect")
    capture.add_argument("--cache", type=Path, required=True)
    capture.add_argument("--confirmed-free-only-input-tokens", required=True, type=int,
                         help="Attest the dedicated key has this many remaining free tokens and paid usage is disabled")
    local = commands.add_parser("replay")
    local.add_argument("--cache", type=Path, required=True)
    local.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1", "Disable dotenv for evaluation")
    if args.command == "plan":
        asyncio.run(write_plan(args.out))
    elif args.command == "collect":
        asyncio.run(collect(args.cache, args.confirmed_free_only_input_tokens))
    else:
        require(not args.out.exists(), "Use a fresh scorecard output path")
        raise SystemExit(asyncio.run(replay(args.cache, args.out)))


if __name__ == "__main__":
    main()

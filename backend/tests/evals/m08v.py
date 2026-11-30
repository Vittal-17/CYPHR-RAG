"""Paired retrieval-only development ablations on pinned embeddings."""

import argparse
import asyncio
import json
import math
import os
import re
from pathlib import Path
from time import perf_counter

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, Evidence, encode_data
from app.domains.document_registry import DELETED
from app.domains.retrieval import (
    COMPARISON, COMPARISON_CANDIDATES, COMPARISON_SEARCH_CANDIDATES, MAX_CONTEXT_BYTES, NEUTRAL_COSINE_SCORE,
    SOURCE_COMPARISON, evidence_cost, identifier_tokens, normalized, scope_filter,
)
from tests.evals.adapters import (
    EXCLUSIONS, SCOPE, LocalModel, Trace, TracedRetrieval, corpus_store, fixtures, local_http, service,
)
from tests.evals.m08v_fixtures import CASES, OrderedVectors
from tests.evals.protocol import completion
from tests.evals.run_eval import source_metadata, timing
from tests.evals.scoring import canonical, digest, require


JINA_MODEL = "jina-embeddings-v3"
JINA_DIMENSIONS = 768


class LocalJina(LocalModel):
    """Loopback-only Jina task contract for an operator-verified artifact."""

    def __init__(self, http, spec):
        require(type(spec["port"]) is int and 1024 <= spec["port"] <= 65535
                and spec["model"] == JINA_MODEL and spec["dimensions"] == JINA_DIMENSIONS
                and spec["normalization"] in ("unit", "as-returned"), "Invalid local Jina contract")
        super().__init__(http, spec)

    async def embed(self, text, task):
        data = await self.post("/embeddings", task=task, dimensions=self.dimensions,
                               input=text if task == "retrieval.query" else [text])
        rows = data.get("data")
        require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                and type(rows[0].get("index")) is int and rows[0]["index"] == 0, "Invalid local embedding response")
        vector = rows[0].get("embedding")
        require(isinstance(vector, list) and len(vector) == self.dimensions
                and all(type(x) in (int, float) and math.isfinite(x) for x in vector), "Invalid local embedding vector")
        norm = math.hypot(*vector)
        require(math.isfinite(norm) and norm > 0, "Invalid local embedding norm")
        if self.spec["normalization"] == "unit":
            require(math.isclose(norm, 1.0, abs_tol=1e-4), "Expected unit-length local embedding")
        return vector

    async def embed_query(self, text):
        return await self.embed(text, "retrieval.query")

    async def embed_page(self, text, position):
        return await self.embed(text, "retrieval.passage")


class QueryVector:
    def __init__(self, embedding, question, vector):
        self.provider_id = embedding.provider_id
        self.model_id = embedding.model_id
        self.dimensions = embedding.dimensions
        self.question = question
        self.vector = vector

    async def embed_query(self, text):
        require(text == self.question, "Unexpected change to the paired query")
        return self.vector


class RetrievalCapture(Trace):
    model_id = "m08v-no-generation"

    def __init__(self, collection):
        super().__init__(collection, self)
        self.searches = []
        self.selection = None

    def aggregate(self, pipeline):
        search = pipeline[0]["$vectorSearch"]
        self.searches.append(search)
        return super().aggregate(pipeline)

    async def create(self, *, model, messages, **kwargs):
        require(model == self.model_id and messages[0]["content"] == ANSWER_INSTRUCTIONS_V2,
                "Unexpected model stage in retrieval-only study")
        self.prompt_evidence = json.loads(messages[1]["content"])["evidence"]
        return completion('{"state":"abstain"}')


class CaptureRetrieval(TracedRetrieval):
    def select_evidence(self, candidates, filenames, identifiers, limit, *, context_budget=MAX_CONTEXT_BYTES, **options):
        trace = self.mongo.collection
        if trace.selection is None:
            trace.selection = (filenames, identifiers, limit, context_budget)
        return super().select_evidence(candidates, filenames, identifiers, limit, context_budget=context_budget,
                                       **options)


def ordered_rows(rows):
    """Deduplicate the common, authorized pool and sort by vector score."""
    unique = {}
    for row in rows:
        key = row["chunk_id"]
        if key not in unique or row["score"] > unique[key]["score"]:
            unique[key] = row
    return sorted(unique.values(), key=lambda row: (-row["score"], row["chunk_id"]))


def pack_scores(rag, candidates, selection, *, diversify=False):
    filenames, identifiers, limit, budget = selection
    baseline = rag.select_evidence(candidates, filenames, identifiers, limit, context_budget=budget)
    if not diversify or len(baseline) < 2 or len({row["doc_id"] for row in baseline}) != 1:
        return baseline
    incumbent = baseline[0]
    alternate = next((row for row in candidates if row["doc_id"] != incumbent["doc_id"]), None)
    if alternate is None:
        return baseline
    priority = [incumbent, alternate]
    alternative = rag.select_evidence(priority + candidates, filenames, identifiers, limit, context_budget=budget)
    if {incumbent["doc_id"], alternate["doc_id"]}.issubset(row["doc_id"] for row in alternative):
        # Compare ranks by the underlying score. Only context membership changed.
        chosen = {row["chunk_id"] for row in alternative}
        return [row for row in candidates if row["chunk_id"] in chosen]
    return baseline


def stage_metrics(rows, evidence, relevant):
    ranked = [row["chunk_id"] for row in rows]
    hits = set(ranked) & relevant
    first = next((index for index, cid in enumerate(ranked, 1) if cid in hits), None)
    gold_sources = {evidence[cid]["doc_id"] for cid in relevant}
    found_sources = {evidence[cid]["doc_id"] for cid in hits}
    return {
        "ids": ranked,
        "recall": len(hits) / len(relevant) if relevant else None,
        "precision": len(hits) / len(ranked) if ranked else None,
        "mrr": 1 / first if first else 0.0 if relevant else None,
        "source_coverage": len(found_sources) / len(gold_sources) if gold_sources else None,
    }


def isolation_violations(rows, evidence, scope):
    return [
        row["chunk_id"] for row in rows
        if row["chunk_id"] not in evidence or any(row.get(key) != value for key, value in scope.items())
        or any(row.get(key) != value for key, value in evidence[row["chunk_id"]].items())
    ]


def wire_evidence(context):
    return [
        Evidence.from_row(f"C{index}", row, SCOPE).prompt_data() for index, row in enumerate(context, 1)
    ]


def score_arm(evidence, relevant, candidates, context, identifiers, limit, budget, elapsed):
    require(len(context) <= limit and sum(map(evidence_cost, context)) <= budget, "Evidence budget exceeded")
    matched = set().union(*(identifier_tokens(normalized(row["text"])) for row in context))
    require(not context or identifiers <= matched, "Exact identifier escaped packing")
    return {
        "candidates": stage_metrics(candidates, evidence, relevant),
        "context": stage_metrics(context, evidence, relevant),
        "context_bytes": len(encode_data(wire_evidence(context)).encode()),
        "exact_ids_requested": sorted(identifiers),
        "exact_ids_in_context": sorted(identifiers & matched),
        "isolation_violations": sorted(set(isolation_violations(candidates + context, evidence, SCOPE))),
        "latency_ms": round(elapsed, 3),
    }


async def probe_fixture(evidence, embedding):
    chunks, records = await fixtures(evidence, embedding)
    # Identical authorized content and vector make the excluded rows meaningful
    # controls, without requiring a different vector for the same document text.
    template = chunks[len(evidence) - 1]
    for row in chunks[len(evidence):]:
        row.update(text=template["text"], embedding=template["embedding"])
    for name, change in (
        ("deleted", {}), ("wrong-provider", {"embedding_provider": "excluded-provider"}),
        ("wrong-dimensions", {"embedding_dimensions": embedding.dimensions + 1}),
    ):
        doc = f"excluded-{name}"
        ident = {"doc_id": doc, "filename": f"{doc}.pdf"}
        chunks.append({**template, **ident, **change, "chunk_id": doc})
        records.append({**records[0], **ident, "status": DELETED if name == "deleted" else records[0]["status"]})
    return chunks, records


async def evaluate_case(mode, embedding, case):
    evidence = case.evidence
    chunks, records = await probe_fixture(evidence, embedding)
    start = perf_counter()
    vector = await embedding.embed_query(case.question)
    embedding_ms = (perf_counter() - start) * 1000
    provider = QueryVector(embedding, case.question, vector)
    async with corpus_store(mode, chunks, records, embedding.dimensions) as (collection, registry, engine):
        trace = RetrievalCapture(collection)
        rag = service(trace, registry, provider, trace, service_type=CaptureRetrieval)
        start = perf_counter()
        await rag.generate_chat_response(case.question, **SCOPE, structured=True)
        elapsed = (perf_counter() - start) * 1000
        require(trace.prompt_evidence == wire_evidence(trace.rows), "Captured context differs from selected evidence")
        selection = trace.selection
        _, identifiers, limit, budget = selection
        current = score_arm(evidence, set(case.relevant), trace.candidates, trace.rows, identifiers, limit, budget, elapsed)
        current["searches"] = len(trace.searches)

        # Replay the same primary pool and expose a common, widened pool to both
        # score arms. Widening retains the exact primary scope and query vector.
        primary_filter = trace.searches[0]["filter"]
        common_start = len(trace.searches)
        start = perf_counter()
        primary = await rag.retrieve_candidates(provider, case.question, primary_filter, SCOPE,
                                                 trace.searches[0]["limit"], trace.searches[0]["numCandidates"],
                                                 query_embedding=vector)
        cues = normalized(case.question)
        widen = bool(COMPARISON.search(cues) or SOURCE_COMPARISON.search(cues))
        wide = await rag.retrieve_candidates(
            provider, case.question, primary_filter, SCOPE, COMPARISON_CANDIDATES, COMPARISON_SEARCH_CANDIDATES,
            query_embedding=vector, recover_named=False,
        ) if widen else []
        pool = ordered_rows(primary + wide)
        expanded_ms = (perf_counter() - start) * 1000
        common_searches = len(trace.searches) - common_start
        eligible = [row for row in pool if rag.score_is_eligible(row) and Evidence.from_row("C1", row, SCOPE)]

        arms = {"current": current}
        for label, diversify in (("dense_score", False), ("score_diversity", widen)):
            start = perf_counter()
            selected = pack_scores(rag, eligible, selection, diversify=diversify)
            elapsed = (perf_counter() - start) * 1000
            arms[label] = score_arm(evidence, set(case.relevant), pool, selected, identifiers, limit, budget, elapsed)

        owner_controls = {}
        for probe in ("other-user", "other-kb"):
            scope = EXCLUSIONS[probe][0]
            control_filter = scope_filter(provider, scope)
            owner_result = await rag.retrieve_candidates(
                provider, case.question, control_filter, scope, 6, 50, query_embedding=vector,
            )
            owner_controls[probe] = [row["chunk_id"] for row in owner_result] == [f"excluded-{probe}"]
    return {
        "id": case.name, "arms": arms, "embedding_ms": round(embedding_ms, 3),
        "context_limit": limit, "context_budget_bytes": budget, "common_searches": common_searches,
        "common_pool_build_ms": round(expanded_ms, 3), "common_pool_sha256": digest(canonical([
            [row["chunk_id"], row["score"]] for row in pool
        ])),
        "query_vector_sha256": digest(canonical(vector)), "positive_owner_controls": owner_controls,
        "engine": engine,
    }


def summarize(rows):
    summary = {}
    for arm in rows[0]["arms"]:
        results = [row["arms"][arm] for row in rows]
        stats = {"latency": timing([result["latency_ms"] for result in results])}
        for stage in ("candidates", "context"):
            stats[stage] = {}
            for metric in ("recall", "precision", "mrr", "source_coverage"):
                values = [result[stage][metric] for result in results if result[stage][metric] is not None]
                stats[stage][metric] = sum(values) / len(values) if values else None
        stats["context_bytes_total"] = sum(result["context_bytes"] for result in results)
        stats["isolation_violations"] = sum(len(result["isolation_violations"]) for result in results)
        summary[arm] = stats
    return summary


async def run(args):
    spec = vars(args)
    if args.approved_local_jina is None:
        require(all(spec[key] is None for key in ("artifact_sha256", "runtime", "normalization")),
                "Local artifact options require an explicitly approved local endpoint")
        embedding = OrderedVectors()
        rows = [await evaluate_case(args.mode, embedding, case) for case in CASES]
        provenance = {"kind": "synthetic", "model": embedding.model_id, "dimensions": embedding.dimensions}
    else:
        require(args.mode == "atlas" and 1024 <= args.approved_local_jina <= 65535
                and bool(re.fullmatch(r"[0-9a-f]{64}", args.artifact_sha256 or ""))
                and bool((args.runtime or "").strip()) and args.normalization is not None,
                "Approved local Jina requires Atlas Local, a numeric port and pinned artifact/runtime/normalization")
        pinned = {"port": args.approved_local_jina, "model": JINA_MODEL, "dimensions": JINA_DIMENSIONS,
                  "artifact_sha256": args.artifact_sha256, "runtime": args.runtime, "normalization": args.normalization}
        async with local_http() as http:
            embedding = LocalJina(http, pinned)
            rows = [await evaluate_case(args.mode, embedding, case) for case in CASES]
        provenance = {"kind": "operator-attested-loopback", **pinned}
    report = {
        "configuration": {
            "mode": args.mode, "split": "development-only", "embedding": provenance, "score_floor": NEUTRAL_COSINE_SCORE,
            "supplemental_limits": [COMPARISON_CANDIDATES, COMPARISON_SEARCH_CANDIDATES],
            "source": source_metadata(),
        },
        "summary": summarize(rows), "cases": rows,
    }
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, ensure_ascii=False, allow_nan=False)
        output.write("\n")
    return int(any(not all(row["positive_owner_controls"].values())
                   or any(arm["isolation_violations"] for arm in row["arms"].values()) for row in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "atlas"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--approved-local-jina", type=int, metavar="PORT")
    parser.add_argument("--artifact-sha256")
    parser.add_argument("--runtime")
    parser.add_argument("--normalization", choices=("unit", "as-returned"))
    args = parser.parse_args()
    require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1", "Disable dotenv for retrieval verification")
    require(not args.out.exists(), "Use a new scorecard output file")

    async def bounded_run():
        async with asyncio.timeout(180):
            return await run(args)

    raise SystemExit(asyncio.run(bounded_run()))


if __name__ == "__main__":
    main()

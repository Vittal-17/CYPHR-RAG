"""M-08 development and final ablations on the immutable M-07 dataset."""

import argparse
import asyncio
import json
import math
import subprocess
import re
import sys
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from time import perf_counter

from pymongo.errors import PyMongoError
from pymongo.operations import SearchIndexModel

from app.domains.document_registry import READY
from app.domains.retrieval import NEUTRAL_COSINE_SCORE, missing_filenames
from tests.evals.adapters import ROOT, Rows, TracedRetrieval, condition, corpus_store, service
from tests.evals.run_eval import (
    CORPUS, SCHEMA, compare, deterministic_hash, evaluate, isolation_failures, source_metadata,
)
from tests.evals.scoring import canonical, digest, load_corpus, require

BM25_SPEC_PATH = ROOT / "infra/atlas/m08_bm25_eval_index.json"
BM25_SPEC = json.loads(BM25_SPEC_PATH.read_bytes())
INDEX = BM25_SPEC["name"]
BM25_DEFINITION = BM25_SPEC["definition"]
RRF_CONSTANT = 60
VARIANTS = ("dense", "bm25", "rrf")
FROZEN_FILES = {
    "backend/tests/evals/corpus/v1.json": "93c9de3757d7fba1b28b64064fbf49caa35a4f70e1fb0c1e6c2cc5a15e1f82c1",
    "docs/remediation/M-07/baseline-offline.json": "f971efcd672a3317a57d1722c606f2b93a8c10957c56269f788c2648f9f6d659",
    "docs/remediation/M-07/baseline-atlas.json": "24c93f48c164b00118066d42051a9fb6801ddf14e72c7e541ee722357a6c218c",
}
BASELINE_COMMIT = "47ca1d6f602cd65c456d13846ad8cf26fa312d42"


CONTRACTS = {
    "v1": {
        "completion": "literal-context-extractor-v1",
        "output": "original-plaintext",
    },
    "v2": {
        "completion": "literal-context-extractor-v2",
        "output": "same-extractor-with-exact-excerpt-evidence-ids",
    },
}


RETRIEVAL_DELTA = "exact-identifier-priority-and-json-evidence-budget-v1"


def generation_config(protocol):
    return {"application": "m09-json-claims-v1", **CONTRACTS[protocol]}


def controlled_comparison(baseline, candidate, protocol):
    configuration = dict(candidate["configuration"])
    generation = configuration.pop("generation")
    require(generation == generation_config(protocol), "Invalid generation comparison")
    require(configuration.pop("application_retrieval_delta") == RETRIEVAL_DELTA, "Invalid application retrieval comparison")
    models = configuration["models"]
    require(models["completion"] == CONTRACTS[protocol]["completion"], "Different completion fixture")
    configuration["models"] = {**models, "completion": CONTRACTS["v1"]["completion"]}
    require(candidate["deterministic_sha256"] == deterministic_hash(candidate), "Evaluation result hash mismatch")
    aligned = {**candidate, "configuration": configuration}
    aligned["deterministic_sha256"] = deterministic_hash(aligned)
    return compare_frozen(baseline, aligned)


def lexical_terms(text):
    return re.findall(r"[^\W_]+", text.casefold())


def lexical_pipeline(query, filters, scope, limit, registry):
    clauses, excluded = [], []
    for key, rule in filters.items():
        if "$eq" in rule:
            clauses.append({"equals": {"path": key, "value": rule["$eq"]}})
        if "$in" in rule:
            clauses.append({"in": {"path": key, "value": rule["$in"]}})
        if "$nin" in rule:
            excluded.append({"in": {"path": key, "value": rule["$nin"]}})
    compound = {
        "must": [{"text": {"path": "text", "query": query}}],
        "filter": clauses,
    }
    if excluded:
        compound["mustNot"] = excluded
    return [
        {"$search": {"index": INDEX, "compound": compound, "sort": {
            "score": {"$meta": "searchScore"}, "chunk_id": 1,
        }}},
        {"$limit": limit},
        {"$match": filters},
        {"$project": {
            **dict.fromkeys(("user_id", "kb_id", "doc_id", "filename", "chunk_id", "page",
                             "text", "registry_managed", "ingestion_attempt"), 1),
            "lexical_score": {"$meta": "searchScore"},
        }},
        *registry.visibility_stages(scope),
    ]


class OfflineBM25:
    """Reference BM25 over fixture term counts. Atlas runs its own analyzer and scoring."""

    def __init__(self, collection, chunks, records):
        self.collection = collection
        self.chunks = chunks
        self.registry = {record["doc_id"]: record for record in records}
        self.counts = [Counter(lexical_terms(row["text"])) for row in chunks]
        self.lengths = [sum(counts.values()) for counts in self.counts]
        self.average_length = sum(self.lengths) / len(chunks)
        self.frequency = Counter(token for counts in self.counts for token in counts)

    def aggregate(self, pipeline):
        if "$search" not in pipeline[0]:
            return self.collection.aggregate(pipeline)
        search, limit, match, _, lookup, _ = pipeline
        filters = match["$match"]
        scope = lookup["$lookup"]["pipeline"][0]["$match"]
        terms = set(lexical_terms(search["$search"]["compound"]["must"][0]["text"]["query"]))
        scores = []
        for row, counts, length in zip(self.chunks, self.counts, self.lengths, strict=True):
            if not all(condition(row.get(key), rule) for key, rule in filters.items()):
                continue
            penalty = 1.2 * (0.25 + 0.75 * length / self.average_length)
            score = sum(
                math.log1p((len(self.chunks) - self.frequency[term] + 0.5) / (self.frequency[term] + 0.5))
                * 2.2 * counts[term] / (counts[term] + penalty)
                for term in sorted(terms.intersection(counts))
            )
            if score > 0:
                scores.append({**row, "lexical_score": score})
        visible = []
        for row in sorted(scores, key=lambda item: (-item["lexical_score"], item["chunk_id"]))[:limit["$limit"]]:
            record = self.registry.get(row["doc_id"], {})
            if (all(record.get(key) == value for key, value in scope.items()) and record.get("status") == READY
                    and record.get("published_attempt") == row["ingestion_attempt"]):
                visible.append(row)
        return Rows(visible)


@asynccontextmanager
async def ablation_store(mode, chunks, records, dimensions, *, use_lexical):
    async with corpus_store(mode, chunks, records, dimensions) as (collection, registry, engine):
        if use_lexical and mode == "offline":
            collection = OfflineBM25(collection, chunks, records)
        elif use_lexical:
            await collection.create_search_index(SearchIndexModel(
                name=INDEX, type=BM25_SPEC["type"], definition=BM25_DEFINITION,
            ))
            expected = {row["chunk_id"] for row in chunks}
            pipeline = [
                {"$search": {"index": INDEX, "exists": {"path": "chunk_id"}}},
                {"$limit": len(chunks)}, {"$project": {"chunk_id": 1}},
            ]
            async with asyncio.timeout(45):
                while True:
                    indexes = await collection.list_search_indexes(INDEX).to_list(length=1)
                    if indexes and indexes[0].get("queryable"):
                        indexed = await collection.aggregate(pipeline).to_list(length=len(chunks))
                        if {row["chunk_id"] for row in indexed} == expected:
                            break
                    await asyncio.sleep(0.25)
        yield collection, registry, engine


def fuse(dense, lexical):
    scores = defaultdict(float)
    rows = {}
    for ranking in (dense, lexical):
        for rank, row in enumerate(ranking, start=1):
            key = row["chunk_id"]
            scores[key] += 1 / (RRF_CONSTANT + rank)
            rows.setdefault(key, row)
    return [rows[key] for key in sorted(scores, key=lambda key: (-scores[key], key))]


class AblationRetrieval(TracedRetrieval):
    def __init__(self, *args, variant, **kwargs):
        super().__init__(*args, **kwargs)
        self.variant = variant

    def score_is_eligible(self, row):
        score = row.get("lexical_score", 0)
        return (math.isfinite(score) and score > 0) or super().score_is_eligible(row)

    async def retrieve_candidates(self, provider, query, filters, scope, limit, num_candidates, **options):
        trace = self.mongo.collection
        restriction = filters.get("filename", {})
        if options.get("recover_named", True):
            trace.filename = restriction.get("$eq")
            trace.filenames = restriction.get("$in", [trace.filename] if trace.filename else [])
        dense = []
        if self.variant != "bm25":
            dense = await super().retrieve_candidates(provider, query, filters, scope, limit, num_candidates, **options)
        if self.variant == "dense":
            return dense
        async def search(query_filters, row_limit):
            pipeline = lexical_pipeline(query, query_filters, scope, row_limit, self.registry)
            return await trace.aggregate(pipeline).to_list(length=row_limit)

        lexical = await search(filters, limit)
        if options.get("recover_named", True):
            supplemented = await asyncio.gather(*(
                search({**filters, "filename": {"$eq": name}}, 4) for name in missing_filenames(filters, lexical)
            ))
            lexical.extend(row for batch in supplemented for row in batch)
        trace.candidates.extend(lexical)
        if self.variant == "bm25":
            return lexical
        dense_is_eligible = super().score_is_eligible
        return fuse([row for row in dense if dense_is_eligible(row)], lexical)


def compare_frozen(baseline, candidate):
    """Validate original artifacts, then compare exactly the same frozen gates."""
    mode = baseline["configuration"]["mode"]
    require(mode in ("offline", "atlas"), "Unsupported frozen mode")
    relative = f"docs/remediation/M-07/baseline-{mode}.json"
    require(baseline == json.loads((ROOT / relative).read_bytes()), "Expected the frozen M-07 baseline")
    for report in (baseline, candidate):
        require(report["deterministic_sha256"] == deterministic_hash(report), "Evaluation result hash mismatch")
    commit = candidate["provenance"]["commit"]
    if commit != BASELINE_COMMIT:
        require(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit), "Invalid candidate commit")
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", BASELINE_COMMIT, commit], cwd=ROOT,
            capture_output=True, timeout=5, check=False,
        )
        require(ancestry.returncode == 0, "Different base commit")
    require(candidate["dataset"]["sha256"] == FROZEN_FILES["backend/tests/evals/corpus/v1.json"], "Different corpus")
    configuration = dict(candidate["configuration"])
    change = configuration.pop("retrieval")
    require(change == retrieval_config(change["variant"], change["min_score"], None), "Invalid controlled differences")
    # M-07 requires identical configurations. Only the validated retrieval
    # change is removed in this temporary view. Scoring and gates are shared.
    aligned = {**candidate, "configuration": configuration}
    aligned["deterministic_sha256"] = deterministic_hash(aligned)
    return compare(baseline, aligned)


def retrieval_config(variant, min_score, split):
    require(variant in VARIANTS and 0.5 <= min_score <= 1, "Invalid retrieval configuration")
    require(variant != "bm25" or min_score == NEUTRAL_COSINE_SCORE, "BM25 does not use a dense cutoff")
    return {
        "revision": "m08r1", "variant": variant, "min_score": min_score,
        "split": split or "all", "bm25_index": BM25_SPEC if variant != "dense" else None,
        "offline_bm25": {"k1": 1.2, "b": 0.75, "analyzer": "unicode-word"} if variant != "dense" else None,
        "rrf_constant": RRF_CONSTANT if variant == "rrf" else None,
        "evidence_policy": "m08r1-bounded-document-and-identifier-support",
    }


async def run(args):
    for name, expected in FROZEN_FILES.items():
        require(digest((ROOT / name).read_bytes()) == expected, f"Frozen file hash mismatch in {name}")
    corpus, sha = load_corpus(CORPUS)
    config = retrieval_config(args.variant, args.min_score, args.split)
    start = perf_counter()
    result = await evaluate(
        args.mode, corpus, None, split=args.split,
        store_factory=partial(ablation_store, use_lexical=args.variant != "dense"),
        service_factory=partial(service, service_type=AblationRetrieval, variant=args.variant, min_score=args.min_score),
    )
    result["configuration"].update(retrieval=config, application_retrieval_delta=RETRIEVAL_DELTA,
                                   generation=generation_config("v2"))
    result.update(
        schema=SCHEMA, dataset={"version": corpus["version"], "sha256": sha}, provenance=source_metadata(BM25_SPEC_PATH),
    )
    result["deterministic_sha256"] = deterministic_hash(result)
    if args.split is None:
        baseline = json.loads((ROOT / f"docs/remediation/M-07/baseline-{args.mode}.json").read_bytes())
        result["frozen_comparison"] = controlled_comparison(baseline, result, "v2")
    args.json.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    split = args.split or "all"
    m = result["summary"][split]["metrics"]
    print(f"{args.mode} {args.variant} {split} cutoff={args.min_score} recall@6={m['recall@6']:.4f} "
          f"MRR={m['mrr']:.4f} clean abstention={m['abstention_recall']:.4f} "
          f"isolation={len(isolation_failures(result))} frozen failures={len(result.get('frozen_comparison', []))} "
          f"elapsed={perf_counter()-start:.2f}s")
    return int(bool(isolation_failures(result) or result.get("frozen_comparison")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "atlas"), required=True)
    parser.add_argument("--variant", choices=VARIANTS, default="dense")
    parser.add_argument("--min-score", type=float, default=NEUTRAL_COSINE_SCORE)
    parser.add_argument("--split", choices=("dev",))
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()

    async def bounded():
        async with asyncio.timeout(110):
            return await run(args)

    try:
        return asyncio.run(bounded())
    except (ValueError, OSError, TimeoutError, PyMongoError) as exc:
        parser.exit(2, f"Local M-08 evaluation unavailable or invalid: {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())

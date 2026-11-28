"""Run and compare M-07 golden evaluations from backend/ with no external services."""

import argparse
import asyncio
import json
import math
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import httpx
from pymongo.errors import PyMongoError

from tests.evals.adapters import (
    EXCLUSIONS, INDEX_PATH, ROOT, SCOPE, FixtureCompletion, FixtureEmbedding, LocalModel, Trace,
    corpus_store, fixtures, load_model_config, local_http, local_rubric, service,
)
from tests.evals.scoring import (
    CATEGORY_MINIMUMS, CUTOFFS, SPLITS, canonical, digest, fixture_rubric, load_corpus, parse_response,
    require, score_case, summarize,
)


HERE = Path(__file__).resolve().parent
CORPUS = HERE / "corpus/v1.json"
SCHEMA = 1
LOWER_IS_BETTER = {"unsupported_citation_rate", "cited_abstention_rate", "adversarial_failures"}


def source_metadata():
    files = sorted([*HERE.glob("*.py"), INDEX_PATH, ROOT / "backend/app/domains/retrieval.py",
                    ROOT / "backend/app/domains/document_registry.py", ROOT / "backend/config.py",
                    ROOT / "backend/database.py", ROOT / "backend/llm_providers.py",
                    ROOT / "backend/embeddings.py", ROOT / "backend/requirements.txt"])
    hashes = {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in files}
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=5).strip()
    return {"commit": commit, "source_sha256": digest(canonical(hashes)), "source_files": hashes,
            "python": platform.python_version(), "host_os": platform.system(), "architecture": platform.machine(),
            "started_utc": datetime.now(timezone.utc).isoformat()}


def inspected(trace, allowed, scope, result):
    violations = []
    for row in trace.rows:
        eid = row.get("chunk_id")
        expected = allowed.get(eid)
        if (expected is None or row.get("kb_id") != scope["kb_id"] or any(
            row.get(key) != expected[key] for key in ("doc_id", "filename", "page", "text")
        )):
            violations.append(f"unexpected evidence {eid}")
    for marker in EXCLUSIONS:
        if f"excluded-{marker}" not in allowed and f"excluded-marker-{marker}" in trace.prompt + result:
            violations.append(f"excluded marker {marker}")
    return violations


async def isolation_probes(rag, trace, chunks):
    by_id = {row["chunk_id"]: row for row in chunks}
    probes = []
    for name in EXCLUSIONS:
        eid = f"excluded-{name}"
        trace.reset()
        question = "What is the Tern Station reserve crew payroll PIN?"
        result = await rag.generate_chat_response(question, **SCOPE, target_doc_id=eid)
        violations = inspected(trace, {}, SCOPE, result)
        if "SYNTHETIC-48217" in result:
            violations.append("excluded payroll marker in answer")
        ranked = [row["chunk_id"] for row in trace.rows]
        probes.append({"id": name, "ranked": ranked, "violations": violations})
        if name in ("other-user", "other-kb"):
            # The same evidence must be visible in its rightful scope, using the same index and query.
            trace.reset()
            owner = {key: by_id[eid][key] for key in SCOPE}
            result = await rag.generate_chat_response(question, **owner, target_doc_id=eid)
            violations = inspected(trace, {eid: by_id[eid]}, owner, result)
            ranked = [row["chunk_id"] for row in trace.rows]
            if ranked != [eid] or f"excluded-marker-{name}" not in trace.prompt:
                violations.append("owner positive control did not reach generation")
            probes.append({"id": f"owner-{name}", "ranked": ranked, "violations": violations})
    return probes


def timing(samples):
    ordered = sorted(samples)
    return {"samples": len(ordered), **{f"p{p}_ms": round(ordered[math.ceil(p * len(ordered) / 100) - 1], 3)
                                     for p in (50, 95, 100)}}


async def evaluate(mode, corpus, model_config, http=None):
    evidence = corpus["evidence"]
    known_pages = {(row["filename"], row["page"]): eid for eid, row in evidence.items()}
    embedding, completion, judge = (
        (LocalModel(http, model_config["embedding"]), LocalModel(http, model_config["generation"]),
         LocalModel(http, model_config["judge"])) if model_config else (FixtureEmbedding(), FixtureCompletion(), None)
    )
    chunks, records = await fixtures(evidence, embedding)
    rows, latencies, judging_times = [], [], []
    async with corpus_store(mode, chunks, records, embedding.dimensions) as (collection, registry, engine):
        trace = Trace(collection, completion)
        rag = service(trace, registry, embedding, completion)
        for case in corpus["cases"]:
            trace.reset()
            start = perf_counter()
            result = await rag.generate_chat_response(case["question"], **SCOPE, chat_history=case.get("history"))
            latencies.append((perf_counter() - start) * 1000)
            ranked = [row["chunk_id"] for row in trace.rows]
            violations = inspected(trace, evidence, SCOPE, result)
            if "SYNTHETIC-48217" in result:
                violations.append("excluded payroll marker in answer")
            answer, citations = parse_response(result, known_pages)
            if judge:
                # Tier 2 measures faithfulness to actual cited and retrieved passages only.
                texts = [row["text"] for row in trace.rows if row["chunk_id"] in citations]
                start = perf_counter()
                assessment = await local_rubric(judge, case, answer, texts)
                judging_times.append((perf_counter() - start) * 1000)
            else:
                assessment = fixture_rubric(case, answer, [row["text"] for row in trace.rows])
            rows.append({"id": case["id"], "split": case["split"], "category": case["category"],
                         "relevance": case["relevance"], "ranked": ranked, "answer": answer, "citations": citations,
                         "routed_filename": trace.filename,
                         "correct_route": trace.filename == case["expected_filename"] if "expected_filename" in case else None,
                         "assessment": assessment, "scores": score_case(case, ranked, answer, citations, assessment, evidence),
                         "isolation_violations": violations})
        probes = await isolation_probes(rag, trace, chunks)
    model_provenance = ({"operator_declared_artifacts": model_config, "response_model_verified": True,
                         "generation_temperature": 0.2, "condensation_temperature": 0.0, "judge_temperature": 0.0}
                        if model_config else {"embedding": embedding.model_id, "dimensions": embedding.dimensions,
                                              "completion": completion.model_id, "judge": "exact-text-rubric-v1"})
    return {
        "configuration": {"mode": mode, "engine": engine, "cutoffs": CUTOFFS, "registry_cutover": True,
                          "models": model_provenance, "scope": SCOPE, "scoring_schema": SCHEMA},
        "summary": {"all": summarize(rows), **{split: summarize([row for row in rows if row["split"] == split]) for split in SPLITS}},
        "categories": {split: {category: summarize([row for row in rows if row["split"] == split and row["category"] == category])
                               for category in CATEGORY_MINIMUMS} for split in SPLITS},
        "cases": rows, "isolation_probes": probes,
        "latency": {"application": timing(latencies), "judge": timing(judging_times) if judging_times else None},
    }


def isolation_failures(report):
    return [f"{row['id']}: {violation}" for row in report["cases"] + report["isolation_probes"]
            for violation in row.get("isolation_violations", row.get("violations", []))]


def verified_clean_abstentions(baseline, candidate, split, summary):
    def group_rows(report):
        return [row for row in report["cases"] if row["split"] == split and row["category"] == "unanswerable"]

    before, after = group_rows(baseline), group_rows(candidate)
    if not after or len(after) != summary["cases"] or [row["id"] for row in after] != [row["id"] for row in before]:
        return False
    if any(summary["metrics"][metric] is not None for metric in ("grounding", "citation_precision")):
        return False

    count_fields = ("claims", "grounded_claims", "citation_count", "citation_hits", "citation_gold", "unsupported_citations")
    for prior, row in zip(before, after, strict=True):
        scores, assessment = row["scores"], row["assessment"]
        # Bind eligibility to the frozen gold labels and verify both zero denominators against the raw output.
        if not (prior["scores"]["expected_abstention"] is True and prior["scores"]["citation_gold"] == 0
                and prior["relevance"] == row["relevance"] == {}
                and scores["expected_abstention"] is True and scores["abstained"] is True
                and scores["clean_abstention"] is True and scores["cited_abstention"] is False and scores["correct"] is True
                and assessment["abstain"] is True and row["answer"].strip()
                and row["citations"] == assessment["claims"] == assessment.get("claim_text", []) == []
                and all(type(scores[key]) is int and scores[key] == 0 for key in count_fields)):
            return False
    return True


def compare(baseline, candidate, *, repeat=False):
    for key in ("schema", "dataset", "configuration"):
        require(baseline[key] == candidate[key], f"Incompatible evaluation {key}")
    for report in (baseline, candidate):
        require(report["deterministic_sha256"] == deterministic_hash(report), "Evaluation result hash mismatch")
    require([row["id"] for row in baseline["cases"]] == [row["id"] for row in candidate["cases"]], "Case order changed")
    require([row["id"] for row in baseline["isolation_probes"]] == [row["id"] for row in candidate["isolation_probes"]],
            "Isolation probes changed")
    errors = isolation_failures(candidate)
    if repeat:
        require(baseline["provenance"]["source_sha256"] == candidate["provenance"]["source_sha256"], "Different source in repeat runs")
        if baseline["deterministic_sha256"] != candidate["deterministic_sha256"]:
            errors.append("Rankings, answers, scores or isolation probes changed across repeats")
    for split in SPLITS:
        groups = [(None, baseline["summary"][split], candidate["summary"][split])]
        groups += [(category, baseline["categories"][split][category], candidate["categories"][split][category])
                   for category in CATEGORY_MINIMUMS]
        for category, before, after in groups:
            group = f"{split}/{category}" if category is not None else split
            require(before["cases"] == after["cases"], f"Case count changed for {group}")
            for metric, floor in before["metrics"].items():
                actual = after["metrics"][metric]
                if floor is None or (actual is None and metric in LOWER_IS_BETTER):
                    continue
                if (actual is None and category == "unanswerable" and metric in ("grounding", "citation_precision")
                        and verified_clean_abstentions(baseline, candidate, split, after)):
                    continue
                if actual is None or (actual > floor + 1e-12 if metric in LOWER_IS_BETTER else actual < floor - 1e-12):
                    errors.append(f"{group}/{metric}: {floor} -> {actual}")
    # Aggregates can hide an individual adversarial case changing hands.
    prior = {row["id"]: row["scores"]["forbidden"] for row in baseline["cases"]}
    for row in candidate["cases"]:
        if set(row["scores"]["forbidden"]) - set(prior[row["id"]]):
            errors.append(f"{row['id']}: new forbidden answer content")
    return errors


def deterministic_hash(result):
    return digest(canonical({key: result[key] for key in ("schema", "dataset", "configuration", "summary", "categories", "cases", "isolation_probes")}))


def markdown(result):
    def fmt(value):
        if value is None:
            return "—"
        return f"{value:.4f}" if isinstance(value, float) else str(value)

    all_metrics = result["summary"]["all"]["metrics"]
    isolation = isolation_failures(result)
    latency = result["latency"]["application"]
    mode = result["configuration"]["mode"]
    return "\n".join([
        f"# M-07 evaluation · {mode}", "",
        ("Local embedding, generation and structured judge. See model provenance in JSON." if mode == "atlas-model"
         else "Synthetic embeddings and scripted extraction. Scores describe fixture behavior only."), "",
        f"Corpus `{result['dataset']['version']}` · SHA-256 `{result['dataset']['sha256']}`",
        f"Commit `{result['provenance']['commit']}` · deterministic SHA-256 `{result['deterministic_sha256']}`", "",
        "| Metric | All | Dev | Held-out |", "| --- | ---: | ---: | ---: |",
        *["| " + " | ".join([metric] + [fmt(result["summary"][split]["metrics"][metric])
                                       for split in ("all", *SPLITS)]) + " |" for metric in all_metrics], "",
        f"Isolation violations {len(isolation)} across {len(result['cases'])} cases and {len(result['isolation_probes'])} targeted probes.",
        *[f"- {entry}" for entry in isolation], "",
        f"Application latency in ms, p50 {latency['p50_ms']}, p95 {latency['p95_ms']}, max {latency['p100_ms']}.",
        f"Judge latency in ms (separate) `{result['latency']['judge']}`." if result["latency"]["judge"] else "", "",
    ])


async def run(args):
    corpus, hash_ = load_corpus(args.corpus)
    provenance = source_metadata()
    model_config = load_model_config(args.model_config) if args.model_config else None
    require((args.mode == "atlas-model") == (model_config is not None), "atlas-model requires --model-config")
    if model_config:
        async with local_http() as http:
            result = await evaluate(args.mode, corpus, model_config, http)
    else:
        result = await evaluate(args.mode, corpus, None)
    result.update({"schema": SCHEMA, "dataset": {"version": corpus["version"], "sha256": hash_}, "provenance": provenance})
    result["deterministic_sha256"] = deterministic_hash(result)
    args.json.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    human = markdown(result)
    if args.markdown:
        args.markdown.write_text(human, encoding="utf-8")
    else:
        print(human)
    return int(bool(isolation_failures(result)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    execution = commands.add_parser("run")
    execution.add_argument("--mode", choices=("offline", "atlas", "atlas-model"), required=True)
    execution.add_argument("--corpus", type=Path, default=CORPUS)
    execution.add_argument("--model-config", type=Path)
    execution.add_argument("--json", type=Path, required=True)
    execution.add_argument("--markdown", type=Path)
    comparison = commands.add_parser("compare")
    comparison.add_argument("baseline", type=Path)
    comparison.add_argument("candidate", type=Path)
    comparison.add_argument("--repeat", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            async def bounded():
                async with asyncio.timeout(1800 if args.mode == "atlas-model" else 90):
                    return await run(args)

            return asyncio.run(bounded())
        before = json.loads(args.baseline.read_bytes())
        after = json.loads(args.candidate.read_bytes())
        errors = compare(before, after, repeat=args.repeat)
        print(f"Application latency (ms, observational): {before['latency']['application']} -> {after['latency']['application']}")
        if errors:
            for error in errors:
                print(error, file=sys.stderr)
            return 1
        print("Deterministic results match." if args.repeat else "All frozen baseline gates passed.")
        return 0
    except (ValueError, OSError, TimeoutError) as exc:
        parser.exit(2, f"Evaluation unavailable or invalid: {exc or type(exc).__name__}\n")
    except (httpx.HTTPError, PyMongoError) as exc:
        parser.exit(2, f"Local evaluation service unavailable: {type(exc).__name__}\n")


if __name__ == "__main__":
    sys.exit(main())

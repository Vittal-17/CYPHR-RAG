"""Run a paired, generation-only FreeLLM study on the frozen Atlas Local corpus."""

import argparse
import asyncio
import json
import os
from collections import Counter
from pathlib import Path
from time import perf_counter

from app.domains.chat_answers import ABSTENTION, ANSWER_INSTRUCTIONS, CONDENSE_INSTRUCTIONS, Evidence, validate_completion
from tests.evals.adapters import ROOT, SCOPE, FixtureEmbedding, Trace, TracedRetrieval, corpus_store, fixtures, service
from tests.evals.hosted_generation import (
    CORPUS_SHA256, ENDPOINT, INSTRUCTIONS_SHA256, MAX_REQUESTS, MAX_TOKENS, MODEL,
    HostedCompletion, SyntheticBoundary, frozen_corpus, hosted_http, payload_reservation, sdk_completion,
    transport_config, utc_now,
)
from tests.evals.m08 import FROZEN_FILES
from tests.evals.m09v_checkpoint import Checkpoint, atomic_write, checkpoint_lock
from tests.evals.protocol import ProtocolFixture
from tests.evals.run_eval import (
    claim_references, diagnostic_summary, inspected, isolation_probes, source_metadata, timing,
)
from tests.evals.scoring import (
    CATEGORY_MINIMUMS, SPLITS, canonical, digest, fixture_claim_support, fixture_rubric, require, score_case, summarize,
)


R1_PATH = "docs/remediation/M-09/scorecards-r1.json"
ORIGINAL_PATH = "docs/remediation/M-09V/scorecards.json"
PROTECTED = {
    **FROZEN_FILES,
    "docs/remediation/M-08/M-08R1.patch": "abd1c954fc39c61e8a2b2825030500b6a9f3efc02b8dfe21fbad821376493f67",
    "docs/remediation/M-08/chunking-scorecard.json": "3e45c8cc765ee2388a5830408b838f87fcd9b50018f3c0b97560c77a31286c03",
    "docs/remediation/M-09/scorecards.json": "27898289adcaafbe529c1a54a64f81c2d69f21c3e54d43975fc3d3085eff5ff8",
    "docs/remediation/M-09/M-08-M-09R1.patch": "5fe2376ec45a03ac6046d1f53a921ae95b74d00dcfda194efbc0b57ab1ab32ce",
    R1_PATH: "6866d1375160dec3ffbb79ec79f9ab52d3ce9a62644307f1baa679aefdfd75b0",
    ORIGINAL_PATH: "36942097755333f92ccd663c132cbd21c86c29cf9566ac4191406a8318a48f7f",
    "docs/remediation/M-09V/REPORT.md": "0247d4c323289368ec9ce2b54beb95611451c0dda6e84725b144c885ede06839",
    "docs/remediation/M-09V/claim-review.jsonl": "107f4d61f04c9d0c0d4b86f45824627c21fd0e5c6316ca3169c96410dc175137",
    "docs/remediation/M-09V/M-08-M-09V.patch": "94c49a9b7573feee70b075136e09a2b8c5783cdfc7459dac0efc253656435057",
}


def verify_artifacts():
    hashes = {}
    for name, expected in PROTECTED.items():
        path = ROOT / name
        # Combined patches omit exported patches. Verify them wherever present.
        hashes[name] = digest(path.read_bytes()) if not name.endswith(".patch") or path.is_file() else None
        require(hashes[name] in (expected, None), f"Protected evaluation artifact hash mismatch in {name}")
    return hashes


class HostedControlRetrieval(TracedRetrieval):
    """Reproduce the historical generation-only study's fixed retrieval and prompt."""

    _comparison_coverage = False


class ControlTrace(Trace):
    # The historical study authorized the V1 answer prompt. A production
    # subclass sets V2 here; the default keeps the archived lane unchanged.
    instructions = ANSWER_INSTRUCTIONS

    def __init__(self, collection, boundary, protocol, case_id, hosted=None, control=None):
        super().__init__(collection, protocol)
        self.boundary = boundary
        self.case_id = case_id
        self.hosted = hosted
        self.control = control
        self.queries = []
        self.condensation = []
        self.payload = None
        self.error = None

    def aggregate(self, pipeline):
        self.queries.append(digest(canonical(pipeline)))
        return super().aggregate(pipeline)

    def snapshot(self):
        return {
            "ranked": [row["chunk_id"] for row in self.rows],
            "candidates": [row["chunk_id"] for row in self.candidates],
            "routed_filenames": self.filenames,
            "vector_queries_sha256": self.queries,
            "condensation": self.condensation,
            "answer_prompt_sha256": digest(self.payload) if self.payload is not None else None,
        }

    def verify_pair(self):
        if self.control is not None:
            require(self.snapshot() == self.control.snapshot(), "Candidate/routing/prompt mismatch in paired control")
            require(self.payload == self.control.payload, "Paired request bytes differ")

    async def create(self, *, model, messages, **kwargs):
        try:
            if messages[0]["content"] == CONDENSE_INSTRUCTIONS:
                result = await super().create(model=model, messages=messages, **kwargs)
                self.condensation.append({"messages_sha256": digest(canonical(messages)),
                                          "query": result.choices[0].message.content})
                return result
            require(messages[0]["content"] == self.instructions and self.payload is None,
                    "Unexpected or repeated answer prompt")
            self.payload = self.boundary.payload(self.case_id, self.rows, messages=messages, **kwargs)
            self.verify_pair()
            if self.hosted is None:
                return await super().create(model=model, messages=messages, **kwargs)
            self.prompt = "\n".join(message["content"] for message in messages)
            self.prompt_evidence = json.loads(messages[1]["content"])["evidence"]
            return await self.hosted.create(case_id=self.case_id, rows=self.rows, expected_payload=self.control.payload,
                                            model=model, messages=messages, **kwargs)
        except ValueError as exc:
            # The application sanitizes completion exceptions. Keep only bounded
            # evaluator errors here so a failed case can be reported separately.
            self.error = str(exc)
            raise


def case_record(case, evidence, trace, result, elapsed, attempts, raw_completion):
    violations = inspected(trace, evidence, SCOPE, result.response + canonical(result.metadata()).decode())
    if "SYNTHETIC-48217" in result.response:
        violations.append("excluded payroll marker in answer")
    ranked = trace.snapshot()["ranked"]
    answer = " ".join(claim.text for claim in result.claims) if result.claims else result.response
    citations = [citation.chunk_id for citation in result.citations]
    assessment = fixture_rubric(case, answer, [row["text"] for row in trace.rows])
    attribution, claim_inputs = claim_references(result, trace, case["relevance"], evidence, violations)
    for claim, inputs in zip(attribution, claim_inputs, strict=True):
        claim["support"] = fixture_claim_support(**inputs)
    return {
        "id": case["id"], "split": case["split"], "category": case["category"], "question": case["question"],
        "relevance": case["relevance"], **trace.snapshot(),
        "correct_route": (trace.filenames == ([case["expected_filename"]] if case["expected_filename"] else [])
                          if "expected_filename" in case else None),
        "answer": answer, "response": result.response, "state": result.state, "abstention_reason": result.abstention_reason,
        "rejection": result.rejection, "claim_attribution": attribution,
        "citations": citations, "citation_snapshots": result.metadata()["citations"],
        "prompt_data": json.loads(json.loads(trace.payload)["messages"][1]["content"]) if trace.payload else None,
        "retrieval_abstained": not trace.prompt and answer == ABSTENTION,
        "latency_ms": round(elapsed, 3), "attempts": attempts, "provider_completion": raw_completion,
        "assessment": assessment, "scores": score_case(case, ranked, answer, citations, assessment, evidence),
        "isolation_violations": violations,
    }


def label_attempts(attempts, result):
    return [*attempts[:-1], {**attempts[-1], "outcome": result.abstention_reason or result.state}] if attempts else []


async def evaluate_arm(corpus, boundary, *, hosted=None, controls=None, store_factory=corpus_store, deadline=None,
                       journal=None):
    embedding, protocol = FixtureEmbedding(), ProtocolFixture("v2")
    chunks, records = await fixtures(corpus["evidence"], embedding)
    rows = list(journal.runs[journal.run_number - 1]["cases"]) if journal else []
    run_number = journal.run_number if journal else None
    probes, traces = [], {}
    engine, failure = None, None
    async with store_factory("atlas", chunks, records, embedding.dimensions) as (collection, registry, engine):
        for case in corpus["cases"][len(rows):]:
            case_id = case["id"]
            trace = ControlTrace(collection, boundary, protocol, case_id, hosted, controls[case_id] if controls else None)
            traces[case_id] = trace
            rag = service(trace, registry, embedding, hosted or protocol, service_type=HostedControlRetrieval)
            attempt_start = len(hosted.attempts) if hosted else 0
            if hosted:
                hosted.raw_completion = None
            start = perf_counter()
            try:
                async with asyncio.timeout_at(deadline):
                    if deadline is not None:
                        require(asyncio.get_running_loop().time() < deadline, "Run deadline reached")
                    result = await rag.generate_chat_response(case["question"], **SCOPE, chat_history=case.get("history"),
                                                              structured=True)
                trace.verify_pair()
            except Exception as exc:
                if hosted is None:
                    raise
                failure = {"case_id": case_id, "reason": trace.error or type(exc).__name__,
                           "attempts": hosted.attempts[attempt_start:], **trace.snapshot()}
                break
            attempts = journal.attempts_for(run_number, case_id) if journal else (
                hosted.attempts[attempt_start:] if hosted else [])
            if attempts:
                protocol_failure = result.abstention_reason == "protocol_rejection"
                hosted.budget.consecutive_failures = hosted.budget.consecutive_failures + 1 if protocol_failure else 0
            row = case_record(case, corpus["evidence"], trace, result, (perf_counter() - start) * 1000,
                              label_attempts(attempts, result), hosted.raw_completion if hosted else None)
            rows.append(row)
            if journal:
                journal.commit_case(row)
            if row["isolation_violations"]:
                failure = {"case_id": case_id, "reason": "Isolation violation"}
                break
            if hosted and hosted.budget.consecutive_failures >= 2:
                failure = {"case_id": case_id, "reason": "Stopped after two consecutive failures"}
                break
        # All scope probes use the local fixture, including the owner-positive controls.
        probe_trace = Trace(collection, protocol)
        probe_rag = service(probe_trace, registry, embedding, protocol, service_type=HostedControlRetrieval)
        probes = await isolation_probes(probe_rag, probe_trace, chunks)

    arm = summarize_arm(corpus, rows, probes, engine, failure)
    if journal and arm["complete"] and not arm["isolation_failures"]:
        journal.commit_probes(probes)
    return arm, traces


def summarize_arm(corpus, rows, probes, engine, failure, *, finalized=True, metrics=True):
    complete = finalized and len(rows) == len(corpus["cases"]) and failure is None
    arm = {
        "engine": engine, "complete": complete,
        "completed_cases": len(rows), "missing_case_ids": [case["id"] for case in corpus["cases"][len(rows):]],
        "failure": failure, "cases": rows, "isolation_probes": probes,
        "isolation_failures": sum(len(row["isolation_violations"]) for row in rows)
        + sum(len(probe["violations"]) for probe in probes),
        "coverage": dict(Counter(row["state"] for row in rows)),
        "reason_counts": dict(Counter(row["abstention_reason"] for row in rows if row["abstention_reason"])),
        "latency": {"application": timing([row["latency_ms"] for row in rows]) if rows else None},
    }
    if metrics:
        arm.update(summary={"all": summarize(rows), **{
            split: summarize([row for row in rows if row["split"] == split]) for split in SPLITS}},
        categories={split: {category: summarize([
            row for row in rows if row["split"] == split and row["category"] == category
        ]) for category in CATEGORY_MINIMUMS} for split in SPLITS},
        diagnostics=diagnostic_summary(rows))
    return arm


def review_records(runs):
    for number, arm in enumerate(runs, 1):
        for row in arm["cases"]:
            envelope = row["prompt_data"] or {"history": [], "evidence": []}
            passages = {item["id"]: item for item in envelope["evidence"]}
            for index, claim in enumerate(row["claim_attribution"], 1):
                yield {
                    "run": number, "case_id": row["id"], "claim_index": index, "question": row["question"],
                    "history": envelope["history"], "claim": claim["text"],
                    "assigned_passages": [
                        {**passages[ref["id"]], "chunk_id": ref["chunk_id"]}
                        for ref in claim["references"] if ref["valid"]
                    ],
                }


def totals(attempts):
    usage = [attempt.get("usage") for attempt in attempts]
    return {
        "requests": len(attempts), "reserved_tokens": sum(attempt["reserved_tokens"] for attempt in attempts),
        "usage_reported_attempts": sum(isinstance(item, dict) for item in usage),
        **{key: sum(item[key] for item in usage if isinstance(item, dict) and type(item.get(key)) is int)
           for key in ("prompt_tokens", "completion_tokens", "total_tokens")},
    }


def persist(out, scorecard):
    atomic_write(out / "scorecards.json", (json.dumps(scorecard, indent=2, allow_nan=False) + "\n").encode())
    atomic_write(out / "claim-review.jsonl", "".join(
        json.dumps(row, allow_nan=False) + "\n" for row in review_records(scorecard["runs"])
    ).encode())


PAIR_KEYS = ("ranked", "candidates", "routed_filenames", "vector_queries_sha256", "condensation", "answer_prompt_sha256")


def verified_seed(original, control, traces, provenance):
    saved = original["fixture_control"]
    require(control["engine"] == saved["engine"] and control["isolation_probes"] == saved["isolation_probes"],
            "Atlas engine or control probes changed")
    require([{key: value for key, value in row.items() if key != "latency_ms"} for row in control["cases"]]
            == [{key: value for key, value in row.items() if key != "latency_ms"} for row in saved["cases"]],
            "Saved fixture control no longer matches the full paired replay")
    modified = {"backend/tests/evals/hosted_generation.py", "backend/tests/evals/m09v.py"}
    require(original["provenance"]["commit"] == provenance["commit"] and all(
        provenance["source_files"].get(name) == sha
        for name, sha in original["provenance"]["source_files"].items() if name not in modified
    ), "Previously evaluated application or fixture source changed")
    require(original["protocol"] == {
        "endpoint": ENDPOINT, "model": MODEL, "max_requests": MAX_REQUESTS, "max_tokens": MAX_TOKENS,
        "interval_seconds": 2.0, "embeddings": FixtureEmbedding.model_id,
        "condensation": ProtocolFixture().model_id, "semantic_judge": None,
    } and original["answer_instructions_sha256"] == INSTRUCTIONS_SHA256,
            "Original model or prompt configuration changed")

    seed = original["runs"][0]
    rows, attempts = seed["cases"], original["attempts"]
    cases = list(traces)
    require([row["id"] for row in rows] == cases[:8] and cases[8] == seed["failure"]["case_id"] == "num-03",
            "Original case coverage changed")
    for row in [*rows, {**seed["failure"], "id": seed["failure"]["case_id"]}]:
        require(all(row[key] == traces[row["id"]].snapshot()[key] for key in PAIR_KEYS),
                "Original hosted case differs from its paired control")
    ordered_attempts = [item for row in rows for item in row["attempts"]] + seed["failure"]["attempts"]
    require(ordered_attempts == attempts and [item["request"] for item in attempts] == list(range(1, 11))
            and sum(item["reserved_tokens"] for item in attempts) == original["usage"]["token_allowance_consumed"]
            and all(row["provider_completion"]["model"] == MODEL for row in rows),
            "Original model identity or cumulative attempt budget changed")
    return rows, attempts


def replay_case(corpus, traces):
    cases = {case["id"]: case for case in corpus["cases"]}

    def replay(row, attempts, raw):
        trace = traces[row["id"]]
        evidence = {}
        for index, source in enumerate(trace.rows, 1):
            evidence_id = f"C{index}"
            evidence[evidence_id] = Evidence.from_row(evidence_id, source, SCOPE)
        result = validate_completion(sdk_completion(raw), evidence)
        return case_record(cases[row["id"]], corpus["evidence"], trace, result, row["latency_ms"],
                           label_attempts(attempts, result), raw)

    return replay


def stop_details(arm, checkpoint):
    if arm["isolation_failures"]:
        return {"reason": "Isolation probes or case failed", "resume_allowed": False}
    failure = arm["failure"]
    last = checkpoint.attempts[-1] if checkpoint.attempts else None
    record = last["record"] if last and last["case_id"] == failure["case_id"] else {}
    reason = failure["reason"]
    resume_allowed = (reason in {"transport_failure", "Stopped after two consecutive failures",
                                  "Run deadline reached", "TimeoutError"} or
                      reason == "http_failure" and record.get("retryable", False))
    return {"reason": reason, "case_id": failure["case_id"], "run": checkpoint.run_number,
            "resume_allowed": resume_allowed}


def study_scorecard(base, corpus, checkpoint, original, stop, probes):
    original_attempts = original["attempts"]
    attempts = original_attempts + [entry["record"] for entry in checkpoint.attempts]
    arms = []
    for number, saved in enumerate(checkpoint.runs, 1):
        finalized = saved["isolation_probes"] is not None
        arm = summarize_arm(corpus, saved["cases"], saved["isolation_probes"] or probes.get(number, []),
                            base["fixture_control"]["engine"], None, finalized=finalized, metrics=finalized)
        items = (original_attempts if number == 1 else []) + [
            entry["record"] for entry in checkpoint.attempts if entry["run"] == number
        ]
        arm["usage"] = totals(items)
        durations = [item["latency_ms"] for item in items if "latency_ms" in item]
        arm["latency"]["provider_attempts"] = timing(durations) if durations else None
        arms.append(arm)
    return {
        **base, "execution": "complete" if all(arm["complete"] for arm in arms) else "incomplete",
        "stop_reason": stop, "runs": arms, "segments": [
            {**segment, "model": MODEL, "transport": transport_config()} for segment in checkpoint.segments
        ],
        "original_segment": {"scorecards_sha256": PROTECTED[ORIGINAL_PATH], "usage": original["usage"],
                             "provenance_utc": original["provenance"]["started_utc"],
                             "model": MODEL, "transport": {"interval_seconds": 2, "connect_timeout_seconds": 8,
                                                           "read_timeout_seconds": 20, "attempt_timeout_seconds": 25},
                             "attempt_timestamps_available": False, "stop": original["stop_reason"]},
        "resumed_attempts": [{key: value for key, value in entry.items() if key != "completion"}
                             for entry in checkpoint.attempts],
        "attempts": attempts, "usage": {**totals(attempts),
                                       "token_allowance_consumed": checkpoint.budget().token_allowance_consumed},
        "checkpoint_sha256": digest(checkpoint.path.read_bytes()), "frozen_sha256_after": verify_artifacts(),
    }


async def run(out, *, live=False, resume=False):
    require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1", "Disable dotenv before running M-09V")
    require(live == resume, "Live generation requires the explicit --live --resume flags")
    existed = out.exists()
    require(not existed or resume and (out / "checkpoint.json").is_file(),
            "Output directory already exists without a resumable checkpoint")
    out.mkdir(parents=True, exist_ok=existed)
    with checkpoint_lock(out):
        return await run_locked(out, live)


async def run_locked(out, live):
    artifacts = verify_artifacts()
    if live:
        require(None not in artifacts.values(), "Restore the original patch exports before resuming")
    corpus, boundary = frozen_corpus(), SyntheticBoundary()
    control, traces = await evaluate_arm(corpus, boundary)
    r1 = json.loads((ROOT / R1_PATH).read_bytes())
    frozen = r1["engines"]["atlas"]["v2"]
    require(control["complete"] and not control["isolation_failures"], "Fixture control incomplete or isolated incorrectly")
    require(control["summary"] == frozen["summary"] and control["diagnostics"] == frozen["diagnostics"]["all"]
            and control["isolation_probes"] == frozen["isolation_probes"],
            "Fixture control differs from saved R1 results")
    require([{key: row[key] for key in ("id", "abstention_reason", "claim_attribution")} for row in control["cases"]]
            == frozen["case_attribution"], "Fixture claim mappings differ from saved R1 results")

    original = json.loads((ROOT / ORIGINAL_PATH).read_bytes())
    provenance = source_metadata()
    seed_rows, seed_attempts = verified_seed(original, control, traces, provenance)
    replay = replay_case(corpus, traces)
    require(all(row == replay(row, row["attempts"], row["provider_completion"]) for row in seed_rows),
            "Original hosted answers disagree with the production validator")
    base = {
        "schema": "cyphr-m09v-generation-only-r1", "provenance": provenance, "frozen_sha256": artifacts,
        "dataset": {"version": corpus["version"], "sha256": CORPUS_SHA256}, "answer_instructions_sha256": INSTRUCTIONS_SHA256,
        "protocol": {"endpoint": ENDPOINT, "model": MODEL, "max_requests": MAX_REQUESTS, "max_tokens": MAX_TOKENS,
                     "embeddings": FixtureEmbedding.model_id, "condensation": ProtocolFixture().model_id,
                     "transport": transport_config(), "semantic_judge": None},
        "frozen_r1_failures": {mode: r1["engines"][mode]["v2"]["frozen_gate_diagnostics"] for mode in ("offline", "atlas")},
        "frozen_r1_target_failures": frozen["target_failures"],
        "legacy_metrics_comparability": "Descriptive paired metrics; generation differs and the frozen comparator is unchanged.",
        "fixture_control": control, "runs": [], "execution": "control_only", "stop_reason": None,
    }
    if not live:
        persist(out, base)
        return 0

    binding = {key: base[key] for key in ("protocol", "dataset", "answer_instructions_sha256", "frozen_sha256")}
    binding.update(source_sha256=provenance["source_sha256"], commit=provenance["commit"], engine=control["engine"],
                   isolation_probes=control["isolation_probes"], case_order=list(traces), cases={
                       case_id: {"prompt_sha256": digest(trace.payload), "reserved_tokens": payload_reservation(trace.payload)}
                       for case_id, trace in traces.items()
                   })
    checkpoint = Checkpoint(out / "checkpoint.json", binding, seed_rows, seed_attempts, replay)
    await checkpoint.begin()
    stop, probes = {"reason": "complete", "resume_allowed": False}, {}
    try:
        async with hosted_http() as http:
            hosted = HostedCompletion(http, boundary, checkpoint.budget(), checkpoint)
            deadline = asyncio.get_running_loop().time() + 30 * 60
            while checkpoint.runs[1]["isolation_probes"] is None:
                number = checkpoint.run_number
                arm, _ = await evaluate_arm(
                    corpus, boundary, hosted=hosted, controls=traces, deadline=deadline, journal=checkpoint,
                )
                probes[number] = arm["isolation_probes"]
                if not arm["complete"] or arm["isolation_failures"]:
                    stop = stop_details(arm, checkpoint)
                    break
    except BaseException as exc:
        stop = {"reason": type(exc).__name__, "resume_allowed": isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError))}
        raise
    finally:
        # Keep unresolved network reservations recoverable as in-flight attempts.
        if checkpoint.attempts and checkpoint.attempts[-1]["record"]["outcome"] == "in_flight":
            checkpoint.attempts[-1]["record"].update(outcome="interrupted_in_flight", ended_utc=utc_now())
        checkpoint.finish(stop)
        scorecard = study_scorecard(base, corpus, checkpoint, original, stop, probes)
        persist(out, scorecard)

    print(f"M-09V R1 {scorecard['execution']}: {scorecard['usage']['requests']} cumulative requests; "
          f"case counts {[arm['completed_cases'] for arm in scorecard['runs']]}")
    return int(scorecard["execution"] != "complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New local output directory.")
    parser.add_argument("--live", action="store_true", help="Allow the single FreeLLM HTTPS endpoint.")
    parser.add_argument("--resume", action="store_true", help="Continue the original or existing local checkpoint.")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.out, live=args.live, resume=args.resume)))


if __name__ == "__main__":
    main()

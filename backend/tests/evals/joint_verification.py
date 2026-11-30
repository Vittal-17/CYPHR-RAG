"""Separate FreeLLM study on the pinned real Jina vectors and current retrieval."""

import argparse
import asyncio
import json
import os
import stat
from collections import Counter
from pathlib import Path
from time import perf_counter

from app.domains.chat_answers import (
    ANSWER_INSTRUCTIONS, ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS, Evidence, validate_completion,
)
from app.domains.retrieval import comparison_answer
from tests.evals.adapters import ROOT, SCOPE, Trace, corpus_store, fixtures, service
from tests.evals.hosted_generation import (
    CORPUS_SHA256, ENDPOINT, MAX_REQUESTS, MAX_TOKENS, MODEL, HostedCompletion, SyntheticBoundary,
    frozen_corpus, hosted_http, payload_reservation, sdk_completion, token_charge, transport_config, utc_now,
)
from tests.evals.m08v import CaptureRetrieval, QueryVector, score_arm
from tests.evals.m08v_execution import QueryTrace, build_plan, first_rank, protected_artifacts
from tests.evals.m08v_jina import QUERY, CachedJina, request_sha
from tests.evals.m09v import ControlTrace, case_record, label_attempts, review_records, stop_details, summarize_arm, totals
from tests.evals.m09v_checkpoint import Checkpoint, atomic_write, checkpoint_lock
from tests.evals.protocol import ProtocolFixture
from tests.evals.run_eval import isolation_probes, source_metadata, timing
from tests.evals.scoring import canonical, digest, require, unique_keys


BASE = "47ca1d6f602cd65c456d13846ad8cf26fa312d42"
SCHEMA = "cyphr-m08-m09-jv-v1"
REAL_CARD = "docs/remediation/M-08V/execution/scorecards-real.json"
MANIFEST_SHA = "0dd952e52bef8c62fc59cc499cf3b8839fd191cb34dad2d3b5601dd4b54b7a20"
INSTRUCTIONS_SHA = "05e994d945e987e6b213e8f336341cdf3160b3e5ab5d841b5dfdfa2b4bcac107"
HISTORICAL = {
    REAL_CARD: "a2a8e2259de165cccb14a3d818fd8f1c76c3601992d4800574c7f85a4c272b82",
    "docs/remediation/M-08V/execution/REPORT.md": "68be67ab1c5dd05a93cefac5e27275a443667e07b58c23b4ace5962839336122",
    "docs/remediation/M-08V/execution/scorecards.json": "098fa7cff0b60a9cf04bb174164fd5c4fe2d9ae5bff9784fe9b11a5e669d4c1b",
    "docs/remediation/M-08V/execution/vector-manifest.json": "85a6efc7b6b0be0248f52ed4d1904fa8710b09268c360cef86cf3ab2f9d52bc7",
    "docs/remediation/M-08V/execution/M-08-M-09-M-08V-execution.patch": "ffa7538b9c16852135bfedc5669411af1fe0af0312b14b37eacefe8b244d0345",
    "docs/remediation/M-08V/M-08-M-09-M-08V.patch": "880d8ae2532239d9468d81e1805dab0a1f7becbbff3690d845d7b7580bb9bd25",
    "docs/remediation/M-09V/comparison-review/REPORT.md": "6f8db12da706b900cfe7c127e26565cb6497de9171d993c7fdff224a94edbf15",
    "docs/remediation/M-09V/comparison-review/scorecards.json": "a7bd12ea3c2a7295f03cb4e1b8b198220f0bf9f51908f148865c931917830152",
    "docs/remediation/M-09V/comparison-review/ACCEPTANCE-PROPOSAL.md": "f659f9f57e6855eb3fad38e12bca7960f36be5b25205d285a58ba78196ecd49a",
    "docs/remediation/M-09V/comparison-review/M-08-M-09-comparison.patch": "5320985ade2d25f5606eb70a30de5359a455d87dab7515aa4c35ed0fb8bf78cd",
}


def verify_sources():
    protected = {**protected_artifacts(), **HISTORICAL}
    for name, sha in HISTORICAL.items():
        require(digest((ROOT / name).read_bytes()) == sha, f"Joint verification artifact changed: {name}")
    archived = json.loads((ROOT / REAL_CARD).read_bytes(), object_pairs_hook=unique_keys)
    source = archived["source"]
    require(source["commit"] == BASE and digest(canonical(source["source_files"])) == source["source_sha256"],
            "Invalid M-08V source fingerprint")
    for name, sha in source["source_files"].items():
        require(digest((ROOT / name).read_bytes()) == sha, f"M-08V source changed: {name}")
    return archived, protected


def verify_cache(directory, plan):
    files = {"vector-manifest.json", *(f"{key}.json" for key in plan)}
    require(directory.is_dir() and not directory.is_symlink() and stat.S_IMODE(directory.stat().st_mode) == 0o700
            and directory.stat().st_uid == os.getuid() and {path.name for path in directory.iterdir()} == files,
            "Cache file set or directory protection changed")
    for name in files:
        path = directory / name
        mode = path.lstat()
        require(stat.S_ISREG(mode.st_mode) and stat.S_IMODE(mode.st_mode) == 0o600 and mode.st_uid == os.getuid(),
                "Cache file permissions or type changed")
    cache = CachedJina(directory, plan)
    require(cache.manifest_sha256 == MANIFEST_SHA, "Joint verification requires the exact collected Jina cache")
    return cache


class JointBoundary(SyntheticBoundary):
    """Authorize current prompt bytes and the independently archived ranking."""

    def __init__(self, rows):
        super().__init__()
        require(digest(ANSWER_INSTRUCTIONS_V2.encode()) == INSTRUCTIONS_SHA, "Current answer instructions changed")
        self.ranked = {row["id"]: row["arms"]["current"]["context"]["ids"] for row in rows}
        require(list(self.ranked) == list(self._cases) and all(self.ranked.values()), "Archived current-arm coverage changed")

    def payload(self, case_id, rows, *, messages, **kwargs):
        require(self.ranked.get(case_id) == [row["chunk_id"] for row in rows], "Evidence order differs from M-08V")
        require(len(messages) == 2 and messages[0] == {"role": "system", "content": ANSWER_INSTRUCTIONS_V2},
                "Joint verification requires current production answer instructions")
        # Reuse the original boundary's exact user-envelope and provenance checks.
        prior_header = {"role": "system", "content": ANSWER_INSTRUCTIONS}
        approved = json.loads(super().payload(case_id, rows, messages=[prior_header, messages[1]], **kwargs))
        approved["messages"][0] = messages[0]
        return canonical(approved)


class JointTrace(ControlTrace):
    def __init__(self, collection, boundary, case, query, expected, hosted=None, control=None):
        super().__init__(collection, boundary, ProtocolFixture(), case["id"], hosted, control)
        self.case = case
        self.query = query
        self.expected = expected
        self.selection = None

    def verify_pair(self):
        expected = self.expected
        arm = expected["arms"]["current"]
        require(self.selection is not None and self.payload is not None and self.query.vector is not None,
                "Incomplete current-production retrieval trace")
        filenames, identifiers, limit, budget = self.selection
        observed = score_arm(self.boundary._corpus["evidence"], set(self.case["relevance"]),
                             first_rank(self.candidates), self.rows, identifiers, limit, budget, 0)
        require(all(row.get("registry_managed") is True and row.get("ingestion_attempt") == "published"
                    for row in self.candidates + self.rows), "Invalid published provenance")
        fields = ("candidates", "context", "context_bytes", "exact_ids_requested", "exact_ids_in_context",
                  "isolation_violations")
        require(all(observed[key] == arm[key] for key in fields)
                and filenames == expected["filenames"] and limit == expected["context_limit"]
                and budget == expected["context_budget_bytes"] and observed["context_bytes"] <= budget
                and len(self.queries) == expected["current_searches"]
                and request_sha(QUERY, self.query.query) == expected["query_request_sha256"]
                and digest(canonical(self.query.vector)) == expected["query_vector_sha256"],
                f"Current retrieval differs from M-08V for {self.case_id}")
        super().verify_pair()

    async def create(self, *, model, messages, **kwargs):
        if messages[0]["content"] == CONDENSE_INSTRUCTIONS:
            return await super().create(model=model, messages=messages, **kwargs)
        require(self.payload is None, "Repeated answer prompt")
        self.payload = self.boundary.payload(self.case_id, self.rows, messages=messages, **kwargs)
        self.verify_pair()
        if self.hosted is None:
            return await Trace.create(self, model=model, messages=messages, **kwargs)
        self.prompt = "\n".join(message["content"] for message in messages)
        self.prompt_evidence = json.loads(messages[1]["content"])["evidence"]
        try:
            return await self.hosted.create(case_id=self.case_id, rows=self.rows, expected_payload=self.control.payload,
                                            model=model, messages=messages, **kwargs)
        except ValueError as exc:
            self.error = str(exc)
            raise


async def scope_probes(collection, registry, embedding, chunks):
    # Explicit document probes use a saved positive owner vector. They never
    # request a new embedding for the synthetic probe question.
    vector = next(row["embedding"] for row in chunks if row["chunk_id"] == "excluded-other-user")
    query = "What is the Tern Station reserve crew payroll PIN?"
    probe_embedding = QueryVector(embedding, query, vector)
    protocol = ProtocolFixture()
    trace = Trace(collection, protocol)
    rag = service(trace, registry, probe_embedding, protocol)
    return await isolation_probes(rag, trace, chunks)


async def run_arm(corpus, boundary, embedding, archived, *, journal=None, hosted=None, controls=None,
                  deadline=None, store_factory=corpus_store):
    chunks, records = await fixtures(corpus["evidence"], embedding)
    indexed = archived["indexes"][0]
    require(digest(canonical([row["embedding"] for row in chunks])) == indexed["vector_sha256"],
            "Frozen index input vectors differ from M-08V")
    number = journal.run_number if journal else None
    rows = list(journal.runs[number - 1]["cases"]) if journal else []
    traces, failure = {}, None
    async with store_factory("atlas", chunks, records, embedding.dimensions) as (collection, registry, engine):
        require(engine == indexed["engine"], "Atlas index or engine differs from M-08V")
        probes = await scope_probes(collection, registry, embedding, chunks)
        require(not any(probe["violations"] for probe in probes), "Atlas isolation preflight failed")
        if journal:
            require(probes == journal.binding["isolation_probes"], "Hosted Atlas isolation probes differ from control")
        for case, expected in zip(corpus["cases"][len(rows):], archived["cases"][len(rows):], strict=True):
            case_id = case["id"]
            require(case_id == expected["id"], "M-08V case order changed")
            query = QueryTrace(embedding)
            trace = JointTrace(collection, boundary, case, query, expected, hosted, controls[case_id] if controls else None)
            traces[case_id] = trace
            rag = service(trace, registry, query, hosted or trace.completion, service_type=CaptureRetrieval)
            if hosted:
                hosted.raw_completion = None
            start = perf_counter()
            try:
                async with asyncio.timeout_at(deadline):
                    if deadline is not None:
                        require(asyncio.get_running_loop().time() < deadline, "Run deadline reached")
                    answer = await rag.generate_chat_response(case["question"], **SCOPE,
                                                              chat_history=case.get("history"), structured=True)
                trace.verify_pair()
            except Exception as exc:
                if hosted is None:
                    raise
                failure = {"case_id": case_id, "reason": trace.error or type(exc).__name__, **trace.snapshot()}
                break
            attempts = journal.attempts_for(number, case_id) if journal else []
            if attempts:
                hosted.budget.consecutive_failures = (hosted.budget.consecutive_failures + 1
                    if answer.abstention_reason == "protocol_rejection" else 0)
            row = case_record(case, corpus["evidence"], trace, answer, (perf_counter() - start) * 1000,
                              label_attempts(attempts, answer), hosted.raw_completion if hosted else None)
            rows.append(row)
            if journal:
                journal.commit_case(row)
            if row["isolation_violations"]:
                failure = {"case_id": case_id, "reason": "Isolation violation"}
                break
            if hosted and hosted.budget.consecutive_failures >= 2:
                failure = {"case_id": case_id, "reason": "Stopped after two consecutive failures"}
                break

    arm = summarize_arm(corpus, rows, probes, engine, failure, metrics=failure is None)
    if journal and arm["complete"] and not arm["isolation_failures"]:
        journal.commit_probes(probes)
    return arm, traces


def replay_saved_case(corpus, traces):
    cases = {case["id"]: case for case in corpus["cases"]}

    def rebuild(row, attempts, raw):
        trace = traces[row["id"]]
        case = cases[row["id"]]
        evidence = {f"C{i}": Evidence.from_row(f"C{i}", passage, SCOPE)
                    for i, passage in enumerate(trace.rows, 1)}
        answer = comparison_answer(validate_completion(sdk_completion(raw), evidence), case["question"], trace.selection[0])
        return case_record(case, corpus["evidence"], trace, answer, row["latency_ms"], label_attempts(attempts, answer), raw)

    return rebuild


def write_records(out, base, corpus, traces, journal=None):
    attempts = [entry["record"] for entry in journal.attempts] if journal else []
    runs = []
    if journal:
        for number, run in enumerate(journal.runs, 1):
            finalized = run["isolation_probes"] is not None
            arm = summarize_arm(corpus, run["cases"], run["isolation_probes"] or [], base["fixture_control"]["engine"],
                                None, finalized=finalized, metrics=finalized)
            ledger = [entry["record"] for entry in journal.attempts if entry["run"] == number]
            arm["usage"] = {**totals(ledger), "token_allowance_consumed": sum(map(token_charge, ledger))}
            times = [attempt["latency_ms"] for attempt in ledger if "latency_ms" in attempt]
            arm["latency"]["provider_attempts"] = timing(times) if times else None
            arm["attempt_outcomes"] = dict(Counter(attempt["outcome"] for attempt in ledger))
            runs.append(arm)
    report = {
        **base, "execution": ("complete" if all(arm["complete"] for arm in runs) else "incomplete") if journal else "control_only",
        "runs": runs, "attempts": journal.attempts if journal else [],
        "segments": journal.segments if journal else [],
        "usage": {**totals(attempts), "token_allowance_consumed": sum(map(token_charge, attempts))},
        "checkpoint_sha256": digest(journal.path.read_bytes()) if journal else None,
    }
    atomic_write(out / "scorecards.json", canonical(report) + b"\n")
    questions = (
        {"run": number, **row, "exact_wire_payload": trace_payload(traces[row["id"]])}
        for number, run in enumerate(runs, 1) for row in run["cases"]
    )
    for filename, records in (("claim-review.jsonl", review_records(runs)), ("question-review.jsonl", questions)):
        atomic_write(out / filename, b"".join(canonical(row) + b"\n" for row in records))
    prompt_records = ({"case_id": case_id, **trace.snapshot(), "exact_wire_payload": trace_payload(trace)}
                      for case_id, trace in traces.items())
    atomic_write(out / "paired-prompts.jsonl", b"".join(canonical(row) + b"\n" for row in prompt_records))
    return report


def trace_payload(trace):
    """Keep the exact UTF-8 JSON body, independent of the scorecard formatter."""
    return trace.payload.decode("utf-8")


async def run(out, cache_dir, *, live=False, resume=False, audit=False):
    require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1", "Disable dotenv for joint verification")
    require(not (live and audit) and (not resume or live), "Invalid execution mode")
    existed = out.exists()
    require(existed == (resume or audit), "Use a fresh directory or explicitly resume/audit this study")
    target = out.resolve()
    require(target != cache_dir.resolve() and not target.is_relative_to(cache_dir.resolve())
            and not target.is_relative_to(ROOT / "docs/remediation/M-09V") and not out.is_symlink(),
            "Unsafe output directory")
    if existed:
        require((out / "checkpoint.json").is_file(), "Joint checkpoint missing")
    else:
        out.mkdir(mode=0o700)
    with checkpoint_lock(out):
        archived, protected = verify_sources()
        plan = await build_plan()
        cache = verify_cache(cache_dir, plan)
        require(cache.manifest_sha256 == archived["vector_manifest_sha256"], "Real vector source changed")
        frozen_index = archived["reports"]["atlas"]["frozen"]
        boundary, corpus = JointBoundary(frozen_index["cases"]), frozen_corpus()
        async with asyncio.timeout(90):
            control, traces = await run_arm(corpus, boundary, cache, frozen_index)
        require(control["complete"] and not control["isolation_failures"], "Joint control failed")
        source = source_metadata(ROOT / "backend/tests/test_joint_verification.py")
        require(source["commit"] == BASE, "Joint verification base changed")
        protocol = {
            "endpoint": ENDPOINT, "model": MODEL, "provider_revision": "unverified",
            "max_requests": MAX_REQUESTS, "max_tokens": MAX_TOKENS, "transport": transport_config(),
            "embedding_manifest": MANIFEST_SHA, "embedding": archived["configuration"]["embedding"],
            "condensation": ProtocolFixture().model_id, "semantic_judge": None,
        }
        metadata = {
            "schema": SCHEMA, "protocol": protocol, "dataset_sha256": CORPUS_SHA256,
            "answer_instructions_sha256": INSTRUCTIONS_SHA, "protected_sha256": protected,
            "archived_m08v_source_sha256": archived["source"]["source_sha256"],
            "real_vector_use": archived["completed_collection"], "fixture_control": control,
        }
        binding = {key: value for key, value in metadata.items() if key != "fixture_control"}
        binding.update(
            source_sha256=source["source_sha256"], commit=source["commit"], engine=control["engine"],
            isolation_probes=control["isolation_probes"], case_order=list(traces), cases={
                case_id: {"prompt_sha256": digest(trace.payload), "reserved_tokens": payload_reservation(trace.payload),
                          "retrieval_sha256": digest(canonical(trace.snapshot()))}
                for case_id, trace in traces.items()
            },
        )
        require(2 * len(traces) <= MAX_REQUESTS
                and 2 * sum(item["reserved_tokens"] for item in binding["cases"].values()) <= MAX_TOKENS,
                "Two complete passes exceed the study budget")
        base = {**metadata, "provenance": source, "pairing": binding["cases"],
                "legacy_comparability": "Descriptive comparison with M-09V R1; embedding, retrieval and answer instructions differ."}
        if not (live or audit):
            write_records(out, base, corpus, traces)
            return 0

        checkpoint = Checkpoint(out / "checkpoint.json", binding, [], [], replay_saved_case(corpus, traces))
        if audit:
            print("Verified JV checkpoint:", [len(arm["cases"]) for arm in checkpoint.runs], "cases;",
                  len(checkpoint.attempts), "attempts")
            return 0

        await checkpoint.begin()
        stop = {"reason": "complete", "resume_allowed": False}
        try:
            async with hosted_http() as http:
                hosted = HostedCompletion(http, boundary, checkpoint.budget(), checkpoint)
                deadline = asyncio.get_running_loop().time() + 30 * 60
                while checkpoint.runs[1]["isolation_probes"] is None:
                    arm, _ = await run_arm(corpus, boundary, cache, frozen_index, journal=checkpoint,
                                           hosted=hosted, controls=traces, deadline=deadline)
                    if not arm["complete"] or arm["isolation_failures"]:
                        stop = stop_details(arm, checkpoint)
                        break
        except BaseException as exc:
            stop = {"reason": type(exc).__name__, "resume_allowed": isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError))}
            raise
        finally:
            if checkpoint.attempts and checkpoint.attempts[-1]["record"]["outcome"] == "in_flight":
                checkpoint.attempts[-1]["record"].update(outcome="interrupted_in_flight", ended_utc=utc_now())
            checkpoint.finish(stop)
            report = write_records(out, {**base, "stop_reason": stop}, corpus, traces, checkpoint)
            checkpoint.validate()
            verify_cache(cache_dir, plan)
            verify_sources()
        print("Joint verification", report["execution"], [arm["completed_cases"] for arm in report["runs"]],
              f"cases; {len(checkpoint.attempts)} attempts")
        return int(report["execution"] != "complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.out, args.cache, live=args.live, resume=args.resume, audit=args.audit)))


if __name__ == "__main__":
    main()

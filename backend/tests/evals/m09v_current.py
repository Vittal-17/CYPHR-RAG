"""Current-branch actual-model baseline on the frozen M-09V protocol.

Measures the runtime the product serves: the production retrieval service with
its comparison coverage gate on, the V2 answer instructions and the production
isolation probes, all through the additive adapter in ``m09v_production.py``.
The archived study stays in its historical lane: ``tests/evals/m09v.py``,
``docs/remediation/M-09V/`` and every frozen artifact keep their source seals,
and the frozen comparator is unchanged.

Only this diagnostic drops the historical requirement that the control equal the
saved R1 results. R1 was measured with the comparison gate off, so requiring
equality would measure the retired runtime. The control gate here is instead a
fresh production control: the run must complete, keep isolation intact, produce
the two required conflict-02 evidence positions, and reproduce itself exactly on
a second control pass. The gate-off run is still executed and the exact frame
difference between the two runtimes is recorded.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from tests.evals.adapters import ROOT, FixtureEmbedding
from tests.evals.evidence_store import EVIDENCE, campaign_id, publish
from tests.evals.hosted_generation import (
    CORPUS_SHA256, ENDPOINT, MAX_REQUESTS, MAX_TOKENS, MODEL,
    HostedCompletion, SyntheticBoundary, configure_campaign, frozen_corpus, hosted_http, payload_reservation,
    transport_config, utc_now,
)
from tests.evals.m09v import (
    R1_PATH, evaluate_arm as historical_arm, persist, replay_case, stop_details, summarize_arm, totals, verify_artifacts,
)
from tests.evals.m09v_checkpoint import Checkpoint, checkpoint_lock
from tests.evals.m09v_production import (
    ProductionBoundary, campaign_limits, dispatch_order, evaluate_arm as production_arm, frame_difference, reservation,
    runtime_identity,
)
from tests.evals.protocol import ProtocolFixture
from tests.evals.run_eval import source_metadata, timing
from tests.evals.scoring import digest, require


SCHEMA = "cyphr-m09v-current-baseline-v2"
RUN_DEADLINE_SECONDS = 30 * 60
ARMS = 2
AUTHORIZED_REQUESTS = 118
AUTHORIZED_RESERVED_TOKENS = 675_864
RUNS = EVIDENCE / ".runs"
# The conflict-02 question requires both passages; a runtime that serves only
# one of them cannot answer it, whatever the model does.
REQUIRED_EVIDENCE = {"conflict-02": ("policy2", "station2")}
CONTROL_KEYS = ("id", "ranked", "candidates", "routed_filenames", "answer_prompt_sha256", "state",
                "abstention_reason", "prompt_data", "citations", "claim_attribution", "isolation_violations")


def control_frames(arm):
    return [{key: row.get(key) for key in CONTROL_KEYS} for row in arm["cases"]]


def required_evidence(arm, corpus):
    """Both required conflict-02 passages, in the ranking and in the prompt."""
    prompted = set()
    frames = {}
    for case_id, passages in REQUIRED_EVIDENCE.items():
        row = next((item for item in arm["cases"] if item["id"] == case_id), None)
        require(row is not None, f"{case_id} is missing from the production control")
        ranked = list(row.get("ranked") or [])
        prompted = {(entry["filename"], entry.get("page_start"), entry["text"])
                    for entry in (row.get("prompt_data") or {}).get("evidence") or []}
        served = []
        for passage in passages:
            passage_row = corpus["evidence"][passage]
            if (passage_row["filename"], passage_row["page"], passage_row["text"]) in prompted:
                served.append(passage)
        frames[case_id] = {"required": list(passages), "ranked": ranked, "prompt_passages": served,
                           "ranked_complete": all(doc in ranked for doc in passages),
                           "prompt_complete": served == list(passages)}
        require(frames[case_id]["ranked_complete"],
                f"{case_id} production ranking omits required evidence: {passages}")
        require(frames[case_id]["prompt_complete"],
                f"{case_id} production prompt omits required evidence: {passages}")
    return frames


def verified_control(control, replay, corpus):
    """The current diagnostic's control gate: production, isolated, reproducible."""
    require(control["complete"] and not control["isolation_failures"],
            "Production fixture control incomplete or isolated incorrectly")
    require(not replay["isolation_failures"], "Reproduced production control isolated incorrectly")
    require(control_frames(control) == control_frames(replay), "Production control is not reproducible")
    require(control["isolation_probes"] == replay["isolation_probes"], "Production isolation probes are not reproducible")
    require(control["summary"] == replay["summary"] and control["diagnostics"] == replay["diagnostics"],
            "Production control metrics are not reproducible")
    return required_evidence(control, corpus)


async def run_locked(out, live, campaign, store, arms=ARMS):
    artifacts = verify_artifacts()
    if live:
        require(None not in artifacts.values(), "Restore the original patch exports before resuming")
    identity = runtime_identity()
    corpus, boundary = frozen_corpus(), ProductionBoundary()
    control, traces = await production_arm(corpus, boundary, store=store)
    replay, _ = await production_arm(corpus, boundary, store=store)
    evidence = verified_control(control, replay, corpus)

    # The retired runtime is still measured, so the difference between the two
    # evaluation arms is recorded exactly rather than asserted away.
    gate_off, _ = await historical_arm(corpus, SyntheticBoundary())
    difference = frame_difference(gate_off, control)

    dispatch = dispatch_order(traces)
    reserved = reservation(traces)
    no_dispatch = {row["id"]: {"state": row["state"], "abstention_reason": row["abstention_reason"]}
                   for row in control["cases"] if not row["dispatched"]}
    authorized = arms * reserved["requests"] <= AUTHORIZED_REQUESTS and \
        arms * reserved["reserved_tokens"] <= AUTHORIZED_RESERVED_TOKENS
    caps = campaign_limits(reserved, arms)
    if live:
        require(authorized, f"Exact reservation {arms * reserved['requests']} requests / "
                            f"{arms * reserved['reserved_tokens']} tokens exceeds the authorized bound "
                            f"{AUTHORIZED_REQUESTS} / {AUTHORIZED_RESERVED_TOKENS}")
        require(caps["max_requests"] <= MAX_REQUESTS and caps["max_tokens"] <= MAX_TOKENS,
                "Exact reservation exceeds the frozen campaign caps")
        configure_campaign(max_requests=caps["max_requests"], max_tokens=caps["max_tokens"], retry_limit=0)

    provenance = source_metadata()
    r1 = json.loads((ROOT / R1_PATH).read_bytes())
    frozen = r1["engines"]["atlas"]["v2"]
    binding = {
        "protocol": {"endpoint": ENDPOINT, "model": MODEL, "max_requests": MAX_REQUESTS, "max_tokens": MAX_TOKENS,
                     "embeddings": FixtureEmbedding.model_id, "condensation": ProtocolFixture().model_id,
                     "transport": transport_config(), "campaign_caps": caps, "semantic_judge": None,
                     "retry_limit": 0, "store": store},
        "dataset": {"version": corpus["version"], "sha256": CORPUS_SHA256},
        "runtime": identity,
        "answer_instructions_sha256": identity["answer_instructions_sha256"],
        "frozen_sha256": artifacts,
        "source_sha256": provenance["source_sha256"], "commit": provenance["commit"], "engine": control["engine"],
        "isolation_probes": control["isolation_probes"], "case_order": dispatch,
        "cases": {case_id: ({"derived": True, "requests": 1} if getattr(traces[case_id], "condensation_payloads", None)
                            else {"prompt_sha256": digest(traces[case_id].payload),
                                  "reserved_tokens": payload_reservation(traces[case_id].payload),
                                  "requests": 1})
                  for case_id in dispatch},
    }
    base = {
        "schema": SCHEMA, "provenance": provenance, "binding": binding,
        "dataset": binding["dataset"], "runtime": identity,
        "answer_instructions_sha256": identity["answer_instructions_sha256"],
        "protocol": binding["protocol"],
        "reservation": {"requests": reserved["requests"] * arms, "reserved_tokens": reserved["reserved_tokens"] * arms,
                        "per_case": reserved["per_case"], "dispatched_cases": dispatch,
                        "no_dispatch": no_dispatch, "arms": arms,
                        "authorization": {"max_requests": AUTHORIZED_REQUESTS,
                                          "max_tokens": AUTHORIZED_RESERVED_TOKENS,
                                          "within_authorization": authorized}},
        "runtime_gate": {"required_evidence": evidence, "reproducible": True},
        "runtime_difference": difference,
        "frozen_r1_failures": {mode: r1["engines"][mode]["v2"]["frozen_gate_diagnostics"] for mode in ("offline", "atlas")},
        "frozen_r1_target_failures": frozen["target_failures"],
        "frozen_r1_comparison": "Not a gate here: R1 measured the comparison gate off and this diagnostic measures it on.",
        "legacy_metrics_comparability": "Descriptive paired metrics; generation differs and the frozen comparator is unchanged.",
        "fixture_control": control, "runs": [], "execution": "control_only", "stop_reason": None,
    }
    if not live:
        persist(out, base)
        publish(out, campaign, replace=True)
        return 0

    checkpoint = Checkpoint(out / "checkpoint.json", binding, [], [], replay_case(corpus, traces))
    await checkpoint.begin()
    require(checkpoint.case_ids == dispatch, "Resumed checkpoint case order differs from the production control")
    stop, probes = {"reason": "complete", "resume_allowed": False}, {}
    try:
        async with hosted_http() as http:
            hosted = HostedCompletion(http, boundary, checkpoint.budget(), checkpoint)
            deadline = asyncio.get_running_loop().time() + RUN_DEADLINE_SECONDS
            while checkpoint.runs[arms - 1]["isolation_probes"] is None:
                number = checkpoint.run_number
                arm, _ = await production_arm(corpus, boundary, hosted=hosted, controls=traces, store=store,
                                              deadline=deadline, journal=checkpoint)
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
        scorecard = current_scorecard(base, corpus, checkpoint, stop, probes, arms)
        persist(out, scorecard)
        sealed = publish(out, campaign, replace=True)

    print(f"M-09V current baseline {scorecard['execution']}: {scorecard['usage']['requests']} cumulative requests; "
          f"case counts {[arm['completed_cases'] for arm in scorecard['runs']]}")
    print(f"sealed evidence: {sealed['durable']} ({sealed['files']} files, manifest {sealed['sha256'][:12]})")
    return int(scorecard["execution"] != "complete")


def current_scorecard(base, corpus, checkpoint, stop, probes, arms=ARMS):
    attempts = [entry["record"] for entry in checkpoint.attempts]
    arms_run = []
    for number, saved in enumerate(checkpoint.runs[:arms], 1):
        finalized = saved["isolation_probes"] is not None
        arm = summarize_arm(corpus, saved["cases"], saved["isolation_probes"] or probes.get(number, []),
                            base["fixture_control"]["engine"], None, finalized=finalized, metrics=finalized)
        items = [entry["record"] for entry in checkpoint.attempts if entry["run"] == number]
        items.extend(arm.pop("condensation_attempts", []))
        arm["usage"] = totals(items)
        durations = [item["latency_ms"] for item in items if "latency_ms" in item]
        arm["latency"]["provider_attempts"] = timing(durations) if durations else None
        arms_run.append(arm)
    return {
        **base, "execution": "complete" if all(arm["complete"] for arm in arms_run) else "incomplete",
        "stop_reason": stop, "runs": arms_run, "segments": [
            {**segment, "model": MODEL, "transport": transport_config()} for segment in checkpoint.segments
        ],
        "attempts": attempts, "usage": {**totals(attempts),
                                        "token_allowance_consumed": checkpoint.budget().token_allowance_consumed},
        "checkpoint_sha256": digest(checkpoint.path.read_bytes()), "frozen_sha256_after": verify_artifacts(),
    }


async def run(out, *, live=False, campaign=None, store="offline", arms=ARMS):
    require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1", "Disable dotenv before running M-09V")
    campaign = campaign or campaign_id("m09v-current")
    existed = out.exists()
    require(not existed or (out / "checkpoint.json").is_file(),
            "Output directory already exists without a resumable checkpoint")
    out.mkdir(parents=True, exist_ok=existed)
    with checkpoint_lock(out):
        return await run_locked(out, live, campaign, store, arms)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None,
                        help="Private run directory; defaults to docs/remediation/evidence/.runs/<campaign>.")
    parser.add_argument("--campaign", default=None, help="Durable evidence directory name.")
    parser.add_argument("--store", choices=("offline", "atlas"), default="offline",
                        help="Retrieval store; offline is the deterministic fixture, atlas is Atlas Local.")
    parser.add_argument("--live", action="store_true", help="Allow the single FreeLLM HTTPS endpoint.")
    parser.add_argument("--arms", type=int, choices=(1, 2), default=ARMS,
                        help="Independent production passes; the reservation and the authorization scale with it.")
    args = parser.parse_args()
    campaign = args.campaign or campaign_id("m09v-current")
    out = args.out or RUNS / campaign
    raise SystemExit(asyncio.run(run(out, live=args.live, campaign=campaign, store=args.store, arms=args.arms)))


if __name__ == "__main__":
    main()

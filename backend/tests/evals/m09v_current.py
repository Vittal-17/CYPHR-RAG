"""Current-branch actual-model baseline on the frozen M-09V protocol.

Reuses the original M-09V study rig unchanged: frozen synthetic corpus,
paired fixture control, production validator, checkpoint journal, budget
caps and scoring. It binds the checkpoint to this branch's provenance and
seeds the journal fresh, so the committed corrections (D-01, D-02, D-11)
are measured rather than the archived study's source. The archived study
stays in its historical lane: tests/evals/m09v.py and
docs/remediation/M-09V/ are untouched and every frozen gate above is kept.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from tests.evals.adapters import ROOT, FixtureEmbedding
from tests.evals.evidence_store import EVIDENCE, campaign_id, publish
from tests.evals.hosted_generation import (
    CORPUS_SHA256, ENDPOINT, INSTRUCTIONS_SHA256, MAX_REQUESTS, MAX_TOKENS, MODEL,
    HostedCompletion, SyntheticBoundary, configure_campaign, frozen_corpus, hosted_http,
    payload_reservation, transport_config, utc_now,
)
from tests.evals.m09v import (
    R1_PATH, evaluate_arm, persist, replay_case, stop_details, summarize_arm, totals, verify_artifacts,
)
from tests.evals.m09v_checkpoint import Checkpoint, checkpoint_lock
from tests.evals.protocol import ProtocolFixture
from tests.evals.run_eval import source_metadata, timing
from tests.evals.scoring import digest, require


SCHEMA = "cyphr-m09v-current-baseline-v1"
RUN_DEADLINE_SECONDS = 30 * 60
ARMS = 2
AUTHORIZED_REQUESTS = 108
AUTHORIZED_RESERVED_TOKENS = 570_124


def verified_control(control, r1):
    frozen = r1["engines"]["atlas"]["v2"]
    require(control["complete"] and not control["isolation_failures"], "Fixture control incomplete or isolated incorrectly")
    require(control["summary"] == frozen["summary"] and control["diagnostics"] == frozen["diagnostics"]["all"]
            and control["isolation_probes"] == frozen["isolation_probes"],
            "Fixture control differs from saved R1 results")
    require([{key: row[key] for key in ("id", "abstention_reason", "claim_attribution")} for row in control["cases"]]
            == frozen["case_attribution"], "Fixture claim mappings differ from saved R1 results")
    return frozen


async def run_locked(out, live, campaign):
    artifacts = verify_artifacts()
    if live:
        require(None not in artifacts.values(), "Restore the original patch exports before resuming")
    corpus, boundary = frozen_corpus(), SyntheticBoundary()
    control, traces = await evaluate_arm(corpus, boundary)
    r1 = json.loads((ROOT / R1_PATH).read_bytes())
    verified_control(control, r1)
    frozen = r1["engines"]["atlas"]["v2"]

    reserved = sum(payload_reservation(trace.payload) for trace in traces.values())
    require(ARMS * len(traces) <= AUTHORIZED_REQUESTS and ARMS * reserved <= AUTHORIZED_RESERVED_TOKENS,
            "Campaign reservation exceeds the authorized free-tier bound")
    caps = configure_campaign(max_requests=ARMS * len(traces), max_tokens=ARMS * reserved, retry_limit=0)

    provenance = source_metadata()
    binding = {
        "protocol": {"endpoint": ENDPOINT, "model": MODEL, "max_requests": MAX_REQUESTS, "max_tokens": MAX_TOKENS,
                     "embeddings": FixtureEmbedding.model_id, "condensation": ProtocolFixture().model_id,
                     "transport": transport_config(), "campaign_caps": caps, "semantic_judge": None},
        "dataset": {"version": corpus["version"], "sha256": CORPUS_SHA256},
        "answer_instructions_sha256": INSTRUCTIONS_SHA256, "frozen_sha256": artifacts,
        "source_sha256": provenance["source_sha256"], "commit": provenance["commit"], "engine": control["engine"],
        "isolation_probes": control["isolation_probes"], "case_order": list(traces), "cases": {
            case_id: {"prompt_sha256": digest(trace.payload), "reserved_tokens": payload_reservation(trace.payload)}
            for case_id, trace in traces.items()
        },
    }
    base = {
        "schema": SCHEMA, "provenance": provenance, "binding": binding,
        "dataset": binding["dataset"], "answer_instructions_sha256": INSTRUCTIONS_SHA256,
        "protocol": binding["protocol"],
        "frozen_r1_failures": {mode: r1["engines"][mode]["v2"]["frozen_gate_diagnostics"] for mode in ("offline", "atlas")},
        "frozen_r1_target_failures": frozen["target_failures"],
        "legacy_metrics_comparability": "Descriptive paired metrics; generation differs and the frozen comparator is unchanged.",
        "fixture_control": control, "runs": [], "execution": "control_only", "stop_reason": None,
    }
    if not live:
        persist(out, base)
        publish(out, campaign)
        return 0

    checkpoint = Checkpoint(out / "checkpoint.json", binding, [], [], replay_case(corpus, traces))
    await checkpoint.begin()
    stop, probes = {"reason": "complete", "resume_allowed": False}, {}
    try:
        async with hosted_http() as http:
            hosted = HostedCompletion(http, boundary, checkpoint.budget(), checkpoint)
            deadline = asyncio.get_running_loop().time() + RUN_DEADLINE_SECONDS
            while checkpoint.runs[1]["isolation_probes"] is None:
                number = checkpoint.run_number
                arm, _ = await evaluate_arm(corpus, boundary, hosted=hosted, controls=traces, deadline=deadline,
                                            journal=checkpoint)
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
        scorecard = current_scorecard(base, corpus, checkpoint, stop, probes)
        persist(out, scorecard)
        sealed = publish(out, campaign)

    print(f"M-09V current baseline {scorecard['execution']}: {scorecard['usage']['requests']} cumulative requests; "
          f"case counts {[arm['completed_cases'] for arm in scorecard['runs']]}")
    print(f"sealed evidence: {sealed['durable']} ({sealed['files']} files, manifest {sealed['sha256'][:12]})")
    return int(scorecard["execution"] != "complete")


def current_scorecard(base, corpus, checkpoint, stop, probes):
    attempts = [entry["record"] for entry in checkpoint.attempts]
    arms = []
    for number, saved in enumerate(checkpoint.runs, 1):
        finalized = saved["isolation_probes"] is not None
        arm = summarize_arm(corpus, saved["cases"], saved["isolation_probes"] or probes.get(number, []),
                            base["fixture_control"]["engine"], None, finalized=finalized, metrics=finalized)
        items = [entry["record"] for entry in checkpoint.attempts if entry["run"] == number]
        arm["usage"] = totals(items)
        durations = [item["latency_ms"] for item in items if "latency_ms" in item]
        arm["latency"]["provider_attempts"] = timing(durations) if durations else None
        arms.append(arm)
    return {
        **base, "execution": "complete" if all(arm["complete"] for arm in arms) else "incomplete",
        "stop_reason": stop, "runs": arms, "segments": [
            {**segment, "model": MODEL, "transport": transport_config()} for segment in checkpoint.segments
        ],
        "attempts": attempts, "usage": {**totals(attempts),
                                        "token_allowance_consumed": checkpoint.budget().token_allowance_consumed},
        "checkpoint_sha256": digest(checkpoint.path.read_bytes()), "frozen_sha256_after": verify_artifacts(),
    }


async def run(out, *, live=False, campaign=None):
    require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1", "Disable dotenv before running M-09V")
    campaign = campaign or campaign_id("m09v-current")
    existed = out.exists()
    require(not existed or (out / "checkpoint.json").is_file(),
            "Output directory already exists without a resumable checkpoint")
    out.mkdir(parents=True, exist_ok=existed)
    with checkpoint_lock(out):
        return await run_locked(out, live, campaign)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None,
                        help="Output directory; defaults to docs/remediation/evidence/<campaign>.")
    parser.add_argument("--campaign", default=None, help="Durable evidence directory name.")
    parser.add_argument("--live", action="store_true", help="Allow the single FreeLLM HTTPS endpoint.")
    args = parser.parse_args()
    campaign = args.campaign or campaign_id("m09v-current")
    out = args.out or EVIDENCE / campaign
    raise SystemExit(asyncio.run(run(out, live=args.live, campaign=campaign)))


if __name__ == "__main__":
    main()

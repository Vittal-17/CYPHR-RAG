"""Run the two fixed M-09 fixture protocols with the unchanged frozen gates."""

import argparse
import asyncio
import json
from pathlib import Path

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2
from tests.evals.adapters import ROOT, service
from tests.evals.m08 import (
    CONTRACTS, FROZEN_FILES, RETRIEVAL_DELTA, controlled_comparison, generation_config, retrieval_config,
)
from tests.evals.run_eval import CORPUS, SCHEMA, deterministic_hash, evaluate, isolation_failures, source_metadata
from tests.evals.scoring import digest, load_corpus, require


TARGETS = {"recall@6": 0.85, "mrr": 0.70, "abstention_recall": 0.95, "citation_precision": 0.92}

async def run(args, *, service_factory=service, answer_instructions=ANSWER_INSTRUCTIONS_V2):
    for name, expected in FROZEN_FILES.items():
        require(digest((ROOT / name).read_bytes()) == expected, f"Frozen file hash mismatch in {name}")
    corpus, sha = load_corpus(CORPUS)
    baseline = json.loads((ROOT / f"docs/remediation/M-07/baseline-{args.mode}.json").read_bytes())
    reports = {}
    for protocol in CONTRACTS:
        report = await evaluate(args.mode, corpus, None, split=args.split, fixture_protocol=protocol,
                                service_factory=service_factory)
        report["configuration"].update(retrieval=retrieval_config("dense", 0.5, args.split),
                                       application_retrieval_delta=RETRIEVAL_DELTA,
                                       generation=generation_config(protocol))
        report.update(schema=SCHEMA, dataset={"version": corpus["version"], "sha256": sha},
                      provenance=source_metadata())
        report["provenance"].update(
            comparison_policy="bounded-dense-supplement-v1",
            application_answer_instructions_sha256=digest(answer_instructions.encode()),
        )
        report["deterministic_sha256"] = deterministic_hash(report)
        if args.split is None:
            report["frozen_gate_diagnostics"] = controlled_comparison(baseline, report, protocol)
            metrics = report["summary"]["all"]["metrics"]
            report["target_failures"] = {
                key: {"target": floor, "actual": metrics[key]} for key, floor in TARGETS.items()
                if metrics[key] is None or metrics[key] < floor
            }
        reports[protocol] = report
        path = args.out / f"{args.mode}-{protocol}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        m = report["summary"][args.split or "all"]["metrics"]
        print(f"{args.mode} {protocol} recall@6={m['recall@6']:.4f} MRR={m['mrr']:.4f} "
              f"abstention={m['abstention_precision']}/{m['abstention_recall']} "
              f"isolation={len(isolation_failures(report))} "
              f"frozen failures={len(report.get('frozen_gate_diagnostics', []))}")

    def controls(report):
        return [
            (row["id"], row["ranked"], row["routed_filenames"], row["fixture_prose_sha256"])
            for row in report["cases"]
        ]

    require(controls(reports["v1"]) == controls(reports["v2"]), "Fixture pair must use the same routing, ranks and prose")
    candidate = reports["v2"]
    return int(any(isolation_failures(report) for report in reports.values())
               or bool(candidate.get("frozen_gate_diagnostics") or candidate.get("target_failures")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "atlas"), required=True)
    parser.add_argument("--split", choices=("dev",), help="Run only development cases.")
    parser.add_argument("--out", type=Path, required=True)
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()

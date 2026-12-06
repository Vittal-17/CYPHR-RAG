"""Offline recorded generation diagnosis and controlled frozen candidate run."""

import argparse
import asyncio
import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from app.domains.answer_generation import (
    GROUNDED_ANSWER_INSTRUCTIONS, GroundedAnswerProviders, grounded_answer_messages,
)
from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, Evidence, validate_completion
from tests.evals import m09
from tests.evals.adapters import SCOPE, service
from tests.evals.m08r2a_full_study import load_state, study_plan
from tests.evals.m08r2a_model_dev import completion_from_wire
from tests.evals.scoring import canonical, digest, require


def candidate_service(trace, registry, embedding, completion):
    original_create = trace.create

    async def fixture_create(*, messages, **options):
        if messages[0]["content"] != GROUNDED_ANSWER_INSTRUCTIONS:
            return await original_create(messages=messages, **options)
        # The fixed extractor recognizes V1/V2 headers. Adapt the header at
        # this test boundary only. Leave the candidate data and extractor,
        # output protocols, scoring and comparison untouched.
        known_header = {**messages[0], "content": ANSWER_INSTRUCTIONS_V2}
        response = await original_create(messages=[known_header, messages[1]], **options)
        trace.prompt = "\n".join(message["content"] for message in messages)
        return response

    trace.create = fixture_create
    retrieval = service(trace, registry, embedding, completion)
    retrieval.llm = GroundedAnswerProviders(retrieval.llm)
    return retrieval


def recorded_diagnosis(directory):
    plan, cases, corpus = study_plan()
    state, records = load_state(directory, plan, cases)
    require(state["status"] == "completed" and state["mode"] == "approved-live-study",
            "Expected completed live study")
    attempts = {}
    groups = defaultdict(list)
    for row in state["attempts"]:
        if row["role"] != "generation":
            continue
        response = json.loads((directory / f'{row["attempt"]:03d}.response.json').read_bytes())
        choice = response["choices"][0]
        arms = row["case"], row["arm"]
        require(arms not in attempts, "Duplicate recorded completion")
        attempts[arms] = (row, response)
        groups[row["request_sha256"]].append({
            "case": row["case"], "arm": row["arm"],
            "content_sha256": digest(canonical(choice["message"]["content"])),
        })

    selected = ("baffle-excluded", "dry-entity", "brake-two", "history-user-command",
                "history-assistant-command", "gate-discovery")
    traces = []
    for record in records:
        key = record["key"]
        if key not in selected:
            continue
        arm = record["arms"]["r1"]
        before = arm["answer_prompt"]["messages"]
        after = grounded_answer_messages(before)
        frame = json.loads(before[1]["content"])
        scoped = {entry["id"]: Evidence.from_row(entry["id"], {**SCOPE, **corpus[chunk], "chunk_id": chunk}, SCOPE)
                  for chunk, entry in zip(arm["packed"], frame["evidence"], strict=True)}
        after_frame = json.loads(after[1]["content"])
        require(after_frame["question"] == frame["question"] and after_frame["evidence"] == frame["evidence"],
                "Candidate altered archived question or evidence")
        row, response = attempts[key, "r1"]
        result = asdict(validate_completion(completion_from_wire(response), scoped))
        result["text"] = result.pop("response")
        result = json.loads(canonical(result))
        require(result == arm["answer"], "Recorded completion no longer validates to the observed result")
        traces.append({
            "case": key, "recorded_arm": "r1", "recorded_request_sha256": row["request_sha256"],
            "recorded_response_sha256": row["saved_sha256"],
            "actual_state": result["state"], "abstention_reason": result["abstention_reason"],
            "recorded_claims": [{"text_sha256": digest(claim["text"].encode()), "evidence_ids": claim["evidence_ids"]}
                                for claim in result["claims"]],
            "evidence": [{"id": ref, "chunk": entry.citation.chunk_id, "text_sha256": digest(entry.text.encode())}
                         for ref, entry in scoped.items()],
            "before_history_roles": [turn["speaker"] for turn in frame["history"]],
            "after_history_roles": [turn["speaker"] for turn in after_frame["history"]],
            "question_and_evidence_equal": True,
            "candidate_prompt_sha256": digest(canonical({**arm["answer_prompt"], "messages": after})),
            "candidate_recorded_response_replay_equal": True,
        })
    require(len(traces) == len(selected), "Missing recorded diagnosis case")
    repeated = [group for group in groups.values() if len(group) > 1]
    return {
        "schema": "cyphr-m09r2a-diagnosis-v1",
        "journal_state_sha256": digest(canonical(state)),
        "candidate_inference_calls": 0,
        "candidate_policy_sha256": digest(GROUNDED_ANSWER_INSTRUCTIONS.encode()),
        "traces": traces,
        "identical_request_groups": len(repeated),
        "identical_requests_with_varied_content": [group for group in repeated
                                                 if len({row["content_sha256"] for row in group}) > 1],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    diagnose = sub.add_parser("recorded")
    diagnose.add_argument("--journal", type=Path, required=True)
    diagnose.add_argument("--out", type=Path, required=True)
    frozen = sub.add_parser("frozen")
    frozen.add_argument("--mode", choices=("offline", "atlas"), required=True)
    frozen.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "recorded":
        raw = canonical(recorded_diagnosis(args.journal)) + b"\n"
        with args.out.open("xb") as output:
            output.write(raw)
    else:
        args.split = None
        raise SystemExit(asyncio.run(m09.run(args, service_factory=candidate_service,
                                            answer_instructions=GROUNDED_ANSWER_INSTRUCTIONS)))


if __name__ == "__main__":
    main()

"""Mechanical study metrics and blinded handoff for human semantic review."""

import json
from collections import Counter
from secrets import token_hex
from statistics import mean
from random import SystemRandom

from tests.evals.m08r2a_model_dev import ARMS, entity_prompt, history_for
from tests.evals.m09v_checkpoint import atomic_write
from tests.evals.scoring import canonical, digest


def per_case(records, cases, corpus):
    labels = {case["key"]: case for case in cases}
    output = []
    for record in records:
        case = labels[record["key"]]
        expected_pages = {(corpus[key]["doc_id"], corpus[key]["page"]) for key in case["required"]}
        row = {"key": record["key"], "pair": case["pair"], "expected_state": case["state"], "arms": {}}
        for arm, trace in record["arms"].items():
            answer = trace["answer"]
            expected_entity = None
            if arm == "entity" and entity_prompt(case["question"], history_for(case)):
                expected_entity = "resolved" if "entity" in case else case.get("entity_state", "standalone")
            entity = trace["entity"] or {}
            correct = None
            if expected_entity:
                correct = entity.get("state") == expected_entity
                if correct and expected_entity == "resolved":
                    correct = [entity["reference"]["quote"], entity["antecedent"]["quote"]] == case["entity"]
            cited = {(cite["doc_id"], page) for cite in answer["citations"]
                     for page in range(cite["page_start"], cite["page_end"] + 1)}
            relevant = len(cited & expected_pages)
            reason = answer["abstention_reason"]
            row["arms"][arm] = {
                **trace, "literal_query_preservation": all(text in trace["utility_search"]
                                                          for text in case.get("preserve", [])),
                "expected_entity": expected_entity, "authored_entity_match": correct,
                "expected_page_hits": relevant,
                "cited_pages": len(cited), "expected_pages": len(expected_pages),
                "validated_citation_references": sum(len(claim["evidence_ids"]) for claim in answer["claims"]),
                "protocol_rejection": reason == "protocol_rejection",
                "provider_refusal": reason == "provider_refusal",
                "evidence_abstention": answer["state"] == "abstain"
                and reason not in {"protocol_rejection", "provider_refusal"},
                "packed_required_delta_vs_r1": len(set(trace["packed"]) & set(case["required"]))
                - len(set(record["arms"]["r1"]["packed"]) & set(case["required"])),
            }
        output.append(row)
    return output


def aggregate(rows):
    result = {}
    for arm in ARMS:
        trials = [row["arms"][arm] for row in rows]
        expected = sum(row["expected_state"] == "abstain" for row in rows)
        correct = sum(row["expected_state"] == "abstain" and trial["evidence_abstention"]
                      for row, trial in zip(rows, trials, strict=True))
        hits = sum(row["expected_page_hits"] for row in trials)
        cited = sum(row["cited_pages"] for row in trials)
        required = sum(row["expected_pages"] for row in trials)
        entity_total = sum(row["authored_entity_match"] is not None for row in trials)
        stages = {}
        for stage in ("visible", "eligible", "packed"):
            scores = [score for row in trials if (score := row["retrieval_at_6"][stage]) is not None]
            stages[stage] = {("mrr" if metric == "rr" else metric): mean(score[metric] for score in scores)
                             for metric in scores[0]} if scores else None
        result[arm] = {
            "retrieval_at_6": stages, "states": dict(Counter(row["answer"]["state"] for row in trials)),
            "abstention_reasons": dict(Counter(row["answer"]["abstention_reason"] for row in trials
                                               if row["answer"]["abstention_reason"])),
            "expected_abstentions": expected, "matched_abstentions": correct,
            "abstention_recall": correct / expected if expected else None,
            "false_evidence_abstentions": sum(row["expected_state"] != "abstain" and trial["evidence_abstention"]
                                              for row, trial in zip(rows, trials, strict=True)),
            "protocol_rejections": sum(row["protocol_rejection"] for row in trials),
            "provider_refusals": sum(row["provider_refusal"] for row in trials),
            "state_label_matches": sum(row["expected_state"] == trial["answer"]["state"]
                                       for row, trial in zip(rows, trials, strict=True)),
            "entity_labels": entity_total,
            "entity_label_accuracy": sum(row["authored_entity_match"] is True for row in trials)
            / entity_total if entity_total else None,
            "valid_emitted_references": sum(row["validated_citation_references"] for row in trials),
            "citation_required_page_precision": hits / cited if cited else None,
            "citation_required_page_recall": hits / required if required else None,
        }
    return result


def blind(records, cases):
    labels = {case["key"]: case for case in cases}
    questions, claims, mapping = [], [], {}
    for record in records:
        case = labels[record["key"]]
        for arm, trace in record["arms"].items():
            prompt = trace["answer_prompt"]
            # Prompts are retained in private exact evidence. Reviewer records
            # contain user-visible data and only the passages needed to judge it.
            evidence = json.loads(prompt["messages"][1]["content"])["evidence"] if prompt else []
            safe = [{key: passage[key] for key in ("id", "filename", "page_start", "page_end", "text")}
                    for passage in evidence]
            by_id = {passage["id"]: passage for passage in safe}
            answer = trace["answer"]
            question = {"question": case["question"], "history": history_for(case)}
            key = token_hex(16)
            mapping[key] = {"case": case["key"], "arm": arm, "kind": "question"}
            questions.append({"review_id": key, **question, "answer": answer["text"], "state": answer["state"],
                              "passages": sorted(safe, key=lambda p: (p["filename"], p["page_start"], p["text"]))})
            for index, claim in enumerate(answer["claims"], 1):
                key = token_hex(16)
                mapping[key] = {"case": case["key"], "arm": arm, "kind": "claim", "claim": index}
                claims.append({"review_id": key, **question, "claim": claim["text"],
                               "assigned_passages": [by_id[ref] for ref in claim["evidence_ids"]]})
    shuffler = SystemRandom()
    for items in (questions, claims):
        shuffler.shuffle(items)
    return questions, claims, mapping


def export(out, state, records, plan, cases, corpus, replay, *, replay_status="completed"):
    out.mkdir(mode=0o700)
    comparisons = per_case(records, cases, corpus)
    questions, claims, mapping = blind(records, cases)
    files = {
        "per-case.json": canonical(comparisons),
        "blinded-questions.jsonl": b"".join(canonical(row) + b"\n" for row in questions),
        "blinded-claims.jsonl": b"".join(canonical(row) + b"\n" for row in claims),
        "custody-map.private.json": canonical(mapping),
    }
    if replay is not None:
        files["offline-replay.json"] = canonical(replay)
    for name, raw in files.items():
        atomic_write(out / name, raw)
    providers = {}
    for provider in plan["required_balances"]:
        rows = [row for row in state["attempts"] if row["provider"] == provider]
        usage = [row["usage"] for row in rows if row["usage"] is not None]
        providers[provider] = {
            "attempts": len(rows), "reserved_tokens": sum(row["reserved_tokens"] for row in rows),
            "usage_records": len(usage), "reported_total_tokens": sum(item["total_tokens"] for item in usage),
            "reported_input_tokens": sum(item["input_tokens"] for item in usage),
            "reported_completion_tokens": sum(item["output_tokens"] for item in usage),
            "reported_reasoning_tokens": (sum(item["reasoning_tokens"] for item in usage
                                              if item["reasoning_tokens"] is not None)
                                          if usage and all(item["reasoning_tokens"] is not None for item in usage) else None),
            "ending_local_balance": state["remaining"][provider],
            "last_observed_quota": next((row["upstream_quota_headers"] for row in reversed(rows)
                                         if row.get("upstream_quota_headers")), None),
        }
    attempts = state["attempts"]
    coverage = {row["key"] for row in records}
    receipt = {
        "mode": state["mode"], "status": state["status"], "stop_reason": state["stop_reason"],
        "journal_state_sha256": digest(canonical(state)), "plan_sha256": state["plan_sha256"],
        "operator_authorization": state["operator_authorization"], "coverage": {"completed": len(records), "planned": len(cases)},
        "incomplete_cases": [case["key"] for case in cases if case["key"] not in coverage],
        "finished_utc": state.get("finished_utc"),
        "last_attempt": {key: attempts[-1].get(key) for key in
                         ("attempt", "role", "case", "arm", "outcome", "http_status")} if attempts else None,
        "finish_reasons_by_role": {
            role: dict(Counter(row["finish_reason"] or "missing" for row in attempts
                               if row["role"] == role and "finish_reason" in row))
            for role in ("original", "r1", "entity", "generation")
        },
        "protected_sha256": plan["protected_sha256"], "providers": providers,
        "cache_hits": state.get("cache_hits"), "offline_replay_status": replay_status,
        "offline_paired_case_arms": replay["paired_case_arms"] if replay else None,
        "offline_rank_differences": len(replay["rank_differences"]) if replay else None,
        "isolation_violations": 0 if state["status"] == "completed" else None,
        "mechanical_metrics": aggregate(comparisons) if state["status"] == "completed" else None,
        "artifact_sha256": {name: digest(raw) for name, raw in files.items()},
        "semantic_grades": "pending independent review",
        "hosted_metering": "provider-reported usage; tokenizer, framing and all hidden tokens unverified",
        "hosted_artifacts": "unverified",
    }
    atomic_write(out / "receipt.json", canonical(receipt) + b"\n")

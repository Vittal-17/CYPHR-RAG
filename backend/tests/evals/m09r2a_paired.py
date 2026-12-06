"""One evaluation-only paired FreeLLM run over the sealed MODEL-DEV-01 archive."""

import argparse
import asyncio
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import SystemRandom
from secrets import token_hex

import httpx

from app.domains.answer_generation import grounded_answer_messages
from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, Evidence, data_messages, validate_completion
from app.domains.retrieval import comparison_answer, pack_history, resolve_document_scope
from tests.evals.adapters import ROOT, SCOPE
from tests.evals.m08r2a_full_study import (
    PREFLIGHT_RECEIPT, StudyJournal, StudyWire, load_state, preflight_allowances, replay_study, study_plan,
)
from tests.evals.m08r2a_model_dev import completion_from_wire, history_for
from tests.evals.m08r2a_model_wire import MockClock, MockWire, RunStopped, response_data
from tests.evals.m08r2a_preflight import LiveClock, client_for, hash_value, private_parent
from tests.evals.m09v_checkpoint import atomic_write, checkpoint_lock
from tests.evals.scoring import canonical, digest, require, unique_keys

SCHEMA = "cyphr-m09r2a-paired-v1"
PRIVATE = PREFLIGHT_RECEIPT.parent
ARCHIVE = PRIVATE / "full-study-journal"
LIVE_JOURNAL = PRIVATE / "m09r2a-paired-journal"
MANIFEST = ROOT / "docs/remediation/M-09R2-A/paired-generation/MANIFEST.json"
JOURNAL_SHA = "0fccd3d0f9d7ef71e9b42612b706b2d1b31cff00eb86c222763c4273de50e907"
RECEIPT_SHA = "c964092c1409f5b923b4b0d242e7bfa37e33938d26cea9378fde7ff45203ec2e"
CONTROLS = {"gate-ordinal": "clarify", "hidden-toggle": "abstain"}
GROUPS = {
    "source_exclusion": ["baffle-excluded", "baffle-included"],
    "material_qualifiers": ["dry-entity", "dry-switch"],
    "ambiguity": ["brake-two", "brake-one", "history-user-command"],
    "assistant_history": ["history-assistant-command"],
    "conflicting_attribution": ["gate-discovery"],
}
TREATMENTS = (("original", 1), ("candidate", 1), ("original", 2), ("candidate", 2))
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))


@dataclass
class Case:
    label: dict
    bodies: dict
    evidence: dict
    required_pages: set
    include: tuple
    archived_answer: dict

    def evaluate(self, response, policy):
        return {"answer": self.validate(response)}

    def validate(self, response):
        answer = validate_completion(completion_from_wire(response), self.evidence)
        answer = comparison_answer(answer, self.label["question"], self.include)
        value = asdict(answer)
        value["text"] = value.pop("response")
        require(all(self.evidence[cite["id"]].citation.chunk_id == cite["chunk_id"]
                    for cite in value["citations"]), "Citation provenance escaped archived evidence")
        return json.loads(canonical(value))


def archived_report():
    report_dir = PRIVATE / "full-study-review"
    raw = (report_dir / "receipt.json").read_bytes()
    require(digest(raw) == RECEIPT_SHA, "Prior live study receipt changed")
    receipt = json.loads(raw)
    require(receipt["journal_state_sha256"] == JOURNAL_SHA and receipt["isolation_violations"] == 0,
            "Prior live study custody mismatch")
    for name, expected in receipt["artifact_sha256"].items():
        require(digest((report_dir / name).read_bytes()) == expected, "Prior live study export changed")
    return receipt


def load():
    base, labels, corpus = study_plan()  # Includes 26 protected hashes and sealed source checks.
    receipt = archived_report()
    state, records = load_state(ARCHIVE, base, labels)
    require(digest(canonical(state)) == JOURNAL_SHA and state["status"] == "completed"
            and state["mode"] == "approved-live-study"
            and receipt["protected_sha256"] == base["protected_sha256"], "Invalid sealed study")
    allowances, _ = preflight_allowances()
    completed = {row["case"]: row for row in state["attempts"]
                 if row["arm"] == "r1" and row["role"] == "generation"}
    cases, controls, archive_hashes = {}, {}, {}
    for label, record in zip(labels, records, strict=True):
        key = label["key"]
        require(key == record["key"], "Archived case identity mismatch")
        arm = record["arms"]["r1"]
        if key not in completed:
            require(arm["answer_prompt"] is None and arm["answer"]["state"] == CONTROLS.get(key),
                    "Offline control unexpectedly reached generation")
            controls[key] = arm["answer"]
            continue
        row = completed[key]
        old = arm["answer_prompt"]
        raw = (ARCHIVE / f'{row["attempt"]:03d}.request.bin').read_bytes()
        require(raw == canonical(old) and digest(raw) == row["request_sha256"], "R1 body not byte exact")
        before = json.loads(old["messages"][1]["content"])
        chunks = arm["packed"]
        require(set(chunks) <= corpus.keys() and not set(chunks).intersection(label.get("excluded", [])),
                "Packed evidence was outside sealed scope")
        scoped = {f"C{index}": Evidence.from_row(f"C{index}", {
            **SCOPE, **corpus[chunk], "chunk_id": chunk}, SCOPE) for index, chunk in enumerate(chunks, 1)}
        history = history_for(label)
        require(all(scoped.values()) and old["messages"] == data_messages(
            ANSWER_INSTRUCTIONS_V2, question=label["question"], history=pack_history(history, include_first=True),
            evidence=[item.prompt_data() for item in scoped.values()]), "Archived message escaped synthetic case")
        new = {**old, "messages": grounded_answer_messages(old["messages"])}
        after = json.loads(new["messages"][1]["content"])
        require(after == {**before, "history": [turn for turn in before["history"] if turn["speaker"] == "user"]},
                "Candidate changed question, evidence or user history")
        filenames = list(dict.fromkeys(row["filename"] for row in corpus.values()))
        routing = resolve_document_scope(label["question"], history, filenames)
        require(not routing.issue, "Unexpected routing issue for generated case")
        case = Case(label, {"original": old, "candidate": new}, scoped, {
            (corpus[item]["doc_id"], corpus[item]["page"]) for item in label["required"]
        }, routing.include, arm["answer"])
        saved = (ARCHIVE / f'{row["attempt"]:03d}.response.json').read_bytes()
        require(digest(saved) == row["saved_sha256"], "Archived R1 response changed")
        data = json.loads(saved, object_pairs_hook=unique_keys)
        require(case.validate(data) == case.archived_answer, "Archived comparison validation changed")
        cases[key] = case
        archive_hashes[key] = {"r1_attempt": row["attempt"], "r1_response_sha256": row["saved_sha256"],
                               "ordered_evidence_sha256": digest(canonical(before["evidence"]))}
    require(len(cases) == len(completed) == 16 and controls.keys() == CONTROLS.keys(), "Case coverage changed")

    limits = {**base["limits"], "attempts": 64, "reserved_tokens": 524288, "requests_by_role": {"generation": 64},
              "input_tokens_by_role": {"generation": 6144}, "output_tokens_by_role": {"generation": 2048}}
    budget = {"requests": 64, "tokens": 524288}
    plan = {
        "schema": SCHEMA, "archive_state_sha256": JOURNAL_SHA, "archive_receipt_sha256": RECEIPT_SHA,
        "protected_sha256": base["protected_sha256"], "models": {"generation": {
            **base["models"]["generation"], "response_format": "V2 or actual M-09R2-A messages; production validator"}},
        "limits": limits, "required_balances": {"freellm": budget}, "quota_planning_ceilings": {
            "freellm": base["quota_planning_ceilings"]["freellm"]},
        "schedule": [], "cases": archive_hashes, "offline_controls": CONTROLS, "failure_groups": GROUPS,
        "source_sha256": {name: digest((ROOT / name).read_bytes()) for name in (
            "backend/app/domains/answer_generation.py", "backend/app/domains/retrieval.py",
            "backend/tests/evals/m09r2a_paired.py")},
        "metrics": ["response-state agreement with authored label", "protocol rejections", "provider refusals",
                    "evidence abstentions", "required page overlap", "required source coverage",
                    "within-policy raw content and validated output variation",
                    "independent claim support, qualifier completeness and question correctness pending review"],
        "authorization": {"synthetic_transfer": True, "meter_policy": "reported_usage_research", "allow_paid": False,
                          "first_scheduled_freellm_answer_discovery": True, "scope": "one-run-paired-generation"},
    }
    checker = MockWire.__new__(MockWire)
    checker.plan = plan
    for index, (key, case) in enumerate(cases.items()):
        for treatment in ORDERS[index % 4]:
            policy, repeat = TREATMENTS[treatment]
            _, _, _, raw, _, _, guard = checker.bound("generation", "generation", case.bodies[policy])
            plan["schedule"].append({"case": key, "policy": policy, "repeat": repeat,
                                     "request_sha256": digest(raw), "byte_guard": guard})
    return plan, cases, controls, allowances["freellm"], (base, labels, corpus, state, records)


def offline_boundary_controls():
    def frame(question, history):
        messages = data_messages(ANSWER_INSTRUCTIONS_V2, question=question,
                                 history=pack_history(history, include_first=True), evidence=[])
        return [json.loads(payload[1]["content"])["history"]
                for payload in (messages, grounded_answer_messages(messages))]

    selection = [{"role": "user", "content": "List the two settings."},
                 {"role": "assistant", "content": "First is the maple gate, second is the willow gate."}]
    before, after = frame("What is the second thing you listed?", selection)
    require(any("willow" in turn["text"] for turn in before)
            and not any("willow" in turn["text"] for turn in after), "Assistant reference control did not discriminate")
    antecedent = {"role": "user", "content": "I meant the maple gate."}
    verbose = {"role": "assistant", "content": "界" * 399}
    continuation = {"role": "user", "content": "Continue."}
    long_history = [antecedent, verbose, continuation, verbose, continuation, verbose,
                    {"role": "user", "content": "界" * 63}]
    packed, after_budget = frame("What is its setting?", long_history)
    _, before_pack_filter = frame("What is its setting?", [turn for turn in long_history if turn["role"] == "user"])
    require(sum(turn["speaker"] == "assistant" for turn in packed) == 3
            and all(turn["text"] != antecedent["content"] for turn in after_budget)
            and any(turn["text"] == antecedent["content"] for turn in before_pack_filter),
            "History budget control did not discriminate")
    return {"assistant_only_antecedent_lost": True, "user_antecedent_lost_after_history_packing": True,
            "user_antecedent_present_if_filtered_before_packing": True, "external_requests": 0}


def admission(plan, allowance, now, *, mock=False):
    ceiling = plan["quota_planning_ceilings"]["freellm"]
    require(allowance["scope"] == "same-public-ip" and hash_value(allowance["evidence_sha256"])
            and all(allowance.get(key) is True for key in ("free_only", "no_topup_or_overage",
                    "shared_consumers_accounted_for", "separate_token_limits_confirmed"))
            and type(allowance["rpm"]) is int and allowance["rpm"] > 0,
            "Archived free-only evidence is incomplete")
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    deadline = now + timedelta(seconds=plan["limits"]["absolute_execution_seconds"])
    if not mock:
        deadline = min(deadline, midnight)
    duration = int((deadline - now).total_seconds() * 1000)
    minimum = (plan["limits"]["attempt_seconds"] + (plan["limits"]["attempts"] - 1)
               * plan["limits"]["minimum_start_gap_seconds"]) * 1000
    require(duration >= minimum, "Insufficient time before the quota-day boundary")
    return {"freellm": {
        "balance_requests": 1, "balance_tokens": 8192, "discover": True,
        "valid_until_ms": duration, "valid_until_utc": deadline.isoformat(),
        "balance_source": "first_scheduled_answer_same_ip_discovery",
        "rpm": min(ceiling["rpm"], allowance["rpm"]), "tpm": None, "input_tpm": None, "output_tpm": None,
    }}


class PairedWire(StudyWire):
    async def send(self, trial, body):
        require(trial == self.plan["schedule"][len(self.ledger)]
                and digest(canonical(body)) == trial["request_sha256"], "Sealed paired request changed")
        # Use the existing serial reservation and exact-capture transport with the paired arm names.
        return await MockWire.post(self, "generation", "generation", body, None, case=trial["case"],
                                   arm=f'{trial["policy"]}:{trial["repeat"]}')

    def settle_quota(self, provider, observed, row, balance):
        if set(observed) != {"daily_requests_remaining", "daily_tokens_remaining"}:
            self.stop("shared_ip_headers_unverified")
        super().settle_quota(provider, observed, row, balance)
        remaining = self.plan["limits"]["attempts"] - len(self.ledger)
        if balance["requests"] < remaining or balance["tokens"] < remaining * row["reserved_tokens"]:
            self.stop("insufficient_verified_shared_ip_headroom")


async def execute(directory, plan, cases, profiles, clock, transport=None, *, authorized=False,
                  live_directory=LIVE_JOURNAL):
    require((authorized and transport is None and directory == live_directory)
            or (not authorized and isinstance(transport, httpx.MockTransport)),
            "Explicit local authorization and the fixed live journal are required")
    private_parent(directory)
    directory.mkdir(mode=0o700)
    with checkpoint_lock(directory):
        state = {"schema": plan["schema"], "manifest_sha256": digest(canonical(plan)), "mode": "live" if authorized else "mock",
                 "operator_authorization": plan["authorization"] if authorized else None,
                 "initial_admission": json.loads(canonical(profiles)), "started_utc": datetime.now(timezone.utc).isoformat(),
                 "status": "running", "stop_reason": None, "attempts": [], "completed_cases": [],
                 "remaining": {"freellm": {"requests": 1, "tokens": 8192}}}
        journal = StudyJournal(directory, state, plan["limits"]["max_run_artifact_bytes"])
        journal.save()
        try:
            if authorized:
                transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0)
            async with asyncio.timeout(max(0, profiles["freellm"]["valid_until_ms"] - clock.now) / 1000):
                async with client_for(transport, plan["limits"]) as client:
                    wire = PairedWire(plan, journal, profiles, clock, client, {"freellm": "Bearer free"}, [], {})
                    for trial in plan["schedule"]:
                        case = cases[trial["case"]]
                        data = await wire.send(trial, case.bodies[trial["policy"]])
                        case.evaluate(data, trial["policy"])
            state["status"] = "completed"
        except RunStopped as exc:
            journal.stop(str(exc))
        except TimeoutError:
            journal.stop("deadline_or_allowance_expiry")
        except BaseException:
            journal.stop("incomplete_exit")
            raise
        finally:
            state["finished_utc"] = datetime.now(timezone.utc).isoformat()
            journal.save()
        return state


def validated_attempt(row, data, case):
    result = case.evaluate(data, row["policy"])
    answer = result["answer"]
    cited = {(cite["doc_id"], page) for cite in answer["citations"]
             for page in range(cite["page_start"], cite["page_end"] + 1)}
    return {
        **row, **result, "content_sha256": digest(canonical(data["choices"][0]["message"]["content"])),
        "expected_state_match": answer["state"] == case.label["state"]
        and answer["abstention_reason"] not in {"provider_refusal", "protocol_rejection"},
        "required_page_hits": len(cited & case.required_pages), "cited_pages": len(cited),
        "required_pages": len(case.required_pages),
        "required_sources_hit": len({doc for doc, _ in cited} & {doc for doc, _ in case.required_pages}),
        "required_sources": len({doc for doc, _ in case.required_pages}),
        "assigned_references": sum(len(claim["evidence_ids"]) for claim in answer["claims"]),
    }


def counts(rows):
    totals = {
        "observations": len(rows),
        "states": dict(Counter(row["answer"]["state"] for row in rows)),
        "state_label_matches": sum(row["expected_state_match"] for row in rows),
        "protocol_rejections": sum(row["answer"]["abstention_reason"] == "protocol_rejection" for row in rows),
        "provider_refusals": sum(row["answer"]["abstention_reason"] == "provider_refusal" for row in rows),
        "evidence_abstentions": sum(row["answer"]["abstention_reason"] == "model_abstention" for row in rows),
        "required_page_hits": sum(row["required_page_hits"] for row in rows),
        "cited_pages": sum(row["cited_pages"] for row in rows),
        "required_pages": sum(row["required_pages"] for row in rows),
        "required_sources_hit": sum(row["required_sources_hit"] for row in rows),
        "required_sources": sum(row["required_sources"] for row in rows),
        "validated_claim_reference_assignments": sum(row["assigned_references"] for row in rows),
    }
    for metric, numerator, denominator in (
        ("required_page_precision", "required_page_hits", "cited_pages"),
        ("required_page_recall", "required_page_hits", "required_pages"),
        ("required_source_recall", "required_sources_hit", "required_sources"),
    ):
        totals[metric] = totals[numerator] / totals[denominator] if totals[denominator] else None
    if any("span_trace" in row for row in rows):
        traces = [row["span_trace"] for row in rows if "span_trace" in row]
        totals["exact_span_compliance"] = {key: sum(trace[key] for trace in traces) for key in
                                           ("claim_outputs", "all_claims_exact", "offered_spans", "exact_spans")}
    return totals


def read_results(directory, plan, cases):
    private_parent(directory)
    require(not directory.is_symlink() and directory.stat().st_mode & 0o077 == 0, "Paired journal is not private")

    def file(name, cap):
        path = directory / name
        require(not path.is_symlink() and path.is_file() and path.stat().st_mode & 0o077 == 0
                and path.stat().st_size <= cap, "Invalid paired journal file")
        return path.read_bytes()

    limits = plan["limits"]
    cap = limits["attempts"]
    envelope = json.loads(file("journal.json", limits["max_run_artifact_bytes"]), object_pairs_hook=unique_keys)
    state = envelope["state"]
    attempts = state["attempts"]
    require(envelope["sha256"] == digest(canonical(state)) and state["schema"] == plan["schema"]
            and state["manifest_sha256"] == digest(canonical(plan)) and len(attempts) <= cap == len(plan["schedule"])
            and state["mode"] in {"mock", "live"} and state["status"] in {"completed", "stopped", "running"}
            and state["operator_authorization"] == (plan["authorization"] if state["mode"] == "live" else None),
            "Paired journal integrity failure")
    StudyJournal(directory, state, limits["max_run_artifact_bytes"]).encoded()
    trials = []
    previous = -limits["minimum_start_gap_seconds"] * 1000
    for index, (row, trial) in enumerate(zip(attempts, plan["schedule"]), 1):
        require(row["attempt"] == index and row["case"] == trial["case"] and row["arm"] ==
                f'{trial["policy"]}:{trial["repeat"]}' and row["request_sha256"] == trial["request_sha256"]
                and row["reserved_tokens"] == 8192 and (row["input_reserve"], row["output_reserve"]) == (6144, 2048)
                and row["endpoint"] == plan["models"]["generation"]["endpoint"]
                and row["provider"] == "freellm" and row["method"] == "POST"
                and row["start_ms"] - previous >= limits["minimum_start_gap_seconds"] * 1000, "Invalid attempt ledger")
        previous = row["start_ms"]
        saved = row.get("exact", {})
        if "request" in saved:
            req = file(f"{index:03d}.request.bin", limits["max_request_bytes"])
            require(saved["request"] == {"sha256": digest(req), "bytes": len(req)}
                    and req == canonical(cases[trial["case"]].bodies[trial["policy"]]), "Exact paired request changed")
        if "raw-response" in saved:
            raw = file(f"{index:03d}.raw-response.bin", limits["max_response_bytes"])
            require(saved["raw-response"] == {"sha256": digest(raw), "bytes": len(raw)}, "Exact paired response changed")
        if row["outcome"] == "completion_received":
            require(set(saved) == {"request", "raw-response"}, "Completion has missing raw artifacts")
            data, usage = response_data(raw, "generation", "free-ai")
            projection = file(f"{index:03d}.response.json", limits["max_response_bytes"])
            require(canonical(data) == projection and usage == row["usage"] and digest(projection) == row["saved_sha256"]
                    and len(projection) == row["saved_bytes"], "Paired response accounting changed")
            metadata = {"reported_usage": usage, "request_bytes": row["request_bytes"]} if plan["schema"] != SCHEMA else {}
            trials.append(validated_attempt({**trial, "attempt": index, **metadata}, data, cases[trial["case"]]))
    if state["status"] == "completed":
        require(len(trials) == len(attempts) == cap, "Completed paired journal lacks coverage")
    return state, trials


def export(directory, out, plan, cases, controls, *, boundary_controls=offline_boundary_controls):
    with checkpoint_lock(directory):
        state, trials = read_results(directory, plan, cases)
    private_parent(out)
    out.mkdir(mode=0o700)
    rows = {key: {"expected_state": case.label["state"], "archived_r1": case.archived_answer, "trials": []}
            for key, case in cases.items()}
    questions, claims, custody = [], [], {}
    for trial in trials:
        key = trial["case"]
        case = cases[key]
        rows[key]["trials"].append(trial)
        frame = json.loads(case.bodies["original"]["messages"][1]["content"])
        common = {"question": frame["question"], "history": case.label.get("review_history", frame["history"])}
        passages = {ref: item.prompt_data() for ref, item in case.evidence.items()}
        answer = trial["answer"]
        review_id = token_hex(16)
        trace = {name: trial[name] for name in ("case", "policy", "repeat", "attempt")}
        custody[review_id] = {**trace, "kind": "question"}
        questions.append({"review_id": review_id, **common, "answer": answer["text"], "state": answer["state"],
                          "passages": sorted(passages.values(), key=lambda p: (p["filename"], p["page_start"], p["id"]))})
        for index, claim in enumerate(answer["claims"], 1):
            review_id = token_hex(16)
            custody[review_id] = {**trace, "kind": "claim", "claim": index}
            claims.append({"review_id": review_id, **common, "claim": claim["text"],
                           "assigned_passages": [passages[ref] for ref in claim["evidence_ids"]]})
    results = {}
    paired = [key for key, row in rows.items() if len(row["trials"]) == 4]
    for policy, _ in TREATMENTS[:2]:
        policy_rows = [trial for trial in trials if trial["policy"] == policy]
        variations = []
        for key, row in rows.items():
            repeats = [trial for trial in row["trials"] if trial["policy"] == policy]
            if len(repeats) == 2:
                first, second = repeats
                variations.append({"case": key, "raw_content_changed": first["content_sha256"] != second["content_sha256"],
                                   "validated_answer_changed": first["answer"] != second["answer"],
                                   "state_changed": first["answer"]["state"] != second["answer"]["state"]})
        results[policy] = {"all_received": counts(policy_rows),
                           "complete_pairs_only": counts([row for row in policy_rows if row["case"] in paired]),
                           "within_policy_variation": variations,
                           "failure_groups": {group: counts([row for row in policy_rows if row["case"] in keys])
                                              for group, keys in plan["failure_groups"].items()}}
        if plan["schema"] != SCHEMA:
            billed = [row["usage"] for row in state["attempts"]
                      if row["arm"].split(":", 1)[0] == policy and row["usage"] is not None]
            results[policy]["reported_usage_records"] = len(billed)
            results[policy]["reported_usage"] = {
                key: sum(row[key] for row in billed) if billed and all(row[key] is not None for row in billed) else None
                for key in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens")
            }
    for row in rows.values():
        if len(row["trials"]) == 4:
            row["paired_by_repetition"] = [
                {"repeat": i, "state_match_delta": int(candidate["expected_state_match"]) -
                 int(control["expected_state_match"]),
                 "required_page_hits_delta": candidate["required_page_hits"] - control["required_page_hits"]}
                for i in (1, 2)
                for control in row["trials"] if control["policy"] == "original" and control["repeat"] == i
                for candidate in row["trials"] if candidate["policy"] == "candidate" and candidate["repeat"] == i
            ]
    for packets in (questions, claims):
        SystemRandom().shuffle(packets)
    artifacts = {
        "per-case.json": canonical(rows), "custody-map.private.json": canonical(custody),
        "blinded-questions.jsonl": b"".join(canonical(row) + b"\n" for row in questions),
        "blinded-claims.jsonl": b"".join(canonical(row) + b"\n" for row in claims),
    }
    attempts = state["attempts"]
    usage = [row["usage"] for row in attempts if row["usage"] is not None]
    receipt = {
        "status": state["status"] if state["status"] != "running" else "interrupted",
        "mode": state["mode"], "stop_reason": state["stop_reason"], "started_utc": state["started_utc"],
        "finished_utc": state.get("finished_utc"), "manifest_sha256": state["manifest_sha256"],
        "journal_sha256": digest(canonical(state)), "attempts": len(attempts), "validated_responses": len(trials),
        "planned_attempts": plan["limits"]["attempts"], "paired_cases": paired,
        "incomplete_cases": [key for key in cases if key not in paired],
        "reserved_tokens": sum(row["reserved_tokens"] for row in attempts),
        "cap_reserved_tokens": plan["limits"]["reserved_tokens"],
        "reported_usage_records": len(usage), "reported_usage": {
            key: sum(row[key] for row in usage) if usage and all(row[key] is not None for row in usage) else None
            for key in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens")},
        "metering": "provider-reported only; hosted tokenizer, framing and hidden usage unverified",
        "model_provenance": "free-ai alias only; hosted revision unverified", "ledger": attempts,
        "protected_sha256": plan["protected_sha256"], "input_isolation_violations": 0,
        "offline_controls": {name: answer["state"] for name, answer in controls.items()},
        "offline_boundary_controls": boundary_controls(), "outcomes": results,
        "semantic_grades": "pending independent human review",
        "artifact_sha256": {name: digest(raw) for name, raw in artifacts.items()},
    }
    for name, raw in artifacts.items():
        atomic_write(out / name, raw)
    atomic_write(out / "receipt.json", canonical(receipt) + b"\n")
    return {key: receipt[key] for key in ("status", "stop_reason", "attempts", "validated_responses", "reserved_tokens")}


async def offline_replay(inputs, controls):
    base, labels, corpus, state, records = inputs
    report = await replay_study(ARCHIVE, state, records, base, labels, corpus)
    require(report["paired_case_arms"] == 72 and not report["rank_differences"]
            and not report["unpaired_case_arms"], "Historic offline replay drifted")
    for row in report["cases"]:
        if row["key"] in controls:
            r1 = row["arms"]["r1"]
            require(r1["answer_prompt"] is None and r1["answer"] == controls[row["key"]],
                    "Pre-generation control drifted")
    return {"offline_case_arms": 72, "rank_differences": 0, "generated_controls": 0, **offline_boundary_controls()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "offline-check", "live", "export"))
    parser.add_argument("--authorize-local", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.action == "live":
        require(args.authorize_local and args.out is not None and not args.out.exists(), "Explicit local authorization required")
        private_parent(args.out)
        require(not LIVE_JOURNAL.exists(), "One-time journal already exists")
    plan, cases, controls, allowance, inputs = load()
    if args.action == "plan":
        print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
        return
    require(json.loads(MANIFEST.read_bytes(), object_pairs_hook=unique_keys) == plan,
            "Predeclared paired manifest changed")
    if args.action == "offline-check":
        print(json.dumps(asyncio.run(offline_replay(inputs, controls))))
        return
    require(args.out is not None, "Private export path required")
    if args.action == "live":
        profiles = admission(plan, allowance, datetime.now(timezone.utc))
        asyncio.run(execute(LIVE_JOURNAL, plan, cases, profiles, LiveClock(), authorized=True))
        require(load()[0] == plan, "Prior evidence or comparison inputs changed during execution")
    print(json.dumps(export(LIVE_JOURNAL, args.out, plan, cases, controls)))


if __name__ == "__main__":
    main()

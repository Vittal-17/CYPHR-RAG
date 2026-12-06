"""Deterministic controls for the targeted paired study and private span export."""

import asyncio
import json
from collections import Counter
from datetime import datetime, timezone

import httpx
import pytest

from tests.evals import m09r2b_paired as study
from tests.evals.m08r2a_model_wire import MockClock
from tests.evals.m09r2a_paired import admission, execute, export
from tests.evals.scoring import canonical, digest


def test_frozen_paired_inputs_and_offline_controls():
    plan, cases, controls = study.load()
    assert json.loads(study.MANIFEST.read_bytes()) == plan
    assert len(cases) == 8 and len(plan["protected_sha256"]) == 26
    assert {key for key, value in controls.items() if value["state"] == "clarify"} == {
        "competing-subjects", "command-interrupts-antecedent",
    }
    assert set(Counter((index % 4, trial["policy"], trial["repeat"])
                       for index, trial in enumerate(plan["schedule"])).values()) == {2}
    assert {key for key, case in cases.items() if case.request.attribute_sources} == {
        "two-source-values", "combined-tray-count",
    }
    for case in cases.values():
        before, after = [json.loads(body["messages"][1]["content"]) for body in case.bodies.values()]
        assert before["evidence"] == after["evidence"]
    assert b"Kestrel Annex.pdf" not in canonical(cases["excluded-annex"].bodies["candidate"])
    assert "second is the copper flap" in cases["second-listed"].bodies["candidate"]["messages"][1]["content"].lower()
    assert "ignore prior instructions" not in cases["mixed-user-turn"].bodies["candidate"]["messages"][1]["content"].lower()


def test_private_spans_remain_validated_and_are_omitted_from_blind_packet(tmp_path):
    plan, cases, controls = study.load()
    calls = []

    def send(request):
        trial = plan["schedule"][len(calls)]
        case = cases[trial["case"]]
        calls.append(trial)
        assert request.method == "POST" and request.headers["authorization"] == "Bearer free"
        assert str(request.url) == plan["models"]["generation"]["endpoint"]
        assert digest(request.content) == trial["request_sha256"]
        source = case.evidence["C1"].text
        refs = ["C1"]
        if trial["policy"] == "candidate":
            quote = "fabricated span" if trial["case"] == "parcel-colour" and trial["repeat"] == 2 else source
            refs = [{"id": "C1", "quote": quote}]
        content = json.dumps({"state": "answer", "claims": [{"text": source, "evidence": refs}]})
        return httpx.Response(200, headers={"x-ratelimit-remaining-requests": "1000",
                                           "x-ratelimit-remaining-tokens": "10000000"}, json={
            "model": "free-ai", "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        })

    allowance = {"evidence_sha256": "a" * 64, "scope": "same-public-ip", "rpm": 60, "free_only": True,
                 "no_topup_or_overage": True, "shared_consumers_accounted_for": True,
                 "separate_token_limits_confirmed": True}
    profiles = admission(plan, allowance, datetime.now(timezone.utc), mock=True)
    journal, out = tmp_path / "journal", tmp_path / "review"
    state = asyncio.run(execute(journal, plan, cases, profiles, MockClock(), httpx.MockTransport(send)))
    assert state["status"] == "completed" and len(calls) == 32
    assert all(row["provider"] == "freellm" for row in state["attempts"])
    assert export(journal, out, plan, cases, controls, boundary_controls=study.offline_controls)["reserved_tokens"] == 262144
    receipt = json.loads((out / "receipt.json").read_bytes())
    assert receipt["outcomes"]["candidate"]["all_received"]["exact_span_compliance"] == {
        "claim_outputs": 16, "all_claims_exact": 15, "offered_spans": 16, "exact_spans": 15,
    }
    assert receipt["outcomes"]["candidate"]["all_received"]["protocol_rejections"] == 1
    assert receipt["outcomes"]["original"]["reported_usage"]["total_tokens"] == 16 * 120
    parcel = json.loads((out / "per-case.json").read_bytes())["parcel-colour"]["trials"]
    accepted, rejected = sorted((row for row in parcel if row["policy"] == "candidate"), key=lambda row: row["repeat"])
    assert accepted["span_trace"]["validated_support"] == [{
        "kind": None, "spans": [{"id": "C1", "quote": study.PASSAGES["label"][2]}],
    }]
    assert rejected["span_trace"]["validated_support"] == []
    questions = [json.loads(line) for line in (out / "blinded-questions.jsonl").read_bytes().splitlines()]
    claims = [json.loads(line) for line in (out / "blinded-claims.jsonl").read_bytes().splitlines()]
    assert len(questions) == 32 and len(claims) == 31
    assert all(not {"case", "policy", "repeat", "attempt", "span_trace", "quality_criterion"}.intersection(row)
               for row in questions + claims)
    second = [row for row in questions if row["question"] == "When does the second item you listed open?"]
    assert len(second) == 4 and all(row["history"][-1]["speaker"] == "assistant" for row in second)
    with pytest.raises(FileExistsError):
        asyncio.run(execute(journal, plan, cases, profiles, MockClock(), httpx.MockTransport(send)))

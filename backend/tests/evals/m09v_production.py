"""Production-runtime adapter for the current-branch M-09V diagnostic.

The archived rig (``m09v.py``) reproduces the historical generation-only study
with ``HostedControlRetrieval``: comparison coverage off and the V1 answer
prompt. The current diagnostic must measure the runtime the product actually
serves, so this module supplies the production counterparts — the default
``RetrievalService`` comparison gate, the V2 answer instructions, and isolation
probes through the same service — while reusing the archived protocol, scoring
and checkpoint helpers unchanged.

Everything here is additive. The archived modules keep their historical
defaults (V1 prompt, gate off) byte for byte.
"""

import asyncio
import json
from time import perf_counter

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS
from tests.evals.adapters import SCOPE, FixtureEmbedding, Trace, corpus_store, fixtures, service, TracedRetrieval
from tests.evals.hosted_generation import (
    MAX_COMPLETION_TOKENS, MAX_REQUESTS, MAX_TOKENS, MODEL, SyntheticBoundary, payload_reservation,
)
from tests.evals.m09v import ControlTrace, case_record, label_attempts, summarize_arm
from tests.evals.protocol import ProtocolFixture
from tests.evals.run_eval import isolation_probes
from tests.evals.scoring import canonical, digest, require

RUNTIME = "production"
ANSWER_PROMPT = "v2"
STORES = ("offline", "atlas")


class ProductionRetrieval(TracedRetrieval):
    """The default retrieval service: the comparison coverage gate stays on."""

    _comparison_coverage = True
    _entity_clarification = True


class ProductionBoundary(SyntheticBoundary):
    """Authorize the V2 answer prompts and condensation requests production builds."""

    instructions = ANSWER_INSTRUCTIONS_V2

    def condensation(self, messages, **kwargs):
        require(messages[0]["content"] == CONDENSE_INSTRUCTIONS, "Unexpected condensation prompt")
        require(kwargs.get("temperature") == 0.0 and kwargs.get("max_completion_tokens") == 64,
                "Unexpected condensation parameters")
        return canonical({"model": MODEL, "messages": messages, **kwargs})


class ProductionTrace(ControlTrace):
    """Control trace that also records the exact condensation payload it emits."""

    instructions = ANSWER_INSTRUCTIONS_V2

    def __init__(self, collection, boundary, protocol, case_id, hosted=None, control=None):
        super().__init__(collection, boundary, protocol, case_id, hosted, control)
        self.condensation_payloads = []

    async def create(self, *, model, messages, **kwargs):
        try:
            if messages and messages[0]["content"] == CONDENSE_INSTRUCTIONS:
                payload = self.boundary.condensation(messages, **kwargs)
                self.condensation_payloads.append(payload)
                if self.hosted is None:
                    return await super().create(model=model, messages=messages, **kwargs)
                # The production runtime condenses follow-ups; the transport must be
                # able to dispatch that request rather than fail and fall back.
                result = await self.hosted.condense(self.case_id, payload)
                self.condensation.append({"messages_sha256": digest(canonical(messages)),
                                          "query": result.choices[0].message.content})
                return result
            require(messages[0]["content"] == self.instructions and self.payload is None,
                    "Unexpected or repeated answer prompt")
            self.payload = self.boundary.payload(self.case_id, self.rows, messages=messages, **kwargs)
            self.verify_pair()
            if self.hosted is None:
                return await Trace.create(self, model=model, messages=messages, **kwargs)
            self.prompt = "\n".join(message["content"] for message in messages)
            self.prompt_evidence = json.loads(messages[1]["content"])["evidence"]
            # A condensed follow-up prompt is the model's own text, so the control's
            # bytes cannot be its expectation; the runtime's payload is.
            expected = self.payload if self.condensation else self.control.payload
            return await self.hosted.create(case_id=self.case_id, rows=self.rows, expected_payload=expected,
                                            model=model, messages=messages, **kwargs)
        except ValueError as exc:
            self.error = str(exc)
            raise

    def verify_pair(self):
        """Compare against the control where the comparison is well defined.

        Condensation is a model output: the follow-up prompt and the retrieval it
        drives are derived from that text, so they cannot equal the deterministic
        offline control. What must match is the condensation request itself; the
        frame claims are only made for cases the runtime answers without one.
        """
        if self.control is None:
            return
        live, frozen = self.snapshot(), self.control.snapshot()
        require([item["messages_sha256"] for item in live["condensation"]] ==
                [item["messages_sha256"] for item in frozen["condensation"]],
                "Paired condensation prompts differ")
        if live["condensation"]:
            require(self.payload is not None, "Follow-up produced no answer prompt")
            return
        require(live == frozen, "Candidate/routing/prompt mismatch in paired control")
        require(self.payload == self.control.payload, "Paired request bytes differ")


def runtime_identity():
    """What pins this diagnostic to the production runtime."""
    require(ProductionRetrieval._comparison_coverage is True, "The production comparison gate is disabled")
    require(ProductionRetrieval._entity_clarification is True,
            "The production entity clarification gate is disabled")
    require(ProductionTrace.instructions is ANSWER_INSTRUCTIONS_V2
            and ProductionBoundary.instructions is ANSWER_INSTRUCTIONS_V2, "The production prompt is not selected")
    return {"retrieval": RUNTIME, "comparison_coverage": True, "answer_prompt": ANSWER_PROMPT,
            "answer_instructions_sha256": digest(ANSWER_INSTRUCTIONS_V2.encode())}


def payload_tokens(payload):
    """The exact reservation for one generated request, from its own payload.

    The transport charges the full wire body plus the completion cap and chat
    framing (``hosted_generation.payload_reservation``), so the reservation is
    derived from the payload the runtime actually emits rather than from an
    estimate of how much longer the instruction text became.
    """
    require(json.loads(payload).get("model") is not None, "Payload lost its model")
    return payload_reservation(payload)


def requests_for(trace):
    """Every request this case actually generated: one answer, plus any condensation."""
    payloads = [trace.payload] if trace.payload is not None else []
    payloads.extend(trace.condensation_payloads)
    return payloads


def reservation(traces):
    """Exact dispatch reservation from the payloads the runtime generated.

    Cases the production runtime answers without a completion (clarification or
    retrieval abstention) contribute nothing, so a case count is never assumed to
    equal a request count.
    """
    requests, tokens, per_case = 0, 0, {}
    for case_id, trace in traces.items():
        payloads = requests_for(trace)
        if not payloads:
            continue
        per_case[case_id] = {"requests": len(payloads), "reserved_tokens": sum(map(payload_tokens, payloads)),
                             "dispatched": trace.payload is not None,
                             "condensed": len(trace.condensation_payloads)}
        requests += len(payloads)
        tokens += per_case[case_id]["reserved_tokens"]
    return {"requests": requests, "reserved_tokens": tokens, "per_case": per_case}


def dispatch_order(traces):
    """Case ids that pass the answer prompt, in corpus order."""
    return [case_id for case_id, trace in traces.items() if trace.payload is not None]


async def evaluate_arm(corpus, boundary, *, hosted=None, controls=None, store="offline", deadline=None,
                       journal=None):
    """Evaluate one arm through the production runtime on the frozen corpus."""
    require(store in STORES, f"Unknown store: {store}")
    embedding, protocol = FixtureEmbedding(), ProtocolFixture("v2")
    chunks, records = await fixtures(corpus["evidence"], embedding)
    rows = list(journal.runs[journal.run_number - 1]["cases"]) if journal else []
    committed = {row["id"] for row in rows}
    run_number = journal.run_number if journal else None
    traces = {}
    engine, failure = None, None
    async with corpus_store(store, chunks, records, embedding.dimensions) as (collection, registry, engine):
        for case in corpus["cases"]:
            case_id = case["id"]
            if case_id in committed:
                continue
            trace = ProductionTrace(collection, boundary, protocol, case_id, hosted,
                                    controls[case_id] if controls else None)
            traces[case_id] = trace
            rag = service(trace, registry, embedding, hosted or protocol, service_type=ProductionRetrieval)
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
            row["dispatched"] = trace.payload is not None
            row["condensation_requests"] = len(trace.condensation_payloads)
            row["answer_prompt"] = ANSWER_PROMPT
            rows.append(row)
            if journal and row["dispatched"]:
                journal.commit_case(row)
            if row["isolation_violations"]:
                failure = {"case_id": case_id, "reason": "Isolation violation"}
                break
            if hosted and hosted.budget.consecutive_failures >= 2:
                failure = {"case_id": case_id, "reason": "Stopped after two consecutive failures"}
                break
        # The isolation probes run through the same production service as the cases.
        probe_trace = Trace(collection, protocol)
        probe_rag = service(probe_trace, registry, embedding, protocol, service_type=ProductionRetrieval)
        probes = await isolation_probes(probe_rag, probe_trace, chunks)

    arm = summarize_arm(corpus, rows, probes, engine, failure)
    arm["condensation_attempts"] = [attempt for attempt in (hosted.attempts if hosted else [])
                                    if attempt.get("condensation")]
    if journal and arm["complete"] and not arm["isolation_failures"]:
        journal.commit_probes(probes)
    return arm, traces


def campaign_limits(reservation_result, arms=2):
    """The tightest campaign caps that still admit the measured payloads."""
    return {"max_requests": reservation_result["requests"] * arms,
            "max_tokens": reservation_result["reserved_tokens"] * arms}


def _prompt_evidence(row):
    data = row.get("prompt_data") or {}
    evidence = data.get("evidence") if isinstance(data, dict) else None
    return [(entry["filename"], entry.get("page_start"), entry["text"]) for entry in evidence or []]


def frame_difference(gate_off, production):
    """Exactly what differs between the historical and the production runtime."""
    historical = {row["id"]: row for row in gate_off["cases"]}
    difference = {}
    for row in production["cases"]:
        before = historical.get(row["id"])
        if before is None:
            difference[row["id"]] = {"missing_in_gate_off": True}
            continue
        fields = {}
        for key in ("ranked", "candidates", "routed_filenames", "condensation", "state", "abstention_reason",
                    "answer_prompt_sha256", "retrieval_abstained"):
            if before.get(key) != row.get(key):
                fields[key] = {"gate_off": before.get(key), "production": row.get(key)}
        if _prompt_evidence(before) != _prompt_evidence(row):
            fields["prompt_evidence"] = {"gate_off": [entry[0] for entry in _prompt_evidence(before)],
                                         "production": [entry[0] for entry in _prompt_evidence(row)]}
        if fields:
            difference[row["id"]] = fields
    return {"cases": difference, "gate_off_complete": gate_off["complete"],
            "production_complete": production["complete"]}

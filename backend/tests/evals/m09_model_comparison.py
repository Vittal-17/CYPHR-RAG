"""Five-model development study using the existing scoped replay and paired journal."""

import argparse
import asyncio
import json
import os
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path
from random import SystemRandom
from secrets import token_hex
from types import SimpleNamespace

import httpx

from app.domains.chat_answers import CONDENSE_INSTRUCTIONS, Evidence
from app.domains.evidence_first import EvidenceFirstAnswers
from app.domains.freellm_beta import retry_after
from app.domains.retrieval import MAX_COMPLETION_TOKENS, resolve_document_scope
from provider_privacy import DESTINATIONS
from tests.evals import m09r2a_paired as paired
from tests.evals.adapters import ROOT, SCOPE, FixtureEmbedding, Trace, corpus_store, fixtures, service
from tests.evals.m08r2a_full_study import StudyJournal, StudyWire, twin_text, wire_body
from tests.evals.m08r2a_model_dev import FIXTURE, completion_from_wire, history_for
from tests.evals.m08r2a_model_wire import PROVIDERS, MockClock, MockWire, RunStopped, response_data, usage_record
from tests.evals.m08r2a_preflight import LiveClock, check_meter, client_for, private_parent, quota_headers
from tests.evals.m09r2b_paired import CASES, PASSAGES, CandidateCase
from tests.evals.m09v_checkpoint import atomic_write, checkpoint_lock, timestamp
from tests.evals.protocol import completion
from tests.evals.scoring import canonical, digest, require, unique_keys

DIRECTORY = ROOT / "docs/remediation/M-08-M-09-CLOSURE-01/model-comparison"
QUALIFICATION = DIRECTORY.parent / "qualification/VERIFICATION.json"
POLICY = EvidenceFirstAnswers()
PRIVATE = ROOT.parent / ".m09-model-comparison-private"
SCHEMA = "cyphr-m09-five-model-development-v1"
MODELS = {
    "gemini-lite": ("gemini", "gemini-3.5-flash-lite"),
    "gemini-flash": ("gemini", "gemini-3.8-flash"),
    "oss-20b": ("groq", "openai/gpt-oss-20b"),
    "oss-120b": ("groq", "openai/gpt-oss-120b"),
    "free-ai": ("freellm", "free-ai"),
}
ORACLES = ("dry-entity", "probe-cold", "french-cover", "gate-discovery", "combined-tray-count", "drawer-paraphrase")
EXPECTED_SCOPES = {"gemini": "free-project", "groq": "free-organization", "freellm": "same-public-ip"}
CEILINGS = {
    "groq": {"rpm": 30, "tpm": 8000, "balance_requests": 1000, "balance_tokens": 200000},
    "freellm": {"rpm": 60, "tpm": None, "balance_requests": 10000, "balance_tokens": 10000000},
}
MANIFEST = DIRECTORY / "MANIFEST.json"
KEY_VARS = {"gemini": "GEMINI_EVAL_API_KEY", "groq": "GROQ_EVAL_API_KEY"}

# Additional controls use the already authored fictional paired-study sources.
CONTROLS = (
    ("irrelevant-property", "abstention", "What is the catalogue number on the violet parcel label?",
     (), ("label",), (), "The label colour does not establish a catalogue number."),
    ("wrong-component", "abstention", "At what time does the copper flap close?",
     (), ("copper", "silver"), (), "Opening times do not establish a closing time."),
    ("drawer-paraphrase", "retrieval", "When can I open the thermal compartment?",
     (("user", "The operator calls the thermal compartment a drawer."),),
     ("drawer", *(f"drawer-check-{index}" for index in range(6))), ("drawer",),
     "Unlatch after the chamber reaches ambient temperature. Inspection checks do not give the operating threshold."),
)


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def integrity():
    record = read_json(QUALIFICATION)
    protected = record["protected_sha256"]
    candidate = record["source_and_archive_integrity"]["candidate_sha256"]
    require(len(protected) == 26 and len(candidate) == 41
            and all(digest((ROOT / path).read_bytes()) == sha for path, sha in (protected | candidate).items()),
            "Qualified candidate or protected artifact changed")
    return protected, candidate


class MissingVector(ValueError):
    pass


class ArchivedInputs(FixtureEmbedding):
    provider_id = "jina"
    model_id = PROVIDERS["embedding"][2]

    def __init__(self):
        paired.archived_report()
        envelope = read_json(paired.ARCHIVE / "journal.json")
        state = envelope["state"]
        require(digest(canonical(state)) == envelope["sha256"] == paired.JOURNAL_SHA
                and state["status"] == "completed", "Archived development journal changed")
        self.cache = {}
        for row in state["attempts"]:
            if row["role"] == "generation":
                continue
            number = row["attempt"]
            request = (paired.ARCHIVE / f"{number:03d}.request.bin").read_bytes()
            reply = (paired.ARCHIVE / f"{number:03d}.response.json").read_bytes()
            require(digest(request) == row["request_sha256"] and digest(reply) == row["saved_sha256"],
                    "Archived utility or Jina artifact changed")
            self.cache[row["role"], digest(request), row["case"]] = json.loads(reply, object_pairs_hook=unique_keys)

    async def vector(self, purpose, text):
        body = {"model": self.model_id, "dimensions": self.dimensions, "task": "retrieval." + purpose,
                "input": text if purpose == "query" else [text]}
        result = self.cache.get((purpose, digest(canonical(body)), None))
        if result is None and purpose == "query":
            # Old query rows record the case while replay keys identify exact request text.
            matches = [cached for (role, sha, _), cached in self.cache.items()
                       if (role, sha) == (purpose, digest(canonical(body)))]
            if matches:
                require(all(row == matches[0] for row in matches), "Inconsistent archived vectors")
                result = matches[0]
        if result is None:
            raise MissingVector(text)
        return result["data"][0]["embedding"]

    async def embed_query(self, text):
        self.queries.append(text)
        return await self.vector("query", text)

    def utility(self, case, messages):
        request = {"model": PROVIDERS["utility"][2], "messages": messages, "temperature": 0.0,
                   "include_reasoning": False, "max_completion_tokens": 64}
        return self.cache.get(("r1", digest(canonical(wire_body("r1", request))), case))


class Capture(EvidenceFirstAnswers):
    def prepare(self, original, history, routing, evidence):
        request = super().prepare(original, history, routing, evidence)
        self.captured = (routing, evidence, request)
        return request


async def gather_inputs(labels, corpus, archived=None):
    embedding = archived or FixtureEmbedding()
    chunks, records = await fixtures(corpus, FixtureEmbedding())
    for row in chunks:
        if archived:
            key = row["chunk_id"]
            row["embedding"] = await archived.vector("passage", row["text"] if key in corpus else twin_text(key))
            row["embedding_provider"] = archived.provider_id
            if row["embedding_model"] != "wrong-embedding":
                row["embedding_model"] = archived.model_id
    async with corpus_store("offline", chunks, records, embedding.dimensions) as (collection, registry, metadata):
        for label in labels:
            policy = Capture()
            policy.captured = None
            question, history = label["question"], history_for(label)
            utility = []

            async def query(text):
                searches.append(text)
                return embedding.encode(text)

            searches = []
            if archived:
                archived.queries = searches
            else:
                embedding.embed_query = query

            async def create(*, messages, **options):
                if messages[0]["content"] != CONDENSE_INSTRUCTIONS:
                    require(policy.captured[-1].messages == messages, "Answer prompt bytes changed")
                    return completion('{"state":"abstain"}')
                saved = archived.utility(label["key"], messages) if archived else None
                utility.append({"prompt_sha256": digest(canonical(messages)), "archived_completion": saved is not None})
                return completion_from_wire(saved) if saved else completion(None, refusal="Offline fixture utility")

            model = SimpleNamespace(model_id="generation-capture", create=create)
            trace = Trace(collection, model)
            rag = service(trace, registry, embedding, model, answer_policy=policy)
            try:
                answer = await rag.generate_chat_response(question, **SCOPE, chat_history=history, structured=True)
            except MissingVector:
                yield label, None, {"engine": metadata, "query_path": searches, "disposition": "archive_vector_missing"}
                continue
            routing, evidence, request = policy.captured or (resolve_document_scope(
                question, history, [row["filename"] for row in corpus.values()]), {}, None)
            packed = [item.citation.chunk_id for item in evidence.values()]
            admitted = [row["chunk_id"] for row in trace.candidates]
            selected = {e.citation.filename for e in evidence.values()}
            require(set(admitted + packed) <= corpus.keys()
                    and not set(admitted + packed).intersection(label.get("excluded", []))
                    and not set(routing.exclude).intersection(selected)
                    and (not routing.include or selected <= set(routing.include)), "Synthetic source isolation violation")
            trace_data = {"engine": metadata, "embedding": embedding.model_id, "utility": utility, "query_path": searches,
                          "route": vars(routing), "admitted": admitted, "packed": packed,
                          "disposition": "dispatch" if request else answer.abstention_reason or answer.state}
            if not request:
                yield label, None, trace_data
                continue
            yield label, (routing, evidence, request), trace_data


def study_case(label, items, corpus):
    routing, evidence, request = items
    pages = {(corpus[key]["doc_id"], corpus[key]["page"]) for key in label["required"]}
    label = {**label, "review_history": history_for(label)}
    return CandidateCase(label, {"candidate": {"messages": request.messages}}, evidence, pages, routing.include, {}, request)


async def prepare_cases():
    archive = ArchivedInputs()
    data = read_json(ROOT / FIXTURE)
    corpus = {}
    pages = Counter()
    for key, (doc, filename, text) in data["passages"].items():
        pages[doc] += 1
        corpus[key] = {"doc_id": doc, "filename": filename, "text": text, "page": pages[doc]}
    cases, traces, inputs, controls = {}, {}, {}, {}

    async def collect(labels, rows, archived=None):
        async for label, result, trace in gather_inputs(labels, rows, archived):
            key = label["key"]
            if result:
                cases[key] = study_case(label, result, rows)
                inputs[key] = rows, result[0]
                traces[key] = trace
            else:
                controls[key] = trace

    # Keep the archived matched identifier and polarity cases. A redundant
    # topic switch leaves one slot for a controlled insufficient RAG context.
    await collect([row for row in data["cases"] if row["key"] != "dry-switch"], corpus, archive)
    paired_rows = {key: {"doc_id": key, "filename": filename, "text": text, "page": page}
                   for key, (filename, page, text) in {
                       **PASSAGES,
                       "drawer": ("Cabinet Manual.pdf", 1, "Once the chamber reaches ambient temperature, unlatch the drawer."),
                       **{f"drawer-check-{index}": (f"Inspection Card {index}.pdf", 1,
                           f"Log checklist {index} if the thermal compartment is already open during inspection.")
                          for index in range(6)},
                   }.items()}
    for key, group, question, history, scope, required, criterion in CASES + CONTROLS:
        label = {"key": key, "group": group, "question": question, "history": history, "required": required,
                 "criterion": criterion, "state": "answer" if required else "abstain"}
        # Each fixture represents a small study KB. Keep the explicitly excluded document registered.
        keys = (*scope, "kestrel") if key == "excluded-annex" else scope
        rows = {name: paired_rows[name] for name in keys}
        await collect([label], rows)

    return cases, traces, inputs, controls


def request_body(arm, messages):
    provider, model = MODELS[arm]
    body = {"model": model, "messages": messages, "temperature": 0.2, "stream": False}
    body["max_completion_tokens" if provider == "groq" else "max_tokens"] = MAX_COMPLETION_TOKENS
    if provider in {"groq", "gemini"}:
        body["reasoning_effort"] = "low"
    if provider == "groq":
        body["include_reasoning"] = False
    return body


def oracle_for(actual, corpus, routing):
    needed = set(actual.label["required"])
    packed = [item.citation.chunk_id for item in actual.evidence.values()]
    # Preserve each present source's relative order. Add missing authorized
    # sources in fixture order without changing the question or history.
    keys = [key for key in packed if key in needed] + [key for key in corpus if key in needed and key not in packed]
    evidence = {f"C{index}": Evidence.from_row(f"C{index}", {**SCOPE, **corpus[key], "chunk_id": key}, SCOPE)
                for index, key in enumerate(keys, 1)}
    names = {entry.citation.filename for entry in evidence.values()}
    require(needed == set(keys) and keys and (not routing.include or names <= set(routing.include))
            and not names.intersection(routing.exclude), "Oracle exceeds authorized source scope")
    request = POLICY.prepare(actual.label["question"], history_for(actual.label), routing, evidence)
    before, after = (json.loads(prepared.messages[1]["content"]) for prepared in (actual.request, request))
    require(actual.request.messages[0] == request.messages[0]
            and {**before, "evidence": after["evidence"]} == after, "Oracle changed more than evidence")
    return replace(actual, label={**actual.label, "state": actual.label["corpus_state"]},
                   evidence=evidence, request=request, bodies={"candidate": {"messages": request.messages}})


def model_order(index):
    # Odd-sized Williams square. Reversing the second five rows balances
    # immediate order effects as well as position over each 10 prompt frames.
    order = [(index + offset) % len(MODELS) for offset in (0, 1, 4, 2, 3)]
    if index % 10 >= 5:
        order.reverse()
    arms = tuple(MODELS)
    return [arms[position] for position in order]


def blocks(actual):
    # Keep both evidence conditions for each oracle question in the same
    # quota window; distribute those questions evenly over the three blocks.
    remaining = iter(key for key in actual if key not in ORACLES)
    for wave in range(3):
        keys = [*ORACLES[wave * 2:wave * 2 + 2], *(next(remaining) for _ in range(6))]
        frames = []
        for repeat, ordered in ((1, keys), (2, list(reversed(keys)))):
            for key in ordered:
                kinds = ["actual", "oracle"] if key in ORACLES else ["actual"]
                if key in ORACLES and (repeat + ORACLES.index(key)) % 2 == 0:
                    kinds.reverse()
                frames.extend((key, kind, repeat) for kind in kinds)
        yield frames


def reservations(trials, field):
    return {scope: {"requests": sum(row[field] == scope for row in trials),
                    "input": sum(row["input_reserve"] for row in trials if row[field] == scope),
                    "output": sum(row["output_reserve"] for row in trials if row[field] == scope),
                    "total": sum(row["reserved_tokens"] for row in trials if row[field] == scope)}
            for scope in dict.fromkeys(row[field] for row in trials)}


async def prepare():
    protected, candidate = integrity()
    actual, traces, inputs, controls = await prepare_cases()
    require(len(actual) == 24 and set(ORACLES) <= actual.keys(), "Development sample changed")
    require(set(actual["drawer-paraphrase"].label["required"]).isdisjoint(traces["drawer-paraphrase"]["packed"]),
            "The controlled packing gap is absent")
    for key, case in actual.items():
        case.label["corpus_state"] = case.label["state"]
        required = set(case.label["required"])
        available = required.intersection(traces[key]["packed"])
        if required and not available:
            case.label["state"] = "abstain"
        traces[key].update(corpus_state=case.label["corpus_state"], context_state=case.label["state"],
                           required=sorted(required), required_packed=sorted(available))
    cases = {(key, "actual"): case for key, case in actual.items()}
    cases.update({(key, "oracle"): oracle_for(actual[key], *inputs[key]) for key in ORACLES})
    trials, waves = [], []
    for wave, frames in enumerate(blocks(actual), 1):
        start = len(trials)
        for index, (key, kind, repeat) in enumerate(frames):
            case = cases[key, kind]
            for arm in model_order(index + (wave - 1) * 20):
                provider, model = MODELS[arm]
                messages = case.request.messages
                raw = canonical(request_body(arm, messages))
                # Conservative local byte proxy with framing slack, never
                # advertised as a verified hosted token count.
                reserved_input = len(raw) + 512
                trials.append({"wave": wave, "case": key, "context": kind, "repeat": repeat, "arm": arm,
                               "provider": provider, "model": model, "endpoint": DESTINATIONS[provider].endpoint,
                               "messages_sha256": digest(canonical(messages)), "request_sha256": digest(raw),
                               "request_bytes": len(raw), "input_reserve": reserved_input,
                               "output_reserve": MAX_COMPLETION_TOKENS,
                               "reserved_tokens": reserved_input + MAX_COMPLETION_TOKENS})
        block = trials[start:]
        budget = reservations(block, "provider")
        require(len(block) == 100 and budget["groq"]["total"] <= CEILINGS["groq"]["balance_tokens"]
                and all(row["reserved_tokens"] <= CEILINGS["groq"]["tpm"] for row in block),
                "Quota window cannot admit the sealed plan")
        waves.append({"wave": wave, "first": start + 1, "last": len(trials), "by_provider": budget,
                      "by_model": reservations(block, "arm")})
    require(len(trials) == 300 and len({(r["case"], r["context"], r["arm"], r["repeat"]) for r in trials}) == 300,
            "Invalid comparative coverage")
    plan = {"schema": SCHEMA, "source_sha256": digest(Path(__file__).read_bytes()),
            "protected_sha256": protected, "candidate_sha256": candidate,
            "archived_development_journal_sha256": paired.JOURNAL_SHA, "oracle_cases": list(ORACLES),
            "limits": {"attempts": 300, "retries": 0, "authorized_spend": 0, "concurrency": 1,
                       "embedding_calls": 0, "utility_calls": 0, "other_provider_calls": 0,
                       "input_reserve": sum(t["input_reserve"] for t in trials),
                       "output_reserve": sum(t["output_reserve"] for t in trials),
                       "reserved_tokens": sum(t["reserved_tokens"] for t in trials),
                       "minimum_start_gap_seconds": 2, "attempt_seconds": 45, "connect_seconds": 10,
                       "read_seconds": 45, "absolute_execution_seconds": 7200,
                       "max_request_bytes": max(t["request_bytes"] for t in trials),
                       "max_response_bytes": 131072, "max_run_artifact_bytes": 32 * 1024 * 1024},
            "waves": waves, "schedule": trials, "by_provider": reservations(trials, "provider"),
            "by_model": reservations(trials, "arm"), "actual_retrieval": traces, "offline_controls": controls,
            "oracle_evidence": {key: [item.citation.chunk_id for item in cases[key, "oracle"].evidence.values()]
                                for key in ORACLES}}
    return plan, cases


def wave_trials(plan, wave):
    return [row for row in plan["schedule"] if row["wave"] == wave]


def wave_plan(plan, wave):
    trials = wave_trials(plan, wave)
    window = plan["waves"][wave - 1]
    balances = {provider: {**row, "tokens": row["total"]} for provider, row in window["by_provider"].items()}
    return {**plan, "schedule": trials, "required_balances": balances,
            "quota_planning_ceilings": CEILINGS,
            "limits": {**plan["limits"], "attempts": len(trials), "requests_by_role": {"generation": len(trials)},
                       "reserved_tokens": sum(row["reserved_tokens"] for row in trials)}}


def quota_profiles(plan, allowances, now):
    require(set(allowances) == EXPECTED_SCOPES.keys(), "Free-only quota evidence required for each scope")
    profiles = {}
    for provider, scope in EXPECTED_SCOPES.items():
        local, needed = allowances[provider], plan["required_balances"][provider]
        ceiling = CEILINGS.get(provider, {})
        require(local["scope"] == scope and all(local[key] is True for key in (
            "free_only", "no_paid_overage", "shared_usage_accounted_for", "model_and_shared_limits_checked")),
            "Unverified free-only quota scope")
        limits = {key: local[key] for key in ("rpm", "tpm", "input_tpm", "output_tpm")}
        require(type(limits["rpm"]) is int and limits["rpm"] > 0
                and all(value is None or type(value) is int and value > 0 for value in limits.values())
                and (provider != "gemini" or limits["input_tpm"] is not None), "Invalid rolling quota limits")
        for key, value in limits.items():
            upper = ceiling.get(key)
            if upper is not None:
                limits[key] = upper if value is None else min(upper, value)
        require(all(limits[key] is None or row[field] <= limits[key]
                    for row in plan["schedule"] if row["provider"] == provider
                    for key, field in (("tpm", "reserved_tokens"), ("input_tpm", "input_reserve"),
                                       ("output_tpm", "output_reserve"))), "Single request exceeds current quota")
        discover = provider == "freellm"
        first = next(row for row in plan["schedule"] if row["provider"] == provider)
        requests = 1 if discover else local["requests_remaining"]
        tokens = first["reserved_tokens"] if discover else local["total_tokens_remaining"]
        require(type(requests) is int and type(tokens) is int and (discover or (
            requests >= needed["requests"] and tokens >= needed["total"])),
            "The next block exceeds verified remaining daily allowances")
        start, deadline = (timestamp(local[key]) for key in ("valid_from_utc", "valid_until_utc"))
        require(start <= now < deadline, "Quota evidence is outside its declared window")
        deadline = min(deadline, now + timedelta(seconds=plan["limits"]["absolute_execution_seconds"]))
        valid_ms = int((deadline - now).total_seconds() * 1000)
        require(valid_ms >= 60000, "Insufficient execution time in the quota window")
        profiles[provider] = {**limits, "balance_requests": min(requests, ceiling.get("balance_requests", requests)),
                              "balance_tokens": min(tokens, ceiling.get("balance_tokens", tokens)),
                              "valid_until_ms": valid_ms, "valid_until_utc": deadline.isoformat(),
                              "discover": discover}
    return profiles


def provider_projection(raw, provider, model):
    payload = json.loads(raw, object_pairs_hook=unique_keys)
    # Gemini can return an output block with no message. Preserve the finish
    # signal for application refusal validation and keep the native body intact.
    choices = payload.get("choices")
    if provider == "gemini" and isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict):
        choice = choices[0]
        if choice.get("finish_reason") == "content_filter" and not choice.get("message"):
            choice["message"] = {}
    result, usage = response_data(canonical(payload), "generation", model)
    return result, usage


class ComparisonWire(StudyWire):
    def __init__(self, plan, journal, profiles, clock, client, auth):
        super().__init__(plan, journal, profiles, clock, client, auth, [], {})
        self.disabled = journal.state["disabled"]

    def bound(self, stage, role, body):
        trial = self.current
        raw = canonical(body)
        require(stage == role == "generation" and body["model"] == trial["model"]
                and trial["endpoint"] == DESTINATIONS[trial["provider"]].endpoint
                and digest(raw) == trial["request_sha256"] and len(raw) == trial["request_bytes"],
                "Unsealed comparative request")
        return (trial["provider"], trial["endpoint"], trial["model"], raw,
                trial["input_reserve"], trial["output_reserve"], len(raw) + 512)

    async def send(self, trial, body):
        self.current = trial
        if trial["provider"] in self.disabled or trial["arm"] in self.disabled:
            return
        await MockWire.post(self, "generation", "generation", body, None, case=trial["case"], arm=trial["arm"])
        row = self.ledger[-1]
        if "comparison_failure" in row:
            row["outcome"] = row["comparison_failure"]
        self.journal.save()

    def reject(self, row, failure, scope=None):
        row["comparison_failure"] = failure
        if scope:
            self.disabled[scope] = failure

    async def exchange(self, row, raw, _payload, model, balance):
        limits = self.plan["limits"]
        row.update({key: self.current[key] for key in ("wave", "context", "repeat", "messages_sha256")})
        start = row["start_ms"] = self.clock.now
        row["start_utc"] = datetime.now(timezone.utc).isoformat()
        self.journal.exact(row, "request", raw)
        self.journal.save()
        if self.journal.state["mode"] == "live":
            edge = datetime.now(timezone.utc) + timedelta(seconds=limits["attempt_seconds"])
            if any(edge >= timestamp(profile["valid_until_utc"]) for profile in self.profiles.values()):
                self.stop("quota_window_expiry")
        provider = row["provider"]
        headers = {"Authorization": self.auth[provider], "Content-Type": "application/json",
                   "Accept-Encoding": "identity"}
        self.client.cookies.clear()
        try:
            async with asyncio.timeout(limits["attempt_seconds"]):
                async with self.client.stream("POST", row["endpoint"], headers=headers, content=raw) as response:
                    row["http_status"] = status = response.status_code
                    observed = quota_headers(response, provider, row)
                    require(response.headers.get("content-encoding", "identity").lower() == "identity",
                            "Encoded provider response")
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        require(len(content) + len(chunk) <= limits["max_response_bytes"], "Response too large")
                        content.extend(chunk)
                    captured = bytes(content)
                    self.journal.exact(row, "raw-response", captured)
                    self.journal.save()
                    if status != 200:
                        if status == 429:
                            row["retry_after_seconds"] = retry_after(response.headers.get("Retry-After"))
                        self.reject(row, "rate_limited" if status == 429 else "http_failure",
                                    row["arm"] if status in {400, 404, 422} else provider)
                        return None
                    return self.project(row, captured, model, observed, balance)
        finally:
            row["elapsed_ms"] = max(0, self.clock.now - start)

    def project(self, row, captured, model, observed, balance):
        provider = row["provider"]
        try:
            data, usage = provider_projection(captured, provider, model)
        except (ValueError, TypeError, AttributeError, RecursionError):
            data, usage = None, None
            try:
                parsed = json.loads(captured, object_pairs_hook=unique_keys)
                if parsed.get("model") == model:
                    usage = usage_record(parsed, "generation")
            except (ValueError, TypeError, AttributeError, RecursionError):
                pass
            self.reject(row, "provider_envelope_failure", row["arm"] if usage is None else None)
        row["usage"] = usage
        if data:
            choice = data["choices"][0]
            row.update(provider_model=data["model"], finish_reason=choice["finish_reason"],
                       provider_refusal=bool(choice["message"]["refusal"]))
        try:
            if usage is None:
                raise RunStopped("usage_missing_or_inconsistent")
            if not usage["total_tokens"]:
                row["usage_zero_unverified"] = True
            details = {"reasoning_tokens": usage["reasoning_tokens"] or 0}
            check_meter({"inputs": row["input_reserve"], "outputs": row["output_reserve"]},
                        {"usage": {"prompt_tokens": usage["input_tokens"], "completion_tokens": usage["output_tokens"],
                                   "total_tokens": usage["total_tokens"], "completion_tokens_details": details}},
                        balance, None)
            if provider in CEILINGS:
                super().settle_quota(provider, observed, row, balance)
        except RunStopped as error:
            row["meter_status"] = str(error)
            self.disabled[provider] = str(error)
        except ValueError:
            row["meter_status"] = "quota_headers_unverified"
            self.disabled[provider] = row["meter_status"]
        return data


async def execute(directory, plan, cases, profiles, *, wave, auth, manifest_sha256, transport=None,
                  quota_windows=None, prior_disabled=None, authorized=False):
    live = transport is None
    if live:
        require(authorized and directory == PRIVATE / f"wave-{wave}", "Explicit live authority and journal required")
        transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0)
    else:
        require(not authorized and isinstance(transport, httpx.MockTransport),
                "Only the exact live or mock transport is permitted")
    clock = LiveClock() if live else MockClock()
    private_parent(directory)
    directory.mkdir(mode=0o700)
    with checkpoint_lock(directory):
        state = {"schema": SCHEMA, "wave": wave, "manifest_sha256": manifest_sha256, "quota_windows": quota_windows,
                 "mode": "live" if live else "mock", "status": "running", "stop_reason": None,
                 "started_utc": datetime.now(timezone.utc).isoformat(), "attempts": [], "completed_cases": [],
                 "remaining": {key: {"requests": profile["balance_requests"], "tokens": profile["balance_tokens"]}
                               for key, profile in profiles.items()}, "disabled": dict(prior_disabled or {})}
        journal = StudyJournal(directory, state, plan["limits"]["max_run_artifact_bytes"])
        journal.save()
        try:
            timeout = max(0, min(row["valid_until_ms"] for row in profiles.values()) / 1000)
            async with asyncio.timeout(timeout), client_for(transport, plan["limits"]) as client:
                wire = ComparisonWire(plan, journal, profiles, clock, client, auth)
                for trial in plan["schedule"]:
                    if live:
                        edge = datetime.now(timezone.utc) + timedelta(seconds=plan["limits"]["attempt_seconds"])
                        if any(edge >= timestamp(profile["valid_until_utc"]) for profile in profiles.values()):
                            raise RunStopped("quota_window_expiry")
                    case = cases[trial["case"], trial["context"]]
                    await wire.send(trial, request_body(trial["arm"], case.request.messages))
            state["status"] = "completed" if len(state["attempts"]) == len(plan["schedule"]) and not state["disabled"] else "partial"
        except RunStopped as error:
            journal.stop(str(error))
        except TimeoutError:
            journal.stop("deadline_or_allowance_expiry")
        except BaseException:
            journal.stop("incomplete_exit")
            raise
        finally:
            state["finished_utc"] = datetime.now(timezone.utc).isoformat()
            journal.save()
    return state


def private_read(path, cap=32 * 1024 * 1024):
    private_parent(path)
    require(not path.is_symlink() and path.stat().st_uid == os.getuid() and path.is_file()
            and path.stat().st_mode & 0o077 == 0 and path.stat().st_size <= cap, "Unsafe private study file")
    return path.read_bytes()


def checked_journal(directory, manifest_sha, wave):
    envelope = json.loads(private_read(directory / "journal.json"), object_pairs_hook=unique_keys)
    state = envelope["state"]
    require(digest(canonical(state)) == envelope["sha256"] and state["schema"] == SCHEMA
            and state["manifest_sha256"] == manifest_sha and state["wave"] == wave, "Journal seal mismatch")
    return state


def live_wave(wave, approved_sha, plan, cases):
    manifest_sha = digest(canonical(plan))
    require(approved_sha == manifest_sha and 1 <= wave <= 3, "Exact owner-authorized manifest is required")
    parent = PRIVATE
    require(parent.is_dir() and not parent.is_symlink(), "Missing private study directory")
    allowance = json.loads(private_read(parent / f"allowance-{wave}.json", 16384), object_pairs_hook=unique_keys)
    require(allowance["manifest_sha256"] == approved_sha and allowance["wave"] == wave,
            "Owner quota record does not match the approved wave")
    now = datetime.now(timezone.utc)
    issued, expires = (timestamp(allowance[key]) for key in ("approval_utc", "approval_expiry_utc"))
    require(issued <= now < expires <= issued + timedelta(hours=72), "The bounded campaign authorization expired")
    bounds = allowance["providers"]
    windows = {provider: {key: row[key] for key in ("valid_from_utc", "valid_until_utc")}
               for provider, row in bounds.items()}
    disabled = {}
    if wave > 1:
        previous = checked_journal(parent / f"wave-{wave - 1}", approved_sha, wave - 1)
        require(previous["mode"] == "live" and previous["status"] in ("completed", "partial")
                and previous["quota_windows"]["approval_utc"] == allowance["approval_utc"]
                and previous["quota_windows"]["approval_expiry_utc"] == allowance["approval_expiry_utc"]
                and all(timestamp(windows[key]["valid_from_utc"]) >=
                        timestamp(previous["quota_windows"][key]["valid_until_utc"]) for key in EXPECTED_SCOPES),
                "Previous wave or distinct provider quota windows are unverified")
        # A quota rejection can clear in a new, independently verified window.
        # Never reattempt a persistent endpoint, envelope or metering failure.
        disabled = {key: reason for key, reason in previous["disabled"].items() if reason != "rate_limited"}
    scoped = wave_plan(plan, wave)
    profiles = quota_profiles(scoped, bounds, now)
    for profile in profiles.values():
        profile["valid_until_utc"] = min(timestamp(profile["valid_until_utc"]), expires).isoformat()
        profile["valid_until_ms"] = int((timestamp(profile["valid_until_utc"]) - now).total_seconds() * 1000)
    keys = {provider: os.environ.get(variable, "") for provider, variable in KEY_VARS.items()}
    require(all(1 <= len(key) <= 1024 and all(33 <= ord(character) <= 126 for character in key)
                for key in keys.values()), "Dedicated free-tier evaluation credentials are absent")
    auth = {**{provider: "Bearer " + secret for provider, secret in keys.items()}, "freellm": "Bearer free"}
    windows.update({key: allowance[key] for key in ("approval_utc", "approval_expiry_utc")})
    return asyncio.run(execute(parent / f"wave-{wave}", scoped, cases, profiles, wave=wave, auth=auth,
                               manifest_sha256=approved_sha, quota_windows=windows, prior_disabled=disabled,
                               authorized=True))


def export(parent, output, plan, cases, *, mode="live"):
    manifest_sha = digest(canonical(plan))
    trials = {(row["case"], row["context"], row["arm"], row["repeat"]): row for row in plan["schedule"]}
    reports, questions, raw_answers, claims, custody, journal_hashes = {}, [], [], [], {}, {}
    for wave in range(1, 4):
        directory = parent / f"wave-{wave}"
        if not directory.is_dir():
            continue
        with checkpoint_lock(directory):
            state = checked_journal(directory, manifest_sha, wave)
            require(state["mode"] == mode, "Mock and live artifacts must stay separate")
            journal_hashes[wave] = {"sha256": digest(canonical(state)), "status": state["status"],
                                    "stop_reason": state["stop_reason"], "disabled": state["disabled"]}
            for index, row in enumerate(state["attempts"], 1):
                key = (row["case"], row.get("context"), row["arm"], row.get("repeat"))
                if row["outcome"] == "in_flight" and key not in trials:
                    continue  # Debit may precede stamping the exact dispatch.
                trial = trials[key]
                require(key not in reports and row["attempt"] == index and row["wave"] == trial["wave"]
                        and all(row[field] == trial[field] for field in (
                            "provider", "endpoint", "request_sha256", "input_reserve", "output_reserve",
                            "reserved_tokens", "messages_sha256")), "Attempt ledger does not match the manifest")
                files = {}
                for part, ref in row.get("exact", {}).items():
                    raw = private_read(directory / f"{index:03d}.{part}.bin", plan["limits"]["max_response_bytes"])
                    require(part in {"request", "raw-response"} and ref == {"sha256": digest(raw), "bytes": len(raw)},
                            "Raw artifact changed")
                    files[part] = raw
                case = cases[key[:2]]
                if "request" in files:
                    require(files["request"] == canonical(request_body(row["arm"], case.request.messages)),
                            "Provider request escaped sealed inputs")
                report = reports[key] = {"trial": trial, "attempt": row}
                if "saved_sha256" not in row:
                    continue
                projected = private_read(directory / f"{index:03d}.response.json",
                                         plan["limits"]["max_response_bytes"])
                require(digest(projected) == row["saved_sha256"] and len(projected) == row["saved_bytes"],
                        "Provider projection changed")
                data = json.loads(projected, object_pairs_hook=unique_keys)
                if data is None:
                    continue
                require(provider_projection(files["raw-response"], row["provider"], trial["model"])[0] == data,
                        "Projection differs from raw response")
                result = paired.validated_attempt({**trial, "attempt": index, "policy": "candidate"}, data, case)
                report["validated"] = result
                answer = result["answer"]
                review_id = token_hex(16)
                provenance = {**dict(zip(("case", "context", "arm", "repeat"), key)), "wave": wave, "attempt": index}
                custody[review_id] = {**provenance, "kind": "question"}
                passages = {ref: item.prompt_data() for ref, item in case.evidence.items()}
                common = {"question": case.label["question"], "history": case.label["review_history"]}
                questions.append({"review_id": review_id, **common, "answer": answer["text"], "state": answer["state"],
                                  "passages": list(passages.values())})
                if answer["abstention_reason"] == "protocol_rejection":
                    review_id = token_hex(16)
                    custody[review_id] = {**provenance, "kind": "raw_question"}
                    raw_answers.append({"review_id": review_id, **common, "passages": list(passages.values()),
                                        "raw_answer": data["choices"][0]["message"]["content"]})
                for number, claim in enumerate(answer["claims"], 1):
                    review_id = token_hex(16)
                    custody[review_id] = {**provenance, "kind": "claim", "claim": number}
                    claims.append({"review_id": review_id, **common, "claim": claim["text"],
                                   "assigned_passages": [passages[ref] for ref in claim["evidence_ids"]]})
    require(journal_hashes, "No journal exists to export")
    for packet in (questions, claims, raw_answers):
        SystemRandom().shuffle(packet)
    metrics = {}
    for arm in MODELS:
        rows = [record for key, record in reports.items() if key[2] == arm]
        available = [record["validated"] for record in rows if "validated" in record]
        elapsed = sorted(record["attempt"]["elapsed_ms"] for record in rows if "elapsed_ms" in record["attempt"])
        usage = [record["attempt"]["usage"] for record in rows if record["attempt"]["usage"] is not None]
        metrics[arm] = {"attempted": len(rows), "planned": 60,
                        "validated": {kind: paired.counts([row for row in available if row["context"] == kind])
                                      for kind in ("actual", "oracle")},
                        "latency_samples": len(elapsed), "p50_ms": elapsed[ceil(len(elapsed) * 0.50) - 1] if elapsed else None,
                        "p95_ms": elapsed[ceil(len(elapsed) * 0.95) - 1] if elapsed else None,
                        "usage_samples": len(usage), "zero_usage_samples": sum(item["total_tokens"] == 0 for item in usage),
                        "reported_usage": {key: sum(item[key] for item in usage if item[key] is not None)
                                           if any(item[key] is not None for item in usage) else None
                                           for key in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens")},
                        "observed_outcomes": dict(Counter(record["attempt"]["outcome"] for record in rows)),
                        "compared_actual_oracle_pairs": sum((key, "actual", arm, repeat) in reports
                                                            and "validated" in reports[key, "actual", arm, repeat]
                                                            and (key, "oracle", arm, repeat) in reports
                                                            and "validated" in reports[key, "oracle", arm, repeat]
                                                            for key in ORACLES for repeat in (1, 2))}
    comparisons = []
    for key in ORACLES:
        for arm in MODELS:
            for repeat in (1, 2):
                pair = {"case": key, "arm": arm, "repeat": repeat}
                for kind in ("actual", "oracle"):
                    row = reports.get((key, kind, arm, repeat), {})
                    result = row.get("validated")
                    pair[kind] = {"outcome": row.get("attempt", {}).get("outcome", "unattempted"),
                                  "state": result["answer"]["state"] if result else None,
                                  "abstention_reason": result["answer"]["abstention_reason"] if result else None,
                                  "required_page_hits": result["required_page_hits"] if result else None}
                comparisons.append(pair)
    artifacts = {"blinded-questions.jsonl": b"".join(canonical(row) + b"\n" for row in questions),
                 "blinded-claims.jsonl": b"".join(canonical(row) + b"\n" for row in claims),
                 "blinded-rejected-answers.jsonl": b"".join(canonical(row) + b"\n" for row in raw_answers),
                 "custody-map.private.json": canonical(custody) + b"\n",
                 "paired-contexts.private.json": canonical(comparisons) + b"\n",
                 "per-trial.private.json": canonical([reports.get(key, {"trial": trial, "unattempted": True})
                                                      for key, trial in trials.items()]) + b"\n"}
    receipt = {"schema": SCHEMA, "mode": mode, "manifest_sha256": manifest_sha, "waves": journal_hashes,
               "semantic_grades": "pending independent review", "reported_metrics": metrics,
               "artifact_sha256": {key: digest(value) for key, value in artifacts.items()}}
    private_parent(output)
    output.mkdir(mode=0o700)
    for name, raw in artifacts.items():
        atomic_write(output / name, raw)
    atomic_write(output / "receipt.json", canonical(receipt) + b"\n")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["prepare", "live", "export"])
    parser.add_argument("--wave", type=int, choices=range(1, 4))
    parser.add_argument("--authorize")
    parser.add_argument("--review-out", type=Path)
    args = parser.parse_args()
    plan, cases = asyncio.run(prepare())
    if args.mode == "prepare":
        DIRECTORY.mkdir(exist_ok=True)
        path = MANIFEST
        raw = canonical(plan)
        if path.exists():
            require(path.read_bytes() == raw, "Existing manifest differs; preserve its custody")
        else:
            atomic_write(path, raw)
        print(digest(raw))
        return
    require(MANIFEST.read_bytes() == canonical(plan), "Sealed study manifest changed")
    if args.mode == "live":
        require(args.wave is not None and args.authorize, "Explicit owner approval is required")
        state = live_wave(args.wave, args.authorize, plan, cases)
        print(json.dumps({key: state[key] for key in ("wave", "status", "stop_reason", "disabled")}))
    else:
        output = args.review_out or PRIVATE / "review"
        receipt = export(PRIVATE, output, plan, cases)
        print(json.dumps(receipt["reported_metrics"], indent=2))


if __name__ == "__main__":
    main()

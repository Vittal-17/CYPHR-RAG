"""One locally authorized MODEL-DEV-01 study, with exact capture and provider-free replay."""

import argparse
import asyncio
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import httpx

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS, data_messages, evidence_data
from app.domains.freellm_beta import retry_after
from app.domains.retrieval import evidence_cost, pack_history, previous_user_content
from llm_providers import TITLE_PROVIDER
from tests.evals.adapters import EXCLUSIONS, ROOT, SCOPE, FixtureEmbedding, corpus_store, fixtures, service
from tests.evals.archived_routing import archived_retrieval
from tests.evals.hosted_generation import transport_error
from tests.evals.joint_verification import HISTORICAL
from tests.evals.m08v_execution import protected_artifacts
from tests.evals.m08r2a_atlas_replay import CachedCompletion, CachedEmbedding, Replay, Trace, compare_pair
from tests.evals.m08r2a_model_dev import (
    ARMS, ENTITY_INSTRUCTIONS, DevelopmentRetrieval, entity_prompt, history_for, load_plan, stage_metrics,
)
from tests.evals.m08r2a_model_wire import (
    PROVIDERS, ROLES, Journal, MockWire, RunStopped, positive, response_data,
)
from tests.evals.m08r2a_preflight import (
    LiveClock, apply_quota, check_meter, client_for, credential_headers, hash_value,
    load_preflight, private_parent, quota_headers, read_json,
)
from tests.evals.m08r2a_r2 import ranks
from tests.evals.m09v_checkpoint import atomic_write, checkpoint_lock, timestamp
from tests.evals.scoring import canonical, digest, require, unique_keys


SCHEMA = "cyphr-model-dev-full-study-v2"
CAPS = {"original": 256, "r1": 256, "entity": 512}
PREFLIGHT_RECEIPT = Path("/home/vittal/.cyphr-preflight.K0URX6W0/preflight-receipt.json")
PREFLIGHT_SHA = "729f224bbeb8b1388a95be608a51d744375d557fcd61e0800a02f6339aed2bef"


def study_plan():
    plan, cases, corpus = load_plan()
    load_preflight()
    protected = {**protected_artifacts(), **HISTORICAL}
    for name, expected in HISTORICAL.items():
        require(digest((ROOT / name).read_bytes()) == expected, f"Protected artifact changed: {name}")
    require(len(protected) == 26, "Protected artifact set changed")
    plan["schema"] = SCHEMA
    plan["execution_status"] = "requires explicit local operator authorization before live execution"
    plan["design"]["transport_auth"] = "dedicated evaluation credentials and public Bearer free"
    plan["authorization"] = {"scope": "one-full-study", "allow_paid": False, "mode": "local-operator",
                             "synthetic_transfer": True, "meter_policy": "reported_usage_research",
                             "first_scheduled_freellm_answer_discovery": True}
    plan["models"]["utility"].update(max_completion_tokens=256, entity_max_completion_tokens=512,
                                     reasoning_effort="low")
    limits = plan["limits"]
    limits["output_tokens_by_role"].update(CAPS)
    plan["required_balances"] = {
        provider: {
            "requests": sum(limits["requests_by_role"][role] for role in ROLES if ROLES[role] == stage),
            "tokens": sum(limits["requests_by_role"][role] * (limits["input_tokens_by_role"][role]
                          + limits["output_tokens_by_role"][role]) for role in ROLES if ROLES[role] == stage),
        }
        for stage, (provider, _, _) in PROVIDERS.items()
    }
    limits["reserved_tokens"] = sum(row["tokens"] for row in plan["required_balances"].values())
    require(limits["reserved_tokens"] == 761856 and limits["attempts"] == 222, "Unexpected study budget")
    plan.update(preflight_receipt_sha256=PREFLIGHT_SHA, protected_sha256=protected,
                preflight_actual={"attempts": 8, "reserved_tokens": 25856, "reported_tokens": 3510},
                prior_preflight_cap={"attempts": 8, "reserved_tokens": 50000},
                campaign_ceiling={"attempts": 230, "reserved_tokens": 811856})
    # Record exact orchestration and export program versions in the journal.
    for name in (__file__, ROOT / "backend/tests/evals/m08r2a_study_results.py",
                 ROOT / "backend/tests/evals/m08r2a_atlas_replay.py", ROOT / "backend/tests/evals/adapters.py"):
        path = Path(name).resolve()
        plan["source_hashes"][str(path.relative_to(ROOT))] = digest(path.read_bytes())
    return plan, cases, corpus


def preflight_allowances():
    preflight, _, _ = load_preflight()
    require(digest(PREFLIGHT_RECEIPT.read_bytes()) == PREFLIGHT_SHA, "Live preflight receipt changed")
    receipt = read_json(PREFLIGHT_RECEIPT)
    root = PREFLIGHT_RECEIPT.parent
    journal = read_json(root / "live-journal" / "journal.json", preflight["limits"]["max_artifact_bytes"])
    state = journal["state"]
    require(journal["sha256"] == receipt["journal_state_sha256"] == digest(canonical(state))
            and state["plan_sha256"] == digest(canonical(preflight))
            and state["status"] == "completed" and state["mode"] == "approved-live-preflight"
            and len(state["attempts"]) == receipt["attempt_count"] == 8
            and all(row["outcome"] == "received" and row["http_status"] == 200 for row in state["attempts"]),
            "Archived live preflight does not match receipt")
    document = read_json(root / "approval.canonical.json")
    require(digest(canonical(document)) == state["approval_sha256"] and document["scope"] == "preflight-only",
            "Archived account evidence does not match completed preflight")
    return document["allowances"], state


def local_profiles(plan, directory, now, allowances, state):
    private_parent(directory)
    require(directory == PREFLIGHT_RECEIPT.parent / "full-study-journal" and not directory.exists(),
            "The fixed one-time full-study journal is unavailable")
    # The operator reconfirms the same free accounts and no intervening usage.
    # The earlier authorization expired and does not grant execution authority.
    # Carry forward conservative debits without crediting upstream quota refills.
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    deadline = min(midnight, now + timedelta(seconds=plan["limits"]["absolute_execution_seconds"]))
    valid_until_ms = int((deadline - now).total_seconds() * 1000)
    require(timestamp(state["started_utc"]).date() == now.date() and valid_until_ms >= 75000,
            "Archived allowance is outside the current quota day or the dispatch window is too short")
    balances = {
        "jina": {"requests": None, "tokens": allowances["jina"]["tokens"] - sum(
            attempt["reserved_tokens"] for attempt in state["attempts"] if attempt["provider"] == "jina")},
        "groq": state["remaining"]["groq"],
        "freellm": {"requests": None, "tokens": None},
    }
    profiles = {}
    for provider, needed in plan["required_balances"].items():
        row = allowances[provider]
        maximum = plan["quota_planning_ceilings"][provider]
        scope = {"jina": "evaluation-key", "groq": "free-organization", "freellm": "same-public-ip"}
        require(row["scope"] == scope[provider] and hash_value(row["evidence_sha256"])
                and all(row[key] is True for key in ("free_only", "no_topup_or_overage",
                        "shared_consumers_accounted_for", "separate_token_limits_confirmed")),
                "Archived free-only account evidence is incomplete")
        require(positive(row["rpm"]) and (positive(row["tpm"]) if maximum["tpm"] else row["tpm"] is None)
                and all(row[key] is None or positive(row[key]) for key in ("input_tpm", "output_tpm")),
                "Archived provider rate evidence is incomplete")
        discover = provider == "freellm"
        balance = balances[provider]
        if not discover:
            require(positive(balance["tokens"]) and balance["tokens"] >= needed["tokens"]
                    and (provider == "jina" or positive(balance["requests"])
                         and balance["requests"] >= needed["requests"]), "Insufficient carried-forward free allowance")
        profiles[provider] = {
            "balance_requests": 1 if discover else needed["requests"],
            "balance_tokens": 8192 if discover else min(balance["tokens"], maximum["balance_tokens"]),
            "balance_source": {"jina": "archived_free_credits_less_preflight_debits_and_local_request_cap",
                               "groq": "archived_free_account_less_preflight_debits",
                               "freellm": "first_scheduled_answer_same_ip_discovery"}[provider],
            "evidence_sha256": row["evidence_sha256"],
            "rpm": min(row["rpm"], maximum["rpm"]),
            "tpm": min(row["tpm"], maximum["tpm"]) if maximum["tpm"] else None,
            "input_tpm": row["input_tpm"], "output_tpm": row["output_tpm"],
            "valid_until_utc": deadline.isoformat(), "valid_until_ms": valid_until_ms, "discover": discover,
        }
        require(all(
            (profiles[provider][key] is None or cap <= profiles[provider][key])
            for role, stage in ROLES.items() if PROVIDERS[stage][0] == provider
            for key, cap in (("input_tpm", plan["limits"]["input_tokens_by_role"][role]),
                             ("output_tpm", plan["limits"]["output_tokens_by_role"][role]),
                             ("tpm", plan["limits"]["input_tokens_by_role"][role]
                              + plan["limits"]["output_tokens_by_role"][role]))
        ), "Provider window cannot admit the scheduled calls")
    return profiles


def wire_body(role, body):
    if role not in CAPS:
        return body
    return {**body, "reasoning_effort": "low", "max_completion_tokens": CAPS[role]}


def twin_text(key):
    return "The test toggle TB-232 stays locked during disassembly. Synthetic twin " + key


def utility_messages(role, case):
    history = history_for(case)
    question = case["question"]
    if role == "entity":
        envelope = entity_prompt(question, history)
        require(envelope, "Entity request outside eligible sealed history")
        return data_messages(ENTITY_INSTRUCTIONS, **envelope)
    if role == "original":
        history = archived_retrieval().condense_query_with_history.__globals__["pack_history"](
            history, turns=3, limit=250)
    else:
        history = pack_history([{"role": "user", "content": previous_user_content(history)}], limit=250)
    return data_messages(CONDENSE_INSTRUCTIONS, question=question, history=history)


class StudyJournal(Journal):
    def encoded(self):
        encoded = super().encoded()
        size = len(encoded) + sum(item.get("saved_bytes", 0) for item in
                                  self.state["attempts"] + self.state["completed_cases"])
        size += sum(ref["bytes"] for row in self.state["attempts"] for ref in row.get("exact", {}).values())
        require(size <= self.max_bytes, "Exact capture artifact cap exceeded")
        return encoded

    def exact(self, row, name, raw):
        files = row.setdefault("exact", {})
        files[name] = {"bytes": len(raw), "sha256": digest(raw)}
        try:
            self.encoded()
            atomic_write(self.directory / f'{row["attempt"]:03d}.{name}.bin', raw)
        except BaseException:
            files.pop(name)
            raise


class StudyWire(MockWire):
    def __init__(self, plan, journal, profiles, clock, client, auth, cases, corpus):
        super().__init__(plan, journal, profiles, clock=clock)
        self.client, self.auth = client, auth
        self.cases, self.corpus = {case["key"]: case for case in cases}, corpus
        self.passage_text = {row["text"] for row in corpus.values()} | {twin_text("excluded-" + key) for key in EXCLUSIONS}
        self.expected_query = None

    async def post(self, stage, role, body, payload, *, case=None, arm=None, reuse=False):
        try:
            if role == "passage":
                require(case is None and arm is None and list(body["input"])[0] in self.passage_text,
                        "Passage outside sealed synthetic corpus")
            elif role == "query":
                require(case in self.cases and arm in ARMS and body["input"] == self.expected_query,
                        "Query is not the server-constructed study search")
            elif role in CAPS:
                require(body["messages"] == utility_messages(role, self.cases[case]), "Utility prompt changed")
            else:
                require(case in self.cases and arm in ARMS, "Unknown generation pair")
            return await super().post(stage, role, wire_body(role, body), payload, case=case, arm=arm, reuse=reuse)
        except (KeyError, TypeError, IndexError):
            self.stop("request_boundary_rejected")
        except ValueError:
            if self.journal.state["status"] == "stopped":
                raise
            self.stop("request_boundary_rejected")

    def bound(self, stage, role, body):
        if role in CAPS:
            require(body.get("reasoning_effort") == "low", "Unexpected utility reasoning configuration")
            _, target, model, _, input_cap, output_cap, _ = super().bound(
                stage, role, {key: val for key, val in body.items() if key != "reasoning_effort"})
            raw = canonical(body)
            require(len(raw) <= min(self.plan["limits"]["max_request_bytes"], input_cap), "Utility byte guard exceeded")
            return "groq", target, model, raw, input_cap, output_cap, len(raw)
        return super().bound(stage, role, body)

    def rolling_delay(self, provider, start, row):
        if provider == "groq":
            profile = self.profiles[provider]
            if profile.get("observed_tpm_remaining", row["reserved_tokens"]) < row["reserved_tokens"]:
                start = max(start, profile["observed_minute_clear_ms"])
        return super().rolling_delay(provider, start, row)

    async def exchange(self, row, encoded, _payload, model, balance):
        limits = self.plan["limits"]
        provider, role = row["provider"], row["role"]
        observed_at = datetime.now(timezone.utc)
        row["start_utc"] = observed_at.isoformat()
        self.journal.exact(row, "request", encoded)
        cutoff = min(limits["absolute_execution_seconds"] * 1000, *(p["valid_until_ms"] for p in self.profiles.values()))
        require(digest(encoded) == row["request_sha256"], "Request identity changed")
        row["start_ms"] = self.clock.now
        self.journal.save()  # Both the exact body and the debit survive an interrupted transport.
        if (self.clock.now + limits["attempt_seconds"] * 1000 > cutoff
                or any(datetime.now(timezone.utc) + timedelta(seconds=limits["attempt_seconds"])
                       >= timestamp(p["valid_until_utc"]) for p in self.profiles.values())):
            self.stop("deadline_or_allowance_expiry")
        stamp = self.clock.now
        row["start_ms"] = stamp
        self.client.cookies.clear()
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity",
                   "Authorization": self.auth[provider]}
        try:
            async with asyncio.timeout(limits["attempt_seconds"]):
                async with self.client.stream("POST", row["endpoint"], headers=headers, content=encoded) as response:
                    row["http_status"] = response.status_code
                    row["headers_utc"] = datetime.now(timezone.utc).isoformat()
                    observed = quota_headers(response, provider, row)
                    if response.status_code == 429:
                        row["retry_after_seconds"] = retry_after(response.headers.get("Retry-After"))
                        self.stop("rate_limited")
                    if response.status_code != 200:
                        self.stop("http_failure")
                    require(response.headers.get("content-encoding", "identity").lower() == "identity",
                            "Encoded response refused")
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        require(len(raw) + len(chunk) <= limits["max_response_bytes"], "Response too large")
                        raw.extend(chunk)
                    self.journal.exact(row, "raw-response", bytes(raw))
                    data, usage = response_data(raw, role, model)
                    row["usage"] = usage
                    row["provider_model"] = data["model"]
                    if role not in {"passage", "query"}:
                        choice = data["choices"][0]
                        row["finish_reason"] = choice["finish_reason"]
                        row["provider_refusal"] = bool(choice["message"]["refusal"])
                    check_meter({"inputs": row["input_reserve"], "outputs": row["output_reserve"]}, data, balance, None)
                    if usage is None:
                        self.stop("usage_missing_or_inconsistent")
                    if provider == "groq" and usage["reasoning_tokens"] is None:
                        self.stop("groq_reasoning_usage_unobserved")
                    self.settle_quota(provider, observed, row, balance)
                    return data
        except RunStopped as exc:
            if self.journal.state["status"] == "running":
                self.stop(str(exc))
            raise
        finally:
            row["elapsed_ms"] = max(0, self.clock.now - stamp)

    def stop(self, reason):
        if self.ledger and self.ledger[-1]["outcome"] == "in_flight":
            self.ledger[-1]["outcome"] = reason
        super().stop(reason)

    def settle_quota(self, provider, observed, row, balance):
        profile = self.profiles[provider]
        if provider == "freellm":
            require(set(observed) == {"daily_requests_remaining", "daily_tokens_remaining"},
                    "Shared-IP quota headers unavailable")
            maximum = self.plan["quota_planning_ceilings"][provider]
            actual = {key: max(0, min(maximum["balance_" + key], observed[f"daily_{key}_remaining"]) - debit)
                      for key, debit in (("requests", 1), ("tokens", row["reserved_tokens"]))}
            if profile["discover"]:
                row["quota_discovery"] = True
                needed = self.plan["required_balances"][provider]
                balance.update(actual)
                profile["discover"] = False
                if actual["requests"] < needed["requests"] - 1 or actual["tokens"] < needed["tokens"] - row["reserved_tokens"]:
                    self.stop("insufficient_verified_shared_ip_headroom")
            else:
                balance.update({key: min(balance[key], val) for key, val in actual.items()})
        elif provider == "groq":
            apply_quota(provider, observed, row, balance, profile)
            balance["requests"] = min(balance["requests"], max(0, observed["daily_requests_remaining"] - 1))
            # A minute header cannot refill the rolling reservation ledger. If
            # it falls short, wait out the entire local minute and its reset.
            durations = {"ms": 1, "s": 1000, "m": 60000, "h": 3600000, "d": 86400000}
            reset = observed["minute_tokens_reset"]
            wait = sum(float(number) * durations[unit] for number, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m|h|d)", reset))
            require(0 <= wait <= 60000, "Groq minute reset is outside the permitted window")
            profile["observed_tpm_remaining"] = max(0, observed["minute_tokens_remaining"] - row["reserved_tokens"])
            profile["observed_minute_clear_ms"] = self.clock.now + max(60000, int(wait) + 1)


class StudyEmbedding(CachedEmbedding):
    provider_id = "jina"
    model_id = "jina-embeddings-v3"


class StudyRetrieval(DevelopmentRetrieval):
    async def condense_query_with_history(self, query, chat_history=None):
        result = await super().condense_query_with_history(query, chat_history)
        self.utility_search = result
        wire = self.embeddings.get_embedding_provider().wire
        if isinstance(wire, StudyWire):
            wire.expected_query = result
        return result


class StudyTrace(Trace):
    def __init__(self, collection, completion, case, corpus, embedding):
        super().__init__(collection, completion)
        self.case, self.corpus, self.embedding = case, corpus, embedding

    def check_scope(self, search):
        require(all(search["filter"].get(key) == {"$eq": value} for key, value in {
            **SCOPE, "embedding_provider": self.embedding.provider_id, "embedding_model": self.embedding.model_id,
            "embedding_dimensions": self.embedding.dimensions,
        }.items()), "Authoritative search predicates changed")

    def aggregate(self, pipeline):
        self.check_scope(pipeline[0]["$vectorSearch"])
        return super().aggregate(pipeline)

    def check_visibility(self):
        visible, packed = ranks(self.candidates), ranks(self.rows)
        require(set(visible + packed) <= self.corpus.keys()
                and not set(visible + packed).intersection(self.case.get("excluded", [])), "Isolation failure")
        return visible, packed

    async def create(self, *, messages, model, **kwargs):
        if messages[0]["content"] == ANSWER_INSTRUCTIONS_V2:
            _, packed = self.check_visibility()
            evidence = [evidence_data(f"C{index}", self.corpus[key]) for index, key in enumerate(packed, 1)]
            require(messages == data_messages(ANSWER_INSTRUCTIONS_V2, question=self.case["question"],
                                             history=pack_history(history_for(self.case), include_first=True),
                                             evidence=evidence), "Generation prompt escaped sealed synthetic inputs")
        return await super().create(messages=messages, model=model, **kwargs)


class StudyReplay(Replay):
    async def post(self, stage, role, body, payload, **kwargs):
        return await super().post(stage, role, wire_body(role, body), payload, **kwargs)


async def cases_on(engine, wire, plan, cases, corpus, on_case=None):
    replay = engine == "offline"
    embedding = StudyEmbedding(wire)
    chunks, records = await fixtures(corpus, FixtureEmbedding())
    require(len(chunks) == len(corpus) + len(EXCLUSIONS), "Visibility twins missing")
    vectors = {}
    for position, row in enumerate(chunks):
        key = row["chunk_id"]
        if key not in corpus:
            row["text"] = twin_text(key)
        row["embedding"] = await embedding.embed_page(row["text"], position)
        row["embedding_provider"] = embedding.provider_id
        if key != "excluded-wrong-embedding":
            row["embedding_model"] = embedding.model_id
        vectors[key] = digest(canonical(row["embedding"]))
    results = []
    async with corpus_store(engine, chunks, records, embedding.dimensions) as (collection, registry, metadata):
        for index, case in enumerate(cases):
            arms = {}
            for arm in ARMS[index % 4:] + ARMS[:index % 4]:
                embedding.case, embedding.arm, embedding.calls = case["key"], arm, []
                if not replay:
                    wire.expected_query = case["question"]
                completion = CachedCompletion(wire, case, arm)
                trace = StudyTrace(collection, completion, case, corpus, embedding)
                rag = service(trace, registry, embedding, completion, service_type=StudyRetrieval)
                utility = plan["models"]["utility"]["model"]
                client = SimpleNamespace(chat=SimpleNamespace(completions=trace))
                rag.llm.get_provider_client = lambda provider, model=None: (
                    client, provider, utility if provider == TITLE_PROVIDER else completion.model_id,
                )
                rag.arm, rag.entity, rag.window_change_rejected = arm, None, False
                rag.entity_cap, rag.utility_search = CAPS["entity"], case["question"]
                misses = len(wire.misses) if replay else 0
                started = perf_counter()
                answer = await rag.generate_chat_response(case["question"], **SCOPE, chat_history=history_for(case),
                                                          structured=True)
                if not replay and wire.journal.state["status"] != "running":
                    raise RunStopped(wire.journal.state["stop_reason"])
                visible, packed = trace.check_visibility()
                require(all(cite.chunk_id in packed for cite in answer.citations), "Citation escaped packed scope")
                # Retrieval may enforce a static ranking window and exact source
                # rules, but never grants authority to a different search string.
                eligible = ranks([row for row in trace.candidates if rag.score_is_eligible(row)])
                arms[arm] = {
                    "query_vectors": embedding.calls, "entity": rag.entity, "utility_search": rag.utility_search,
                    "window_change_rejected": rag.window_change_rejected,
                    "searches": [{key: row[key] for key in ("filter", "limit", "numCandidates")}
                                 for row in trace.searches],
                    "raw_searches": trace.visible, "visible": visible, "score_eligible": eligible, "packed": packed,
                    "retrieval_at_6": {name: stage_metrics(rows, case["required"], corpus)
                                       for name, rows in (("visible", visible), ("eligible", eligible), ("packed", packed))},
                    "packed_bytes": sum(evidence_cost(row) for row in trace.rows),
                    "prompt_sha256": digest(canonical(trace.answer_input)) if trace.answer_input else None,
                    "answer_prompt": trace.answer_input, "elapsed_ms": round((perf_counter() - started) * 1000, 3),
                    "answer": None if replay and len(wire.misses) != misses else {
                        "text": answer.response, "state": answer.state, "abstention_reason": answer.abstention_reason,
                        "claims": [vars(claim) for claim in answer.claims], "citations": [vars(cite) for cite in answer.citations],
                    },
                }
            require(all(row["searches"] == arms["r1"]["searches"] for row in arms.values()),
                    "An arm changed scoped candidate windows")
            record = {"key": case["key"], "arms": arms}
            if on_case:
                on_case(record)
            results.append(record)
    return {"engine": metadata, "passage_vectors_sha256": vectors, "cases": results}


async def run_study(directory, plan, cases, corpus, profiles, clock, transport, *, auth=None, operator_authorized=False):
    require(transport is None if operator_authorized else isinstance(transport, httpx.MockTransport),
            "Live transport requires explicit local operator authorization")
    if operator_authorized:
        auth = credential_headers()
    directory.mkdir(mode=0o700)
    with checkpoint_lock(directory):
        state = {
            "schema": SCHEMA, "plan_sha256": digest(canonical(plan)),
            "operator_authorization": ({**plan["authorization"], "same_free_accounts_unchanged": True}
                                       if operator_authorized else None),
            "mode": "approved-live-study" if operator_authorized else "mock-only",
            "started_utc": datetime.now(timezone.utc).isoformat(),
            "initial_admission": json.loads(canonical(profiles)), "status": "running", "stop_reason": None,
            "completed_cases": [], "attempts": [], "remaining": {
                provider: {"requests": p["balance_requests"], "tokens": p["balance_tokens"]}
                for provider, p in profiles.items()
            },
        }
        journal = StudyJournal(directory, state, plan["limits"]["max_run_artifact_bytes"])
        journal.save()
        deadline = min(plan["limits"]["absolute_execution_seconds"] * 1000,
                       *(profile["valid_until_ms"] for profile in profiles.values()))
        try:
            async with asyncio.timeout(max(0, deadline - clock.now) / 1000):
                if operator_authorized:
                    # Check local vector indexing before using external quota.
                    seed, documents = await fixtures(corpus, FixtureEmbedding())
                    async with corpus_store("atlas", seed, documents, 768) as (_, _, atlas):
                        require(atlas["mongodb"] == plan["design"]["atlas_local_version_used_in_R2"],
                                "Atlas Local version changed")
                    transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0)
                async with client_for(transport, plan["limits"]) as client:
                    wire = StudyWire(plan, journal, profiles, clock, client, auth, cases, corpus)
                    report = await cases_on("atlas", wire, plan, cases, corpus, journal.retain_case)
            state.update(status="completed", engine=report["engine"], passage_vectors_sha256=report["passage_vectors_sha256"],
                         cache_hits=dict(wire.cache_hits))
        except RunStopped as exc:
            journal.stop(str(exc))
        except TimeoutError:
            journal.stop("deadline_or_allowance_expiry")
        except BaseException:
            if state["status"] == "running":
                journal.stop("incomplete_exit")
            raise
        finally:
            state["finished_utc"] = datetime.now(timezone.utc).isoformat()
            journal.save()
        return state


def load_state(directory, plan, cases):
    private_parent(directory)
    require(not directory.is_symlink() and directory.stat().st_mode & 0o077 == 0,
            "Study journal is not private")
    journal = read_json(directory / "journal.json", plan["limits"]["max_run_artifact_bytes"])
    state = journal["state"]
    limits = plan["limits"]
    require(journal["sha256"] == digest(canonical(state)) and state["schema"] == SCHEMA
            and state["plan_sha256"] == digest(canonical(plan))
            and state["mode"] in {"mock-only", "approved-live-study"}
            and state["operator_authorization"] == ({**plan["authorization"], "same_free_accounts_unchanged": True}
                                                    if state["mode"] == "approved-live-study" else None)
            and state["status"] in {"running", "stopped", "completed"}, "Invalid study journal")
    rows = state["attempts"]
    counts = Counter(row["role"] for row in rows)
    require(len(rows) <= limits["attempts"] and sum(row["reserved_tokens"] for row in rows) <= limits["reserved_tokens"]
            and all(count <= limits["requests_by_role"][role] for role, count in counts.items()),
            "Recorded study caps exceeded")
    StudyJournal(directory, state, limits["max_run_artifact_bytes"]).encoded()

    def saved(name, size, fingerprint, cap):
        path = directory / name
        require(not path.is_symlink() and path.is_file() and path.stat().st_mode & 0o077 == 0
                and path.stat().st_size == size <= cap, "Invalid study artifact")
        raw = path.read_bytes()
        require(digest(raw) == fingerprint, "Study artifact hash changed")
        return raw

    prior_start = -limits["minimum_start_gap_seconds"] * 1000
    for index, row in enumerate(rows, 1):
        role = row["role"]
        provider, endpoint, model = PROVIDERS[ROLES[role]]
        require(row["attempt"] == index and (row["provider"], row["method"], row["endpoint"]) ==
                (provider, "POST", endpoint) and row["input_reserve"] == limits["input_tokens_by_role"][role]
                and row["output_reserve"] == limits["output_tokens_by_role"][role]
                and row["reserved_tokens"] == row["input_reserve"] + row["output_reserve"]
                and row["start_ms"] - prior_start >= limits["minimum_start_gap_seconds"] * 1000,
                "Study attempt, debit or pacing changed")
        prior_start = row["start_ms"]
        raw_response = None
        exact = row.get("exact", {})
        require(set(exact) <= {"request", "raw-response"}, "Unexpected exact artifact")
        if "request" in exact:
            ref = exact["request"]
            body = saved(f"{index:03d}.request.bin", ref["bytes"], ref["sha256"], limits["max_request_bytes"])
            require(ref["sha256"] == row["request_sha256"] and len(body) == row["request_bytes"]
                    and json.loads(body, object_pairs_hook=unique_keys)["model"] == model, "Request bytes changed")
        if "raw-response" in exact:
            ref = exact["raw-response"]
            raw_response = saved(f"{index:03d}.raw-response.bin", ref["bytes"], ref["sha256"], limits["max_response_bytes"])
        if row["outcome"] == "completion_received":
            require(raw_response is not None and "request" in exact, "Complete attempt has missing raw bytes")
            projection = saved(f"{index:03d}.response.json", row["saved_bytes"], row["saved_sha256"],
                               limits["max_response_bytes"])
            data, usage = response_data(raw_response, role, model)
            require(canonical(data) == projection and usage == row["usage"], "Response projection changed")
    completed = state["completed_cases"]
    require([row["key"] for row in completed] == [case["key"] for case in cases[:len(completed)]],
            "Case order, count or identity changed")
    if state["status"] == "completed":
        require(len(completed) == len(cases) and all(row["outcome"] == "completion_received" for row in rows),
                "Incomplete journal marked completed")
    records = []
    for index, row in enumerate(completed, 1):
        raw = saved(f"case-{index:02d}.json", row["saved_bytes"], row["saved_sha256"], limits["max_run_artifact_bytes"])
        case = json.loads(raw, object_pairs_hook=unique_keys)
        require(case["key"] == row["key"] and set(case["arms"]) == set(ARMS), "Invalid completed case")
        records.append(case)
    return state, records


async def replay_study(directory, state, records, plan, cases, corpus):
    require(state["status"] == "completed", "Offline paired replay requires all 18 cases")
    wire = StudyReplay(directory, state, plan)
    report = await cases_on("offline", wire, plan, cases, corpus)
    require(all(key[0] == "generation" for key in wire.misses), "Offline replay missed a utility response or vector")
    require(report["passage_vectors_sha256"] == state["passage_vectors_sha256"], "Atlas passage vectors differ")
    unpaired = []
    rank_differences = []
    for atlas, offline in zip(records, report["cases"], strict=True):
        require(atlas["key"] == offline["key"], "Replay case mismatch")
        for arm in ARMS:
            a, b = atlas["arms"][arm], offline["arms"][arm]
            require(a["utility_search"] == b["utility_search"], "Offline utility bytes changed")
            changed = [stage for stage in ("visible", "score_eligible", "packed") if a[stage] != b[stage]]
            if changed:
                rank_differences.append({"case": atlas["key"], "arm": arm, "stages": changed})
            if not compare_pair(a, b):
                unpaired.append({"case": atlas["key"], "arm": arm, "atlas_prompt_sha256": a["prompt_sha256"],
                                 "offline_prompt_sha256": b["prompt_sha256"]})
    return {**report, "paired_case_arms": len(cases) * len(ARMS) - len(unpaired), "unpaired_case_arms": unpaired,
            "rank_differences": rank_differences, "response_cache_hits": wire.hits, "external_inference_requests": 0}


def main():
    from tests.evals.m08r2a_study_results import export

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "check-admission", "live-study", "export", "seal-interrupted"))
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--authorize-local", action="store_true",
                        help="Authorize one synthetic study and confirm the same free accounts and egress, "
                             "paid routing and top-up off, and no other consumers since preflight or during this run")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    plan, cases, corpus = study_plan()
    if args.mode == "plan":
        print(canonical(plan).decode())
        return
    require(args.journal is not None, "Private journal path required")
    if args.mode in {"live-study", "check-admission"}:
        require(args.mode == "check-admission" or args.authorize_local,
                "Explicit local operator authorization is required for live dispatch")
        clock = LiveClock()
        allowances, archived = preflight_allowances()
        profiles = local_profiles(plan, args.journal, datetime.now(timezone.utc), allowances, archived)
        if args.mode == "check-admission":
            print(json.dumps({"status": "ready_if_operator_reconfirms_free_accounts_unchanged",
                              "plan_sha256": digest(canonical(plan)), "limits": plan["required_balances"],
                              "protected_artifacts": len(plan["protected_sha256"])}))
            return
        state = asyncio.run(run_study(args.journal, plan, cases, corpus, profiles, clock, None, operator_authorized=True))
        print(json.dumps({"status": state["status"], "stop_reason": state["stop_reason"],
                          "completed_cases": len(state["completed_cases"]), "attempts": len(state["attempts"])}))
        raise SystemExit(int(state["status"] != "completed"))
    private_parent(args.journal)
    require(not args.journal.is_symlink() and args.journal.stat().st_mode & 0o077 == 0, "Journal not private")
    with checkpoint_lock(args.journal):
        state, records = load_state(args.journal, plan, cases)
        if args.mode == "seal-interrupted":
            if state["status"] == "running":
                for row in state["attempts"]:
                    if row["outcome"] == "in_flight":
                        row["outcome"] = "interrupted_in_flight"
                StudyJournal(args.journal, state, plan["limits"]["max_run_artifact_bytes"]).stop("interrupted")
            print(json.dumps({"status": state["status"], "stop_reason": state["stop_reason"]}))
            return
        require(state["status"] != "running" and args.out, "Seal the journal and supply a new private output path")
        private_parent(args.out)
        replay, replay_status = None, "not_run_incomplete_study"
        if state["status"] == "completed":
            try:
                replay = asyncio.run(replay_study(args.journal, state, records, plan, cases, corpus))
                replay_status = "completed"
            except (ValueError, OSError) as exc:
                replay_status = "failed: " + str(exc)
        export(args.out, state, records, plan, cases, corpus, replay, replay_status=replay_status)
        print(json.dumps({"status": state["status"], "offline_replay": replay_status, "receipt": str(args.out / "receipt.json")}))
        raise SystemExit(int(replay_status.startswith("failed")))


if __name__ == "__main__":
    main()

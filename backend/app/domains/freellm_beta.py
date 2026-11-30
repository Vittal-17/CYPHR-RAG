"""Invite-only FreeLLM policy, approved corpus boundary and single-attempt transport."""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi import HTTPException
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, Evidence, data_messages
from app.domains.document_registry import READY
from app.domains.freellm_quota import ATTEMPT_SECONDS, STORE_FAILURE, FreeLLMQuota, limited
from database import is_valid_id
from llm_providers import FREELLM_MODEL, FREELLM_PROVIDER
from provider_privacy import DESTINATIONS, ProviderPolicyError, ProviderRequestError, provider_http_client


MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_REQUEST_BYTES = 64_000
MAX_RESPONSE_BYTES = 128 * 1024
TOKEN_FRAMING_ALLOWANCE = 1024
DIGEST = re.compile(r"[0-9a-f]{64}")
DENIED = "FreeLLM beta only accepts approved test questions and source material."
UPSTREAM_FAILURE = "FreeLLM did not complete the request. No provider retry was made."
TIMEOUT = httpx.Timeout(connect=10, read=60, write=10, pool=5)


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def approved_chunk_hash(row, scope):
    entry = Evidence.from_row("C1", row, scope)
    if entry is None or row.get("registry_managed") is not True or not is_valid_id(row.get("ingestion_attempt")):
        raise ValueError("A managed chunk with verified provenance is required.")
    return sha256_text(json.dumps(
        [scope["user_id"], scope["kb_id"], entry.citation.doc_id, row["ingestion_attempt"],
         entry.citation.chunk_id, entry.citation.filename, entry.citation.page_start, entry.citation.page_end, entry.text],
        ensure_ascii=False, separators=(",", ":"),
    ))


def _unique_json(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key.")
    return result


def _digests(values):
    if not isinstance(values, list) or not values or not all(isinstance(x, str) and DIGEST.fullmatch(x) for x in values):
        raise ValueError("Invalid SHA-256 list.")
    if len(set(values)) != len(values):
        raise ValueError("Duplicate SHA-256.")
    return frozenset(values)


@dataclass(frozen=True)
class ApprovedCorpus:
    kb_id: str
    questions: frozenset[str]
    documents: dict
    chunks: dict

    def publication_filter(self, doc_ids):
        return {"status": READY, "legacy": {"$ne": True}, "$or": [
            {"doc_id": doc_id, "published_attempt": self.documents[doc_id]} for doc_id in doc_ids
        ]}


def _load_manifest(settings):
    if not settings.enabled:
        return {}
    if any(not is_valid_id(user) for user in settings.users):
        raise ValueError("Beta account IDs are invalid.")
    if not settings.manifest_path:
        return {}
    try:
        with Path(settings.manifest_path).open("rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("Manifest exceeds size limit.")
        data = json.loads(raw, object_pairs_hook=_unique_json)
        if data.keys() != {"version", "accounts"} or type(data["version"]) is not int or data["version"] != 1:
            raise ValueError("Unsupported manifest version.")
        accounts = {}
        for user, item in data["accounts"].items():
            if (user not in settings.users or item.keys() != {"kb_id", "questions", "documents"}
                    or not is_valid_id(item["kb_id"]) or not 1 <= len(item["documents"]) <= 100):
                raise ValueError("Invalid beta account or KB.")
            documents, chunks = {}, {}
            for doc_id, document in item["documents"].items():
                if (not is_valid_id(doc_id) or document.keys() != {"attempt", "chunks"}
                        or not is_valid_id(document["attempt"])):
                    raise ValueError("Invalid document approval.")
                documents[doc_id] = document["attempt"]
                chunks[doc_id] = _digests(document["chunks"])
            accounts[user] = ApprovedCorpus(item["kb_id"], _digests(item["questions"]), documents, chunks)
        return accounts
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        raise ValueError("The beta test corpus manifest is invalid.") from None


def usage_total(data):
    if not isinstance(data, dict):
        return None
    counts = tuple(data.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if not all(type(count) is int and 0 <= count <= 2**31 - 1 for count in counts):
        return None
    prompt, completion, total = counts
    return total if prompt > 0 and prompt + completion == total else None


def retry_after(value):
    if value:
        if value.isascii() and value.isdecimal():
            return min(2**31 - 1, max(1, int(value))) if len(value) <= 10 else 2**31 - 1
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is not None:
                return max(1, ceil((when - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            pass
    return 60


def completion_response(data):
    choices = data.get("choices") if isinstance(data, dict) and data.get("model") == FREELLM_MODEL else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return SimpleNamespace(choices=[])
    choice = choices[0]
    message = choice.get("message")
    return SimpleNamespace(choices=[SimpleNamespace(
        finish_reason=choice.get("finish_reason"),
        message=SimpleNamespace(content=message.get("content"), refusal=message.get("refusal"))
        if isinstance(message, dict) else None,
    )])


def _wire_payload(messages, temperature, max_tokens):
    return json.dumps({
        "model": FREELLM_MODEL, "messages": messages, "temperature": temperature,
        "max_completion_tokens": max_tokens, "stream": False,
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _minimum_reserve():
    # The fixed instructions and empty envelope are a lower bound for every
    # approved request. The real question, passages and output cap are charged at admission.
    empty = data_messages(ANSWER_INSTRUCTIONS_V2, question="", history=[], evidence=[])
    return len(_wire_payload(empty, 0, 1)) + 1 + TOKEN_FRAMING_ALLOWANCE


class FreeLLMBeta:
    def __init__(self, mongo, llm, settings, *, require_worker=False):
        self.mongo = mongo
        self.llm = llm
        self.accounts = _load_manifest(settings)
        if require_worker and self.accounts.keys() != settings.users:
            raise ValueError("The beta manifest must cover exactly the invited accounts.")
        self.quota = FreeLLMQuota(mongo.db.get_collection(
            "freellm_quota", write_concern=WriteConcern(w="majority"), read_concern=ReadConcern("majority"),
        ), settings, minimum_reserve=_minimum_reserve(), require_worker=require_worker) if settings.enabled else None

    async def verify_provisioned_accounts(self):
        cap = len(self.accounts) + 1
        users = await self.mongo.users_collection.find({}, {
            "user_id": 1, "auth_provider": 1, "provider_id": 1, "oauth_providers": 1,
        }).limit(cap).to_list(length=cap)
        kbs = await self.mongo.knowledge_bases_collection.find({}, {
            "user_id": 1, "kb_id": 1, "is_default": 1, "status": 1,
        }).limit(cap).to_list(length=cap)
        expected_kbs = {user: corpus.kb_id for user, corpus in self.accounts.items()}
        active_defaults = {row.get("user_id"): row.get("kb_id") for row in kbs
                           if row.get("is_default") is True and row.get("status") == "active"}
        password_count = await self.mongo.users_collection.count_documents({
            "$expr": {"$eq": [{"$type": "$hashed_password"}, "string"]}, "hashed_password": {"$ne": ""},
        }, limit=cap)
        if (len(users) != len(self.accounts) or len(kbs) != len(self.accounts)
                or {row.get("user_id") for row in users} != self.accounts.keys()
                or any(row.get("auth_provider") != "password" or row.get("provider_id")
                       or row.get("oauth_providers") for row in users)
                or active_defaults != expected_kbs or password_count != len(self.accounts)):
            raise RuntimeError("The beta database must contain the invited password accounts and approved Default KBs.")

    def enabled_for(self, user):
        if user not in self.accounts:
            return False
        try:
            self.llm.resolve_provider(FREELLM_PROVIDER, beta=True)
        except ProviderPolicyError:
            return False
        return True

    def authorize(self, scope, query):
        self.llm.resolve_provider(FREELLM_PROVIDER, beta=True)
        corpus = self.accounts.get(scope["user_id"])
        if corpus is None or scope["kb_id"] != corpus.kb_id or sha256_text(query) not in corpus.questions:
            raise HTTPException(403, DENIED)
        return corpus

    async def complete(self, scope, query, rows, messages, *, temperature, max_tokens):
        corpus = self.authorize(scope, query)
        approved_evidence = []
        source_ids = set()
        try:
            for index, row in enumerate(rows, 1):
                source = row["doc_id"]
                if approved_chunk_hash(row, scope) not in corpus.chunks[source] or row["ingestion_attempt"] != corpus.documents[source]:
                    raise ValueError
                approved_evidence.append(Evidence.from_row(f"C{index}", row, scope).prompt_data())
                source_ids.add(source)
        except (KeyError, ValueError, TypeError):
            raise HTTPException(403, DENIED) from None
        if not approved_evidence or messages != data_messages(
            ANSWER_INSTRUCTIONS_V2, question=query, history=[], evidence=approved_evidence,
        ):
            raise HTTPException(403, DENIED)
        published = await self.mongo.document_registry.find(
            {**scope, **corpus.publication_filter(source_ids)}, {"doc_id": 1},
        ).to_list(length=len(source_ids))
        if {row["doc_id"] for row in published} != source_ids:
            raise HTTPException(403, DENIED)

        payload = _wire_payload(messages, temperature, max_tokens)
        # UTF-8 byte count plus output ceiling and per-request framing reserve.
        if len(payload) > MAX_REQUEST_BYTES or not 1 <= max_tokens <= 2048:
            raise HTTPException(400, "The approved FreeLLM request exceeds its size limits.")
        reservation = len(payload) + max_tokens + TOKEN_FRAMING_ALLOWANCE
        return await self._attempt(scope["user_id"], payload, reservation)

    async def _attempt(self, user, payload, reservation):
        status, usage = None, None
        cooldown, delay = None, None

        def dispatch_window():
            if (asyncio.get_running_loop().time() >= dispatch_before
                    or self.quota.pending_cooldowns or self.quota.cooldown_unconfirmed):
                raise ProviderPolicyError(STORE_FAILURE)

        def observe_response(response):
            nonlocal cooldown, delay
            if response.status_code == 429:
                delay = retry_after(response.headers.get("Retry-After"))
                cooldown = self.quota.observe_cooldown(ticket, delay)

        async with provider_http_client(
            "llm", FREELLM_PROVIDER, timeout=TIMEOUT, before_send=dispatch_window, on_response=observe_response,
        ) as attempt:
            ticket, dispatch_before = await self.quota.reserve(user, reservation)
            try:
                async with asyncio.timeout(ATTEMPT_SECONDS):
                    async with attempt.stream("POST", DESTINATIONS[FREELLM_PROVIDER].endpoint, content=payload) as response:
                        status = response.status_code
                        if status == 200:
                            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                                raise ProviderRequestError(UPSTREAM_FAILURE)
                            body = bytearray()
                            async for part in response.aiter_raw():
                                if len(body) + len(part) > MAX_RESPONSE_BYTES:
                                    raise ProviderRequestError(UPSTREAM_FAILURE)
                                body.extend(part)
                            data = json.loads(body, object_pairs_hook=_unique_json)
                            if isinstance(data, dict) and data.get("model") == FREELLM_MODEL:
                                usage = usage_total(data.get("usage"))
            except ProviderPolicyError:
                await self.quota.settle(ticket, usage=0, unsent=True)
                raise
            except (httpx.HTTPError, TimeoutError):
                # A provider could still be processing a timed-out request.
                # Keep the full debit and lease until expiry.
                if cooldown is None:
                    raise ProviderRequestError(UPSTREAM_FAILURE) from None
            except (ProviderRequestError, ValueError, RecursionError):
                if cooldown is None:
                    if status is not None:
                        await self.quota.settle(ticket)
                    raise ProviderRequestError(UPSTREAM_FAILURE) from None

            # The task owns settlement as soon as headers arrive. A disconnected
            # caller or a stalled response close cannot cancel the shared write.
            if cooldown is not None:
                if not await asyncio.shield(cooldown):
                    raise HTTPException(503, STORE_FAILURE)
                raise limited("FreeLLM is temporarily rate limited upstream.", delay * 1000, "upstream")

            # Cancellation leaves the persisted full debit and bounded lease.
            await self.quota.settle(ticket, usage=usage)
            if status != 200:
                raise ProviderRequestError(UPSTREAM_FAILURE)
            return completion_response(data)

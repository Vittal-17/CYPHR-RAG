"""Narrow FreeLLM transport for the frozen synthetic answer evaluation only."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic, perf_counter
from types import SimpleNamespace

import httpx

from app.domains.chat_answers import ANSWER_INSTRUCTIONS, Evidence, data_messages
from app.domains.retrieval import MAX_COMPLETION_TOKENS, pack_history
from tests.evals.adapters import SCOPE
from tests.evals.run_eval import CORPUS
from tests.evals.scoring import canonical, digest, load_corpus, require, unique_keys


ENDPOINT = "https://api.apisfreellm.com/v1/chat/completions"
MODEL = "free-ai"
CORPUS_SHA256 = "93c9de3757d7fba1b28b64064fbf49caa35a4f70e1fb0c1e6c2cc5a15e1f82c1"
INSTRUCTIONS_SHA256 = "b7a5f7419dbb1a4061c6823a964298a21b7df490c12702a4f8a4a84a46244c39"
MAX_REQUESTS = 150
MAX_TOKENS = 1_000_000
RETRY_LIMIT = 1
CAMPAIGN = {"max_requests": MAX_REQUESTS, "max_tokens": MAX_TOKENS, "retry_limit": RETRY_LIMIT}
INTERVAL_SECONDS = 3.0
RETRY_SECONDS = 15.0
CONNECT_SECONDS = 10.0
READ_SECONDS = 60.0
ATTEMPT_SECONDS = 75.0
MAX_RESPONSE_BYTES = 128 * 1024


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def transport_config():
    return {"interval_seconds": INTERVAL_SECONDS, "retry_delay_seconds": RETRY_SECONDS,
            "connect_timeout_seconds": CONNECT_SECONDS, "read_timeout_seconds": READ_SECONDS,
            "write_timeout_seconds": CONNECT_SECONDS, "pool_timeout_seconds": CONNECT_SECONDS,
            "attempt_timeout_seconds": ATTEMPT_SECONDS, "retry_limit": CAMPAIGN["retry_limit"],
            "consecutive_failure_limit": 2,
            "http_429_policy": "stop", "campaign_caps": dict(CAMPAIGN)}


def configure_campaign(*, max_requests, max_tokens, retry_limit=0):
    """Tighten the dispatch bound; the frozen gate can never be widened."""
    require(0 < max_requests <= MAX_REQUESTS and 0 < max_tokens <= MAX_TOKENS,
            "Campaign caps may only tighten the frozen request and token gates")
    require(0 <= retry_limit <= RETRY_LIMIT, "Campaign retries may only tighten the frozen retry limit")
    CAMPAIGN.update(max_requests=max_requests, max_tokens=max_tokens, retry_limit=retry_limit)
    return dict(CAMPAIGN)


def token_charge(attempt):
    usage = attempt.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    counts = [usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")]
    counts = [value if type(value) is int and value >= 0 else 0 for value in counts]
    return max(attempt["reserved_tokens"], counts[2], counts[0] + counts[1])


def payload_reservation(payload):
    return len(payload) + MAX_COMPLETION_TOKENS + 512


def transport_error(exc):
    # Never serialize exception messages, URLs, headers or bodies.
    for error, code in (
        (TimeoutError, "attempt_timeout"),
        (httpx.ConnectTimeout, "connect_timeout"), (httpx.ReadTimeout, "read_timeout"),
        (httpx.WriteTimeout, "write_timeout"), (httpx.PoolTimeout, "pool_timeout"),
        (httpx.ConnectError, "connect_error"), (httpx.ReadError, "read_error"),
        (httpx.WriteError, "write_error"), (httpx.ProtocolError, "protocol_error"),
        (httpx.DecodingError, "decoding_error"),
    ):
        if isinstance(exc, error):
            return code
    return "request_error"


def frozen_corpus():
    corpus, sha = load_corpus(CORPUS)
    require(sha == CORPUS_SHA256 and len(corpus["cases"]) == 54, "Synthetic corpus hash or size changed")
    require(digest(ANSWER_INSTRUCTIONS.encode()) == INSTRUCTIONS_SHA256, "Production answer instructions changed")
    return corpus


class SyntheticBoundary:
    """Authorize exact production requests built from the pinned synthetic test data."""

    # The historical study authorized the V1 prompt; a production subclass may
    # authorize V2 instead. The default keeps every archived request unchanged.
    instructions = ANSWER_INSTRUCTIONS

    def __init__(self):
        self._corpus = frozen_corpus()
        self._cases = {case["id"]: case for case in self._corpus["cases"]}

    def payload(self, case_id, rows, *, messages, temperature, max_completion_tokens):
        case = self._cases.get(case_id)
        require(case is not None, "Unknown synthetic case")
        require(temperature == 0.2 and type(max_completion_tokens) is int
                and max_completion_tokens == MAX_COMPLETION_TOKENS == 2048, "Unexpected answer parameters")
        passages = []
        chunk_ids = set()
        for index, row in enumerate(rows, 1):
            chunk_id = row.get("chunk_id")
            expected = self._corpus["evidence"].get(chunk_id)
            entry = Evidence.from_row(f"C{index}", row, SCOPE)
            require(expected is not None and chunk_id not in chunk_ids and entry is not None
                    and entry.citation.doc_id == expected["doc_id"] and entry.citation.filename == expected["filename"]
                    and entry.citation.page_start == entry.citation.page_end == expected["page"]
                    and row.get("page") == expected["page"] and entry.text == expected["text"]
                    and row.get("ingestion_attempt") == "published" and row.get("registry_managed") is True,
                    "Passage differs from authorized synthetic evidence")
            chunk_ids.add(chunk_id)
            passages.append(entry.prompt_data())
        require(bool(passages), "No authorized synthetic evidence")
        expected_messages = data_messages(
            self.instructions, question=case["question"],
            history=pack_history(case.get("history"), include_first=True), evidence=passages,
        )
        require(messages == expected_messages, "Answer prompt differs from authorized synthetic inputs")
        return canonical({"model": MODEL, "messages": expected_messages, "temperature": 0.2,
                          "max_completion_tokens": max_completion_tokens})


@asynccontextmanager
async def hosted_http(*, transport=None):
    # The optional in-process transport lets tests inspect the final wire request.
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, follow_redirects=False,
        timeout=httpx.Timeout(READ_SECONDS, connect=CONNECT_SECONDS, write=CONNECT_SECONDS, pool=CONNECT_SECONDS),
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
    ) as http:
        yield http


@dataclass
class AttemptBudget:
    requests: int = 0
    token_allowance_consumed: int = 0
    consecutive_failures: int = 0
    last_started: float | None = None

    async def reserve(self, tokens):
        require(self.consecutive_failures < 2, "Stopped after two consecutive failures")
        require(self.requests < CAMPAIGN["max_requests"], "Request cap reached")
        require(self.token_allowance_consumed + tokens <= CAMPAIGN["max_tokens"], "Token cap reached")
        if self.last_started is not None:
            await asyncio.sleep(max(0.0, self.last_started + INTERVAL_SECONDS - monotonic()))
        self.last_started = monotonic()
        self.requests += 1
        self.token_allowance_consumed += tokens


class HostedFailure(ValueError):
    pass


def sdk_completion(data):
    """Pass provider fields through intact for the existing validator."""
    choices = data.get("choices")
    parsed = []
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                parsed.append(SimpleNamespace(message=None, finish_reason=None))
                continue
            message = choice.get("message")
            parsed.append(SimpleNamespace(
                message=SimpleNamespace(content=message.get("content"), refusal=message.get("refusal"))
                if isinstance(message, dict) else None,
                finish_reason=choice.get("finish_reason"),
            ))
    return SimpleNamespace(choices=parsed, usage=data.get("usage"))


class HostedCompletion:
    model_id = MODEL

    def __init__(self, http, boundary, budget, journal=None):
        self._http = http
        self._boundary = boundary
        self.budget = budget
        self.journal = journal
        self.attempts = []
        self.raw_completion = None
        self._lock = asyncio.Lock()

    async def create(self, *, case_id, rows, expected_payload, model, **kwargs):
        require(model == MODEL, "Unexpected hosted model")
        payload = self._boundary.payload(case_id, rows, **kwargs)
        require(payload == expected_payload, "Hosted payload differs from paired fixture control")
        async with self._lock:
            if self.journal:
                recovered = self.journal.recover_completion(case_id)
                if recovered is not None:
                    self.raw_completion = recovered
                    return sdk_completion(recovered)
            return await self._complete(case_id, payload)

    async def condense(self, case_id, payload):
        """Dispatch an authorized condensation request.

        A condensation request has no answer-prompt binding, so it is accounted
        in the transport attempts rather than the checkpoint journal.
        """
        return await self._complete(case_id, payload, condensation=True)

    async def _complete(self, case_id, payload, *, condensation=False):
        # Include the complete UTF-8 wire body, output cap and chat framing.
        # Charge this reservation even for failed attempts and omitted usage.
        reserved = payload_reservation(payload)
        for retry in range(CAMPAIGN["retry_limit"] + 1):
            await self.budget.reserve(reserved)
            start = perf_counter()
            attempt = {"request": self.budget.requests, "usage": None, "http_status": None,
                       "reserved_tokens": reserved, "started_utc": utc_now(), "outcome": "in_flight"}
            if condensation:
                attempt["condensation"] = True
            self.attempts.append(attempt)
            journal_record = None
            if self.journal and not condensation:
                # The journal's own ordinal: a condensation request is a real
                # dispatch but has no answer-prompt binding to journal.
                journal_record = {**attempt, "request": self.journal.budget().requests + 1}
                self.journal.start_attempt(case_id, digest(payload), journal_record)
            try:
                self._http.cookies.clear()
                async with asyncio.timeout(ATTEMPT_SECONDS):
                    async with self._http.stream(
                        "POST", ENDPOINT, content=payload, follow_redirects=False,
                        headers={"Authorization": "Bearer free", "Content-Type": "application/json",
                                 "Accept-Encoding": "identity"},
                    ) as response:
                        attempt["http_status"] = response.status_code
                        size = 0
                        body = bytearray()
                        if response.is_success:
                            async for block in response.aiter_bytes():
                                size += len(block)
                                if size > MAX_RESPONSE_BYTES:
                                    break
                                body.extend(block)
            except (httpx.RequestError, TimeoutError) as exc:
                attempt["outcome"] = "transport_failure"
                attempt["transport_error"] = transport_error(exc)
                retryable = True
            else:
                status = attempt["http_status"]
                if 200 <= status < 300:
                    try:
                        data = (json.loads(body, object_pairs_hook=unique_keys, parse_constant=_reject_constant)
                                if size <= MAX_RESPONSE_BYTES else None)
                    except (ValueError, RecursionError):
                        data = None
                    if not isinstance(data, dict):
                        data = {}
                    attempt["usage"] = data.get("usage")
                    attempt["response_model"] = data.get("model")
                    charge = token_charge(attempt)
                    if charge > reserved:
                        self.budget.token_allowance_consumed += charge - reserved
                        attempt["outcome"] = "usage_exceeded_reservation"
                        raise HostedFailure("Provider usage exceeded reserved allowance")
                    if data.get("model") not in (None, MODEL):
                        attempt["outcome"] = "unexpected_response_model"
                        raise HostedFailure("Provider reported an unexpected model")
                    attempt["outcome"] = "completion_received"
                    # No secondary API or unrelated response metadata is consumed.
                    result = sdk_completion(data)
                    self.raw_completion = {
                        "choices": [
                            {"finish_reason": choice.finish_reason,
                             "message": vars(choice.message) if choice.message is not None else None}
                            for choice in result.choices
                        ],
                        "usage": result.usage,
                        "model": data.get("model"),
                    }
                    return result
                attempt["outcome"] = "http_failure"
                retryable = status == 408 or 500 <= status < 600
                attempt["retryable"] = retryable
            finally:
                attempt["latency_ms"] = round((perf_counter() - start) * 1000, 3)
                if attempt["outcome"] != "in_flight":
                    attempt["ended_utc"] = utc_now()
                    if journal_record is not None:
                        journal_record.update({key: value for key, value in attempt.items() if key != "request"})
                        self.journal.finish_attempt(journal_record, self.raw_completion)

            self.budget.consecutive_failures += 1
            if not retryable or self.budget.consecutive_failures >= 2 or retry:
                raise HostedFailure(attempt["outcome"])
            await asyncio.sleep(RETRY_SECONDS)


def _reject_constant(_):
    raise ValueError("Non-JSON constant")

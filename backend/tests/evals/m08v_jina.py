"""Quarantined Jina transport and vector cache for the fixed M-08V study."""

import asyncio
import json
import math
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from time import monotonic, perf_counter

import httpx

from tests.evals.hosted_generation import transport_error
from tests.evals.m08v import JINA_DIMENSIONS, JINA_MODEL
from tests.evals.m09v_checkpoint import TRANSPORT_ERRORS, atomic_write
from tests.evals.scoring import canonical, digest, require, unique_keys


ENDPOINT = "https://api.jina.ai/v1/embeddings"
QUERY, PASSAGE = "retrieval.query", "retrieval.passage"
MAX_ATTEMPTS, MAX_TOKENS = 200, 100_000
INTERVAL, DEADLINE, MAX_BODY = 3, 75, 64 * 1024
CONFIG = {
    "endpoint": ENDPOINT, "method": "POST", "model": JINA_MODEL, "dimensions": JINA_DIMENSIONS,
    "provider_revision": "unverified", "tasks": [QUERY, PASSAGE], "normalization_request": "provider default",
    "serialization": "canonical-json-v1", "token_reservation": "2 * serialized_request_bytes + 64",
    "connect_seconds": 10, "read_seconds": 60, "attempt_seconds": DEADLINE,
    "interval_seconds": INTERVAL, "max_attempts": MAX_ATTEMPTS, "max_input_tokens": MAX_TOKENS,
    "consecutive_failure_limit": 2, "redirects": False, "trust_env": False,
}
CONFIG_SHA = digest(canonical(CONFIG))


def payload(task, text):
    require(task in (QUERY, PASSAGE) and isinstance(text, str) and bool(text), "Invalid embedding input")
    return canonical({"model": JINA_MODEL, "dimensions": JINA_DIMENSIONS, "task": task,
                      "input": text if task == QUERY else [text]})


def request_sha(task, text):
    return digest(payload(task, text))


def reservation(raw):
    return 2 * len(raw) + 64


def validated_vector(vector):
    require(isinstance(vector, list) and len(vector) == JINA_DIMENSIONS, "Invalid vector length")
    require(all((type(x) is float and math.isfinite(x))
                or (type(x) is int and -(2 ** 63) <= x < 2 ** 63) for x in vector),
            "Invalid vector value")
    norm = math.hypot(*vector)
    require(math.isfinite(norm) and norm > 0, "Invalid vector norm")
    return norm


def parse_response(raw, attempt):
    data = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(data, dict), "Invalid embedding response")
    usage = data.get("usage")
    if isinstance(usage, dict):
        for field in ("total_tokens", "prompt_tokens"):
            value = usage.get(field)
            if type(value) is int and value >= 0:
                attempt["usage"][field] = value
    require(bool(attempt["usage"]) and max(attempt["usage"].values()) > 0, "Missing embedding token usage")
    require(data.get("model") == JINA_MODEL, "Unexpected embedding model")
    rows = data.get("data")
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
            and type(rows[0].get("index")) is int and rows[0]["index"] == 0, "Unexpected embedding indices")
    vector = rows[0].get("embedding")
    return vector, validated_vector(vector)


@asynccontextmanager
async def jina_http():
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(60, connect=10, write=10, pool=10)) as client:
        yield client


def dedicated_key(free_tokens, minimum):
    require(type(free_tokens) is int and minimum <= free_tokens <= MAX_TOKENS,
            "An explicit free-only token allowance covering the plan is required")
    key = os.environ.get("JINA_EVAL_API_KEY", "")
    require(bool(key) and key.isascii() and key.isprintable() and not any(c.isspace() for c in key),
            "JINA_EVAL_API_KEY is missing or invalid")
    return key


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class HostedJina:
    """Serial transport with a write-ahead budget and a frozen input allowlist."""

    def __init__(self, http, key, plan, free_tokens, directory):
        self._http = http
        self._key = key
        self._plan = dict(plan)
        self._order = list(plan)
        self._limit = free_tokens
        self._dir = directory
        self._started = -math.inf
        self._in_flight = False
        self._stopped = False
        self._failures = 0
        self._charged = 0
        self.attempts = []
        self.entries = {}

    def snapshot(self, state):
        manifest = {
            "state": state, "configuration": CONFIG, "configuration_sha256": CONFIG_SHA,
            "confirmed_free_input_tokens": self._limit, "charged_input_tokens": self._charged,
            "attempts": self.attempts, "entries": self.entries,
            "plan_sha256": digest(canonical(list(self._plan))), "planned_vectors": len(self._plan),
        }
        atomic_write(self._dir / "vector-manifest.json", canonical(manifest) + b"\n")

    async def embed(self, task, text):
        raw = payload(task, text)
        key = digest(raw)
        require(self._plan.get(key) == (task, text), "Input is outside the authorized synthetic plan")
        require(not self._stopped and not self._in_flight, "Embedding collection is stopped or already active")
        require(len(self.entries) < len(self._order) and key == self._order[len(self.entries)],
                "Embedding input is out of collection order")
        self._in_flight = True
        try:
            for _ in range(2):
                result = await self._attempt(raw, key, task, text)
                if result:
                    return
                if self._stopped:
                    break
            raise ValueError(f"Embedding collection stopped ({self.attempts[-1]['outcome']})")
        finally:
            self._in_flight = False

    async def _attempt(self, raw, key, task, text):
        reserved = reservation(raw)
        require(len(self.attempts) < MAX_ATTEMPTS and self._charged + reserved <= self._limit,
                "Embedding attempt or free-token ceiling reached")
        await asyncio.sleep(max(0, INTERVAL - (monotonic() - self._started)))
        attempt = {"number": len(self.attempts) + 1, "request_sha256": key, "reserved_input_tokens": reserved,
                   "usage": {}, "started_utc": utc_now(), "http_status": None, "outcome": "in_flight"}
        self.attempts.append(attempt)
        self._charged += reserved
        self.snapshot("collecting")
        self._started = monotonic()
        started = perf_counter()
        vector = None
        try:
            async with asyncio.timeout(DEADLINE):
                async with self._http.stream(
                    "POST", ENDPOINT, content=raw, follow_redirects=False,
                    headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
                             "Accept-Encoding": "identity"},
                ) as response:
                    status = response.status_code
                    attempt["http_status"] = status
                    if status == 200:
                        body = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            require(len(body) + len(chunk) <= MAX_BODY, "Embedding response is oversized")
                            body.extend(chunk)
                        vector, norm = parse_response(body, attempt)
                        attempt["outcome"] = "embedded"
                    else:
                        attempt["outcome"] = "rate_limited" if status == 429 else "http_failure"
                        self._stopped = status < 500 and status not in (408, 425)
        except (httpx.RequestError, TimeoutError) as error:
            attempt["outcome"] = transport_error(error)
        except (ValueError, OverflowError, RecursionError):
            attempt["outcome"] = "invalid_response"
        finally:
            attempt["latency_ms"] = round((perf_counter() - started) * 1000, 3)
            observed = max(attempt["usage"].values(), default=0)
            if observed > reserved:
                self._charged += observed - reserved
                self._stopped = True
                attempt["outcome"] = "usage_exceeded_reservation"
            if attempt["outcome"] == "embedded":
                vector_bytes = canonical(vector)
                atomic_write(self._dir / f"{key}.json", vector_bytes)
                self.entries[key] = {
                    "task": task, "input_sha256": digest(text.encode()), "request_sha256": key,
                    "configuration_sha256": CONFIG_SHA, "output_sha256": digest(vector_bytes), "l2_norm": norm,
                    "response_model": JINA_MODEL, "response_index": 0,
                }
                self._failures = 0
            else:
                self._failures += 1
                self._stopped |= self._failures >= 2
            self.snapshot("stopped" if self._stopped else "collecting")
        return attempt["outcome"] == "embedded"


def verify_attempts(manifest, plan):
    attempts = manifest["attempts"]
    limit = manifest["confirmed_free_input_tokens"]
    require(isinstance(attempts, list) and len(plan) <= len(attempts) <= MAX_ATTEMPTS
            and type(limit) is int and 0 < limit <= MAX_TOKENS, "Invalid cached attempt budget")
    charged, successes, failures = 0, [], 0
    keys = list(plan)
    for ordinal, attempt in enumerate(attempts, 1):
        key = attempt["request_sha256"]
        require(len(successes) < len(keys) and key == keys[len(successes)]
                and attempt["number"] == ordinal, "Cached attempt order changed")
        tokens = reservation(payload(*plan[key]))
        usage = attempt["usage"]
        require(tokens == attempt["reserved_input_tokens"] and isinstance(usage, dict)
                and usage.keys() <= {"total_tokens", "prompt_tokens"}
                and all(type(value) is int and 0 <= value <= tokens for value in usage.values()),
                "Invalid cached token accounting")
        charged += tokens
        if attempt["outcome"] == "embedded":
            require(attempt["http_status"] == 200 and max(usage.values(), default=0) > 0,
                    "Invalid successful attempt")
            successes.append(key)
            failures = 0
        else:
            failures += 1
            status = attempt["http_status"]
            require(failures == 1 and (status is None or type(status) is int
                                      and (status in (200, 408, 425) or 500 <= status <= 599))
                    and attempt["outcome"] in TRANSPORT_ERRORS | {"invalid_response", "http_failure"},
                    "Completed cache contains a terminal failure")
    require(successes == keys and charged == manifest["charged_input_tokens"] <= limit,
            "Incomplete or inconsistent cached attempt accounting")


class CachedJina:
    """Verify once, then give both engines identical vectors without any network client."""

    provider_id, model_id, dimensions = "jina-eval", JINA_MODEL, JINA_DIMENSIONS

    def __init__(self, directory, plan):
        contents = (directory / "vector-manifest.json").read_bytes()
        manifest = json.loads(contents, object_pairs_hook=unique_keys)
        require(manifest["state"] == "complete" and manifest["configuration"] == CONFIG
                and manifest["configuration_sha256"] == CONFIG_SHA
                and manifest["plan_sha256"] == digest(canonical(list(plan)))
                and set(manifest["entries"]) == set(plan) and manifest["planned_vectors"] == len(plan),
                "Incomplete or incompatible vector manifest")
        verify_attempts(manifest, plan)
        self._vectors = {}
        self.manifest_sha256 = digest(contents)
        self.used = set()
        for key, (task, text) in plan.items():
            entry = manifest["entries"][key]
            raw = (directory / f"{key}.json").read_bytes()
            require(entry["output_sha256"] == digest(raw), "Cached vector hash mismatch")
            vector = json.loads(raw)
            require(raw == canonical(vector) and validated_vector(vector) == entry["l2_norm"]
                    and entry["input_sha256"] == digest(text.encode())
                    and entry["request_sha256"] == request_sha(task, text) == key
                    and entry["configuration_sha256"] == CONFIG_SHA and entry["task"] == task
                    and entry["response_model"] == JINA_MODEL
                    and type(entry["response_index"]) is int and entry["response_index"] == 0,
                    "Cached vector provenance mismatch")
            self._vectors[key] = vector

    def _get(self, task, text):
        key = request_sha(task, text)
        require(key in self._vectors, "Embedding is missing from the pinned cache")
        self.used.add(key)
        return self._vectors[key].copy()

    async def embed_page(self, text, position):
        return self._get(PASSAGE, text)

    async def embed_query(self, text):
        return self._get(QUERY, text)

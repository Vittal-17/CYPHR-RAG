"""Quota-aware, mock-only wire and durable run journal for MODEL-DEV-01."""

import asyncio
import json
from collections import Counter
from contextlib import contextmanager
from math import hypot, isfinite

import httpx

from app.domains.freellm_beta import retry_after
from tests.evals.hosted_generation import transport_error
from tests.evals.m09v_checkpoint import atomic_write, checkpoint_lock
from tests.evals.scoring import canonical, digest, require, unique_keys


PROVIDERS = {
    "embedding": ("jina", "https://api.jina.ai/v1/embeddings", "jina-embeddings-v3"),
    "utility": ("groq", "https://api.groq.com/openai/v1/chat/completions", "openai/gpt-oss-20b"),
    "generation": ("freellm", "https://api.apisfreellm.com/v1/chat/completions", "free-ai"),
}
ROLES = {"passage": "embedding", "query": "embedding", "original": "utility", "r1": "utility",
         "entity": "utility", "generation": "generation"}


class RunStopped(ValueError):
    """The journal holds the reason. A stopped run has no dispatch path."""


class MockClock:
    """Deterministic synthetic elapsed milliseconds. Never waits on wall time."""

    def __init__(self):
        self.now = 0

    async def wait(self, millis):
        self.now += millis


def mock_allowances(plan):
    result = {}
    for provider, caps in plan["quota_planning_ceilings"].items():
        result[provider] = {
            **caps, "free_only": True, "confirmed_meter": True, "confirmed_shared_budget": True,
            "valid_until_ms": plan["limits"]["absolute_execution_seconds"] * 1000,
            "input_tpm": None, "output_tpm": None,
        }
    return result


def positive(value):
    return type(value) is int and value > 0


def allowance_profiles(plan, allowances):
    require(set(allowances) == {items[0] for items in PROVIDERS.values()}, "All three quota profiles are required")
    result = {}
    for provider, data in allowances.items():
        ceiling = plan["quota_planning_ceilings"][provider]
        require(all(data.get(flag) is True for flag in ("free_only", "confirmed_meter", "confirmed_shared_budget"))
                and positive(data.get("valid_until_ms")), "Free allowance, token meter or shared capacity unconfirmed")
        require(all(positive(data.get(key)) for key in ("balance_requests", "balance_tokens", "rpm")),
                "Missing account or egress allowance")
        require(data.get("tpm") is None if ceiling["tpm"] is None else positive(data.get("tpm")),
                "Missing rolling token cap")
        require(all(data.get(key) is None or positive(data[key]) for key in ("input_tpm", "output_tpm")),
                "Invalid separate token cap")
        result[provider] = {key: min(data[key], maximum) if maximum is not None else None
                            for key, maximum in ceiling.items()}
        result[provider].update({key: data.get(key) for key in ("valid_until_ms", "input_tpm", "output_tpm")})
    return result


class Journal:
    def __init__(self, directory, state, max_bytes):
        self.directory, self.state, self.max_bytes = directory, state, max_bytes

    def encoded(self):
        raw_state = canonical(self.state)
        record = canonical({"state": self.state, "sha256": digest(raw_state)})
        size = len(record) + sum(row.get("saved_bytes", 0) for row in
                                 self.state["attempts"] + self.state["completed_cases"])
        require(size <= self.max_bytes, "Run artifact cap exceeded")
        return record

    def save(self):
        atomic_write(self.directory / "journal.json", self.encoded())

    def stop(self, code):
        self.state.update(status="stopped", stop_reason=code)
        self.save()

    def retain(self, row, filename, payload):
        raw = canonical(payload)
        row.update(saved_bytes=len(raw), saved_sha256=digest(raw))
        try:
            self.encoded()  # Verify the cap before writing the projection or its reference.
            atomic_write(self.directory / filename, raw)
        except BaseException:
            row.pop("saved_bytes")
            row.pop("saved_sha256")
            raise

    def retain_case(self, payload):
        completed = self.state["completed_cases"]
        row = {"key": payload["key"]}
        completed.append(row)
        try:
            self.retain(row, f"case-{len(completed):02d}.json", payload)
            self.save()
        except BaseException:
            completed.pop()
            raise


@contextmanager
def fresh_journal(path, plan, allowances):
    require(plan["approval"]["status"] == "pending" and plan["approval"]["allow_paid"] is False
            and plan["approval"]["live_transport_included"] is False and plan["limits"]["authorized_spend"] == 0
            and plan["limits"]["retries"] == 0 and plan["limits"]["concurrency"] == 1,
            "Mock-only, serial, zero-spend policy required")
    profiles = allowance_profiles(plan, allowances)
    path.mkdir(mode=0o700)  # Refuse every existing path, including completed or stopped runs.
    with checkpoint_lock(path):
        state = {"schema": "cyphr-model-dev-journal-v2", "mode": "mock-only",
                 "plan_sha256": digest(canonical(plan)), "allowances_sha256": digest(canonical(profiles)),
                 "status": "running", "stop_reason": None, "attempts": [], "completed_cases": [],
                 "remaining": {name: {"requests": cap["balance_requests"], "tokens": cap["balance_tokens"]}
                               for name, cap in profiles.items()}}
        result = Journal(path, state, plan["limits"]["max_run_artifact_bytes"])
        result.save()
        try:
            yield result, profiles
        finally:
            if state["status"] == "running":
                result.stop("incomplete_exit")


def read_journal(path, plan):
    """Verify a local journal and sealed response files, without admitting any request."""
    file = path / "journal.json"
    require(not path.is_symlink() and path.stat().st_mode & 0o077 == 0, "Journal directory is not private")
    require(file.stat().st_size <= plan["limits"]["max_run_artifact_bytes"], "Journal exceeds size cap")
    raw = file.read_bytes()
    data = json.loads(raw, object_pairs_hook=unique_keys)
    state = data["state"]
    require(digest(canonical(state)) == data["sha256"] and state["schema"] == "cyphr-model-dev-journal-v2"
            and state["plan_sha256"] == digest(canonical(plan)) and state["mode"] == "mock-only"
            and state["status"] in {"running", "completed", "stopped"}
            and len(state["attempts"]) <= plan["limits"]["attempts"],
            "Journal integrity failure")
    def verify_saved(filename, row):
        saved = path / filename
        require(not saved.is_symlink() and saved.stat().st_size == row["saved_bytes"]
                and row["saved_bytes"] <= plan["limits"]["max_run_artifact_bytes"]
                and digest(saved.read_bytes()) == row["saved_sha256"], "Cached response hash mismatch")

    for count, row in enumerate(state["attempts"], 1):
        require(row["attempt"] == count, "Attempt sequence error")
        if "saved_sha256" in row and row["outcome"] == "completion_received":
            verify_saved(f"{count:03d}.response.json", row)
    completed = state["completed_cases"]
    require(len({row["key"] for row in completed}) == len(completed) <= plan["design"]["cases"], "Duplicate case")
    for count, row in enumerate(completed, 1):
        verify_saved(f"case-{count:02d}.json", row)
    return state


def seal_interrupted(path, plan):
    """Explicitly seal an orphaned journal. The original reservations stay charged."""
    require(not path.is_symlink() and path.stat().st_mode & 0o077 == 0, "Journal directory is not private")
    with checkpoint_lock(path):
        state = read_journal(path, plan)
        if state["status"] == "running":
            for row in state["attempts"]:
                if row["outcome"] == "in_flight":
                    row["outcome"] = "interrupted_in_flight"
            Journal(path, state, plan["limits"]["max_run_artifact_bytes"]).stop("interrupted")
        return state


def usage_record(data, role):
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    if ROLES[role] == "embedding":
        total = usage.get("total_tokens")
        prompt = usage.get("prompt_tokens", total)
        if type(prompt) is int and prompt >= 0 and (total is None or type(total) is int and prompt == total):
            return {"input_tokens": prompt, "output_tokens": 0, "total_tokens": prompt, "reasoning_tokens": None}
        return None
    prompt, output, total = (usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens"))
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    if (any(type(n) is not int or n < 0 for n in (prompt, output, total)) or prompt + output != total
            or (reasoning is not None and (type(reasoning) is not int or not 0 <= reasoning <= output))):
        return None
    return {"input_tokens": prompt, "output_tokens": output, "total_tokens": total, "reasoning_tokens": reasoning}


def response_data(raw, role, model):
    def reject_number(_):
        raise ValueError("Nonfinite JSON number")

    data = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_number)
    require(isinstance(data, dict) and data.get("model") == model, "Wrong model or envelope")
    usage = data.get("usage")
    # Keep only accounting fields. Retain refusals and finish metadata for the real validator.
    clean = {"model": model, "usage": None}
    if isinstance(usage, dict):
        clean["usage"] = {key: val for key in ("total_tokens", "prompt_tokens", "completion_tokens")
                          if type(val := usage.get(key)) is int and 0 <= val < 2**63}
        details = usage.get("completion_tokens_details")
        if isinstance(details, dict) and type(reasoning := details.get("reasoning_tokens")) is int:
            clean["usage"]["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    if ROLES[role] == "embedding":
        rows = data.get("data")
        require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict), "Unexpected vector count")
        vec, index = rows[0].get("embedding"), rows[0].get("index")
        require(type(index) is int and index == 0 and isinstance(vec, list) and len(vec) == 768
                and all(type(value) in (int, float) and isfinite(value) for value in vec)
                and 0 < hypot(*vec) < float("inf"), "Bad vector shape")
        clean["data"] = [{"index": index, "embedding": vec}]
    else:
        choices = data.get("choices")
        require(isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict), "Unexpected choices")
        choice = choices[0]
        msg = choice.get("message")
        require(isinstance(msg, dict), "Unexpected completion message")
        # Leave missing content and non-stop replies visible to production validation.
        fields = ("role", "content", "refusal")
        clean_msg = {key: msg.get(key) for key in fields}
        require(all(value is None or isinstance(value, str) for value in clean_msg.values()), "Bad completion field")
        for key in ("tool_calls", "function_call"):
            clean_msg[key] = True if msg.get(key) else None  # Keep blocking signal without unrelated payloads.
        finish = choice.get("finish_reason")
        require(finish is None or isinstance(finish, str), "Bad finish reason")
        clean["choices"] = [{"message": clean_msg, "finish_reason": finish}]
    return clean, usage_record(data, role)


class MockWire:
    def __init__(self, plan, journal, profiles, *, clock=None, respond=None):
        self.plan, self.journal, self.profiles = plan, journal, profiles
        self.clock = clock or MockClock()
        self.respond = respond or self.success
        self.counts, self.cache_hits = Counter(), Counter()
        self.ledger = journal.state["attempts"]
        self.examples, self.cache, self.inspections = {}, {}, []
        self.reserved = 0
        self.lock = asyncio.Lock()

    def success(self, request, raw):
        headers = {}
        if str(request.url) == PROVIDERS["generation"][1]:
            left = self.journal.state["remaining"]["freellm"]
            headers = {f"x-ratelimit-remaining-{key}": str(value) for key, value in left.items()}
        return httpx.Response(200, content=raw, headers=headers)

    def stop(self, reason):
        self.journal.stop(reason)
        raise RunStopped(reason)

    def bound(self, stage, role, body):
        provider, target, model = PROVIDERS[stage]
        spec = self.plan["models"][stage]
        limits = self.plan["limits"]
        require(ROLES[role] == stage and (spec["provider"], spec["endpoint"], spec["model"]) ==
                (provider, target, model) and body["model"] == model, "Wrong request destination")
        input_cap = limits["input_tokens_by_role"][role]
        output_cap = limits["output_tokens_by_role"][role]
        if stage == "embedding":
            value = body.get("input")
            shape_ok = isinstance(value, str) if role == "query" else (
                isinstance(value, list) and len(value) == 1 and isinstance(value[0], str))
            require(set(body) == {"model", "task", "dimensions", "input"} and shape_ok
                    and body["dimensions"] == 768 and body["task"] == spec[f"{role}_task"], "Wrong embedding shape")
        else:
            extra = {"include_reasoning"} if stage == "utility" else {"stream"}
            require(set(body) == {"model", "messages", "temperature", "max_completion_tokens"} | extra
                    and body["temperature"] == spec["temperature"] and body["max_completion_tokens"] == output_cap
                    and (body["include_reasoning"] is False if stage == "utility" else body["stream"] is False),
                    "Wrong completion shape")
        encoded = canonical(body)
        require(len(encoded) <= limits["max_request_bytes"], "Request byte cap exceeded")
        # Inspect request sizes in mock mode. These byte guards are not a
        # claim about the providers' tokenizer or hidden chat templates.
        if stage == "embedding":
            guard = len((value if role == "query" else value[0]).encode())
        else:
            guard = len(encoded) + (limits["freellm_framing_byte_guard"] if provider == "freellm" else 0)
        require(guard <= input_cap, "Mock input byte guard exceeded")
        return provider, target, model, encoded, input_cap, output_cap, guard

    def rolling_delay(self, provider, start, new):
        cap = self.profiles[provider]
        window = [row for row in self.ledger if row["provider"] == provider and row["start_ms"] > start - 60000]
        fields = {"rpm": None, "tpm": "reserved_tokens", "input_tpm": "input_reserve", "output_tpm": "output_reserve"}
        for key, field in fields.items():
            limit = cap[key]
            if limit is None:
                continue
            if (1 if field is None else new[field]) > limit:
                self.stop("per_request_exceeds_rolling_capacity")
        while any(cap[key] is not None and (
            len(window) + 1 if field is None else sum(row[field] for row in window) + new[field]
        ) > cap[key] for key, field in fields.items()):
            start = max(start, window[0]["start_ms"] + 60000)
            window = [row for row in window if row["start_ms"] > start - 60000]
        return start

    async def post(self, stage, role, body, payload, *, case=None, arm=None, reuse=False):
        async with self.lock:
            if self.journal.state["status"] != "running":
                raise RunStopped("journal_closed")
            try:
                provider, target, model, encoded, inputs, outputs, guard = self.bound(stage, role, body)
                require(reuse == (role in {"passage", "query", "r1"}), "Unapproved cache policy")
            except (ValueError, KeyError, TypeError):
                self.stop("request_boundary_rejected")
            key = target, role, digest(encoded), case if role == "r1" else None
            if reuse and key in self.cache:
                self.cache_hits[role] += 1
                return self.cache[key]
            limits = self.plan["limits"]
            debit = inputs + outputs
            if (len(self.ledger) >= limits["attempts"] or self.reserved + debit > limits["reserved_tokens"]
                    or self.counts[role] >= limits["requests_by_role"][role]):
                self.stop("study_cap")
            balance = self.journal.state["remaining"][provider]
            if balance["requests"] < 1 or balance["tokens"] < debit:
                self.stop("no_verified_allowance")
            now = self.clock.now
            gap = limits["minimum_start_gap_seconds"] * 1000
            start = max(now, self.ledger[-1]["start_ms"] + gap) if self.ledger else now
            row = {"endpoint": target, "method": "POST", "provider": provider, "role": role, "case": case, "arm": arm,
                   "attempt": len(self.ledger) + 1, "request_sha256": key[2], "request_bytes": len(encoded),
                   "input_reserve": inputs, "output_reserve": outputs, "reserved_tokens": debit,
                   "mock_input_byte_guard": guard, "usage": None, "outcome": "in_flight"}
            start = self.rolling_delay(provider, start, row)
            cutoff = min(limits["absolute_execution_seconds"] * 1000,
                         *(cap["valid_until_ms"] for cap in self.profiles.values()))
            if start + limits["attempt_seconds"] * 1000 > cutoff:
                self.stop("deadline_or_allowance_expiry")
            if start > now:
                await self.clock.wait(start - now)
            row["start_ms"] = start
            self.ledger.append(row)
            balance["requests"] -= 1
            balance["tokens"] -= debit
            self.counts[role] += 1
            self.reserved += debit
            self.journal.save()
            self.inspections.append({"attempt": row["attempt"], "body": body})
            try:
                data = await self.exchange(row, encoded, payload, model, balance)
                self.journal.retain(row, f'{row["attempt"]:03d}.response.json', data)
            except RunStopped:
                raise
            except asyncio.CancelledError:
                row["outcome"] = "uncertain_cancellation"
                self.journal.stop(row["outcome"])
                raise
            except (httpx.HTTPError, TimeoutError) as exc:
                row["outcome"] = "transport_failure"
                self.stop(transport_error(exc))
            except (ValueError, OverflowError, RecursionError, OSError):
                row["outcome"] = "malformed_response_or_storage_failure"
                self.stop(row["outcome"])
            row["outcome"] = "completion_received"
            self.journal.save()
            self.examples.setdefault(role, body)
            if reuse:
                self.cache[key] = data
            return data

    async def exchange(self, row, encoded, payload, model, balance):
        target, provider = row["endpoint"], row["provider"]
        limits = self.plan["limits"]
        authorization = "Bearer free" if provider == "freellm" else None

        def intercept(request):
            require(request.method == "POST" and str(request.url) == target and request.content == encoded
                    and request.headers.get("authorization") == authorization, "Unexpected mock dispatch")
            return self.respond(request, canonical(payload))

        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if authorization:
            headers["Authorization"] = authorization
        http_timeout = httpx.Timeout(limits["read_seconds"], connect=limits["connect_seconds"],
                                     write=limits["connect_seconds"], pool=limits["connect_seconds"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(intercept), timeout=http_timeout,
                                     trust_env=False, follow_redirects=False) as client:
            async with asyncio.timeout(limits["attempt_seconds"]):
                async with client.stream("POST", target, content=encoded, headers=headers) as response:
                    row["http_status"] = response.status_code
                    if response.status_code == 429:
                        row["outcome"] = "rate_limited"
                        row["retry_after_seconds"] = retry_after(response.headers.get("Retry-After"))
                        self.stop("rate_limited")
                    if response.status_code != 200:
                        row["outcome"] = "http_failure"
                        self.stop("http_failure")
                    require(response.headers.get("content-encoding", "identity").lower() == "identity",
                            "Encoded response refused")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        require(len(body) + len(chunk) <= limits["max_response_bytes"], "Response byte cap exceeded")
                        body.extend(chunk)
                    row["response_bytes"] = len(body)
                    row["response_sha256"] = digest(body)
                    data, usage = response_data(body, row["role"], model)
                    row["usage"] = usage
                    raw_usage = data["usage"] or {}
                    prompt = raw_usage.get("prompt_tokens", 0)
                    output = raw_usage.get("completion_tokens", 0)
                    reasoning = max(0, raw_usage.get("completion_tokens_details", {}).get("reasoning_tokens", 0))
                    lower_bound = max(raw_usage.get("total_tokens", 0), prompt + max(output, reasoning))
                    if (prompt > row["input_reserve"] or max(output, reasoning) > row["output_reserve"]
                            or lower_bound > row["reserved_tokens"]):
                        row["outcome"] = "usage_exceeded_reservation"
                        row["reported_lower_bound_tokens"] = lower_bound
                        balance["tokens"] -= max(0, lower_bound - row["reserved_tokens"])
                        self.stop(row["outcome"])
                    if provider == "freellm":
                        observed = {}
                        for key in ("requests", "tokens"):
                            value = response.headers.get(f"x-ratelimit-remaining-{key}", "")
                            if not value.isascii() or not value.isdecimal() or len(value) > 12:
                                row["outcome"] = "shared_ip_headers_unverified"
                                self.stop(row["outcome"])
                            observed[key] = int(value)
                            balance[key] = min(balance[key], observed[key])
                        row["upstream_remaining"] = observed
                    elif provider == "groq":
                        value = response.headers.get("x-ratelimit-remaining-requests", "")
                        if value.isascii() and value.isdecimal() and len(value) <= 12:
                            balance["requests"] = min(balance["requests"], int(value))
                    return data

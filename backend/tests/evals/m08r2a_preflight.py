"""MODEL-DEV-01 v3 sealed capability probes. Full-study dispatch is absent."""

import argparse
import asyncio
import json
import os
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from math import hypot
from pathlib import Path
from time import monotonic

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.domains.chat_answers import Evidence, validate_completion
from app.domains.freellm_beta import retry_after
from tests.evals.adapters import ROOT, SCOPE
from tests.evals.hosted_generation import transport_error
from tests.evals.m08r2a_model_dev import completion_from_wire, entity_result, load_plan
from tests.evals.m08r2a_model_wire import (
    PROVIDERS, ROLES, Journal, MockClock, RunStopped, positive, response_data,
)
from tests.evals.m09v_checkpoint import checkpoint_lock, timestamp
from tests.evals.scoring import canonical, digest, require, unique_keys


DIRECTORY = ROOT / "docs/remediation/M-08R2-A/MODEL-DEV-01/V3"
MANIFEST = DIRECTORY / "PREFLIGHT-MANIFEST.json"
EXECUTION = DIRECTORY / "OWNER-EXECUTION.json"
IDS = ("jina-passage", "jina-query", "groq-medium64", "groq-low64", "groq-low128", "groq-low256-entity",
       "freellm-grounded", "freellm-insufficient")
RISK_FIELDS = {"synthetic_privacy_and_terms", "hosted_model_provenance", "small_nonrepresentative_sample",
               "meter_uncertainty"}
METER_SOURCES = {"provider_exact_counter", "provider_documented_upper_bound", "provider_confirmed_upper_bound"}
KEY_VARS = {"jina": "JINA_EVAL_API_KEY", "groq": "GROQ_EVAL_API_KEY"}


def read_json(path, limit=131072):
    require(path.stat().st_size <= limit, "Local record exceeds size cap")
    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def sha_file(path):
    return digest(path.read_bytes())


def load_preflight(*, reviewed_v3=False):
    plan = read_json(MANIFEST)
    revision = read_json(EXECUTION)
    pins = revision["updated_evaluation_sources"]
    require(plan["schema"] == "cyphr-model-dev-v3-preflight"
            and revision["schema"] == "cyphr-model-dev-v3-owner-execution"
            and sha_file(MANIFEST) == revision["reviewed_v3_manifest_sha256"]
            and set(pins) == {"backend/tests/evals/m08r2a_preflight.py", "backend/tests/test_m08r2a_preflight.py"},
            "Wrong preflight revision")
    for path, expected in (plan["pinned_evaluation_sources"] | pins).items():
        require(sha_file(ROOT / path) == expected, "Pinned preflight source changed")
    v2, _, _ = load_plan()
    require(sha_file(DIRECTORY.parent / "EXECUTION-MANIFEST.json") == plan["v2_manifest_sha256"]
            and sha_file(DIRECTORY.parent / "DESIGN.md") == plan["full_study_design_sha256"]
            and v2["source_hashes"]["backend/tests/evals/fixtures/m08r2a_model_dev.json"]
            == plan["full_study_fixture_sha256"], "Full-study seal mismatch")
    source = DIRECTORY / "PREFLIGHT-REQUESTS.json"
    require(sha_file(source) == plan["probes_sha256"], "Preflight fixture changed")
    data = read_json(source)
    probes = data["probes"]
    require(data["schema"] == "cyphr-model-dev-v3-probes" and tuple(probe["id"] for probe in probes) == IDS,
            "Unexpected preflight schedule")
    limits = plan["limits"]
    pre, study, total = (limits[phase] for phase in ("preflight", "full_study", "cumulative"))
    require(pre["attempts"] == 8 and pre["reserved_tokens"] == 50000
            and study == {key: v2["limits"][key] for key in ("attempts", "reserved_tokens")}
            and total == {key: pre[key] + study[key] for key in study}
            and limits["max_spend"] == limits["retries"] == 0
            and plan["live_authority"]["scope"] == "preflight-only"
            and plan["live_authority"]["provider_key_env"] == KEY_VARS, "Campaign limits changed")
    counts, reserves = Counter(), Counter()
    for probe in probes:
        provider, endpoint, model = PROVIDERS[ROLES[probe["role"]]]
        body = probe["body"]
        require((provider, endpoint, model) == (probe["provider"], probe["endpoint"], body["model"])
                and digest(canonical(body)) == plan["probe_body_sha256"][probe["id"]]
                and body.get("max_completion_tokens", 0) == probe["outputs"]
                and positive(probe["inputs"]) and type(probe["outputs"]) is int and probe["outputs"] >= 0
                and len(canonical(body)) <= limits["max_request_bytes"], "Unsealed request")
        counts[provider] += 1
        reserves[provider] += probe["inputs"] + probe["outputs"]
    require(dict(counts) == pre["requests_by_provider"] == {"jina": 2, "groq": 4, "freellm": 2}
            and dict(reserves) == pre["planned_tokens_by_provider"] and sum(reserves.values()) <= 50000,
            "Preflight reservation mismatch")
    if not reviewed_v3:
        plan["owner_execution"] = revision
    return plan, probes, v2["quota_planning_ceilings"]


def hash_value(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def private_parent(path):
    # Bind execution to one owner-controlled path with no alias through a symlink.
    require(path.is_absolute() and path.resolve() == path and path.parent.stat().st_uid == os.getuid()
            and path.parent.stat().st_mode & 0o077 == 0, "Journal parent must be private, owned and canonical")


def verify_approval(plan, probes, ceilings, document, signature, raw_key, directory, *, now):
    authority = plan.get("owner_execution", {})
    require(hash_value(authority.get("owner_ed25519_public_sha256"))
            and digest(raw_key) == authority["owner_ed25519_public_sha256"], "Live owner trust anchor is unset or differs")
    require(str(directory) == authority["one_time_journal_directory"] == document.get("journal_directory"),
            "Live journal destination not authorized")
    private_parent(directory)
    try:
        Ed25519PublicKey.from_public_bytes(raw_key).verify(signature, canonical(document))
    except (ValueError, InvalidSignature):
        raise ValueError("Invalid owner signature") from None
    require(document["schema"] == "cyphr-model-dev-v3-owner-execution" and document["scope"] == "preflight-only"
            and document["plan_sha256"] == digest(canonical(plan)) and document["max_spend"] == 0,
            "Approval does not bind the zero-spend preflight plan")
    require(isinstance(document["owner"], str) and document["owner"].strip()
            and set(document["risk_disposition"]) == RISK_FIELDS
            and all(isinstance(note, str) and note.strip() for note in document["risk_disposition"].values()),
            "Owner risk disposition incomplete")
    expires = timestamp(document["expires_utc"])
    require(timestamp(document["approved_utc"]) <= now < expires, "Owner approval is not current")
    meters = document["meter_bounds"]
    policy = document["meter_policy"]
    require(policy in {"documented_bounds", "reported_usage_research"}, "Invalid meter policy")
    require(set(meters) == set(IDS), "Every sealed body needs conservative meter evidence")
    unknown = 0
    for probe in probes:
        row = meters[probe["id"]]
        require(row["body_sha256"] == plan["probe_body_sha256"][probe["id"]], "Wrong meter body hash")
        if row["source"] == "unverified_research":
            require(policy == "reported_usage_research"
                    and all(row[key] is None for key in ("input_bound", "all_output_bound", "evidence_sha256")),
                    "Research metering must declare unknown bounds explicitly")
            unknown += 1
            continue
        require(row["source"] in METER_SOURCES and hash_value(row["evidence_sha256"])
                and positive(row["input_bound"]) and row["input_bound"] <= probe["inputs"]
                and type(row["all_output_bound"]) is int and 0 <= row["all_output_bound"] <= probe["outputs"],
                "Token bound missing or exceeds reservation")
    require(bool(unknown) == (policy == "reported_usage_research"), "Meter policy does not match evidence")
    allowances = document["allowances"]
    require(set(allowances) == set(ceilings), "Three signed provider allowance profiles required")
    profiles = {}
    first_reserve, second_reserve = (p["inputs"] + p["outputs"] for p in probes[-2:])
    for provider, maximum in ceilings.items():
        row = allowances[provider]
        discovery = row["balance_source"] == "approved_first_sealed_probe"
        require(row["balance_source"] == "provider_account_evidence" or (provider == "freellm" and discovery),
                "Unsupported quota balance source")
        if discovery:
            require(document.get("freellm_first_probe_discovery") == plan["probe_body_sha256"]["freellm-grounded"]
                    and row["requests"] is None and row["tokens"] is None,
                    "First sealed FreeLLM probe requires explicit signed discovery approval")
        expected_scope = {"jina": "evaluation-key", "groq": "free-organization", "freellm": "same-public-ip"}[provider]
        require(row["scope"] == expected_scope and hash_value(row["evidence_sha256"])
                and row["free_only"] is True and row["no_topup_or_overage"] is True
                and row["shared_consumers_accounted_for"] is True, "Provider allowance or billing status unconfirmed")
        as_of = timestamp(row["as_of_utc"])
        valid_until = min(expires, timestamp(row["reset_or_expiry_utc"]),
                          as_of + timedelta(seconds=plan["limits"]["max_evidence_age_seconds"]))
        require(as_of <= now < valid_until, "Allowance evidence is stale")
        if provider == "freellm":
            # FreeLLM resets at UTC midnight. Never carry headroom into the next window.
            reset = timestamp(row["reset_or_expiry_utc"])
            require(as_of.date() == now.date() < reset.date()
                    and reset.hour == reset.minute == reset.second == reset.microsecond == 0
                    and (reset - now).total_seconds() <= 86400, "FreeLLM reset does not bind the current UTC day")
        require(positive(row.get("rpm"))
                and (row.get("tpm") is None if maximum["tpm"] is None else positive(row.get("tpm")))
                and all(row.get(name) is None or positive(row[name]) for name in ("input_tpm", "output_tpm"))
                and type(row.get("separate_token_limits_confirmed")) is bool
                and row["separate_token_limits_confirmed"], "Provider rate evidence incomplete")
        pre = plan["limits"]["preflight"]
        if not discovery:
            require(positive(row["requests"]) and row["requests"] >= pre["requests_by_provider"][provider]
                    and positive(row["tokens"]) and row["tokens"] >= pre["planned_tokens_by_provider"][provider],
                    "Insufficient free provider balance")
        profiles[provider] = {
            "requests": 1 if discovery else min(row["requests"], maximum["balance_requests"]),
            "tokens": first_reserve if discovery else min(row["tokens"], maximum["balance_tokens"]),
            "balance_source": row["balance_source"],
            "rpm": min(row["rpm"], maximum["rpm"]),
            "tpm": min(row["tpm"], maximum["tpm"]) if maximum["tpm"] is not None else None,
            "input_tpm": row.get("input_tpm"), "output_tpm": row.get("output_tpm"),
            "valid_until_ms": int((valid_until-now).total_seconds()*1000),
        }
        if discovery:
            profiles[provider]["second_probe_reserve"] = second_reserve
    require(document.get("freellm_first_probe_discovery") is None
            or profiles["freellm"]["balance_source"] == "approved_first_sealed_probe", "Unapplied discovery approval")
    for probe in probes:
        eligible_start([], probe["provider"], profiles[probe["provider"]], 0, probe)
    return profiles


def mock_profiles(plan, ceilings):
    cap = plan["limits"]
    return {provider: {"requests": caps["balance_requests"], "tokens": caps["balance_tokens"], "rpm": caps["rpm"],
                       "tpm": caps["tpm"], "input_tpm": None, "output_tpm": None,
                       "valid_until_ms": cap["global_deadline_seconds"] * 1000}
            for provider, caps in ceilings.items()}


class LiveClock:
    def __init__(self):
        self.started = monotonic()

    @property
    def now(self):
        return int((monotonic() - self.started) * 1000)

    async def wait(self, millis):
        await asyncio.sleep(millis / 1000)


@contextmanager
def start_journal(directory, plan, profiles, *, mode, approval_hash=None, meter_policy=None):
    if mode == "approved-live-preflight":
        private_parent(directory)
    directory.mkdir(mode=0o700)
    with checkpoint_lock(directory):
        journal = Journal(directory, {
            "schema": "cyphr-model-dev-v3-preflight-journal", "mode": mode, "status": "running", "stop_reason": None,
            "plan_sha256": digest(canonical(plan)), "approval_sha256": approval_hash,
            "allowances_sha256": digest(canonical(profiles)), "attempts": [], "completed_cases": [],
            "remaining": {provider: {key: row[key] for key in ("requests", "tokens")} for provider, row in profiles.items()},
            "initial_admission_limits": {provider: {key: row[key] for key in ("requests", "tokens", "rpm", "tpm",
                                                                              "input_tpm", "output_tpm")}
                                         for provider, row in profiles.items()},
            "balance_sources": {provider: row.get("balance_source", "synthetic_mock") for provider, row in profiles.items()},
            "meter_policy": meter_policy, "started_utc": datetime.now(timezone.utc).isoformat(),
        }, plan["limits"]["max_artifact_bytes"])
        journal.save()
        try:
            yield journal
        finally:
            if journal.state["status"] == "running":
                journal.stop("incomplete_exit")


def inspect_journal(directory, plan, *, seal=False):
    require(not directory.is_symlink() and directory.stat().st_mode & 0o077 == 0, "Journal is not private")
    with checkpoint_lock(directory):
        entry = read_json(directory / "journal.json", plan["limits"]["max_artifact_bytes"])
        state = entry["state"]
        require(entry["sha256"] == digest(canonical(state)) and state["plan_sha256"] == digest(canonical(plan))
                and state["schema"] == "cyphr-model-dev-v3-preflight-journal", "Journal integrity mismatch")
        require([row["probe"] for row in state["attempts"]] == list(IDS[:len(state["attempts"])]),
                "Journal attempt order mismatch")
        for index, row in enumerate(state["attempts"], 1):
            if row["outcome"] == "received":
                path = directory / f"{index:02d}.response.json"
                require(not path.is_symlink() and path.stat().st_size == row["saved_bytes"]
                        and row["saved_bytes"] <= plan["limits"]["max_artifact_bytes"]
                        and sha_file(path) == row["saved_sha256"], "Saved preflight response mismatch")
        if seal and state["status"] == "running":
            for row in state["attempts"]:
                if row["outcome"] == "in_flight":
                    row["outcome"] = "interrupted_in_flight"
            Journal(directory, state, plan["limits"]["max_artifact_bytes"]).stop("interrupted")
        return state


def credential_headers():
    tokens = {provider: os.environ.get(variable) for provider, variable in KEY_VARS.items()}
    require(all(isinstance(value, str) and 1 <= len(value) <= 1024 and all(33 <= ord(ch) <= 126 for ch in value)
                for value in tokens.values()), "Missing or invalid dedicated evaluation credential")
    return {**{provider: "Bearer " + value for provider, value in tokens.items()}, "freellm": "Bearer free"}


def eligible_start(attempts, provider, profile, start, probe):
    fields = {"rpm": (None, 1), "tpm": ("reserved_tokens", probe["inputs"] + probe["outputs"]),
              "input_tpm": ("input_reserve", probe["inputs"]), "output_tpm": ("output_reserve", probe["outputs"])}
    require(all(profile[limit] is None or added <= profile[limit] for limit, (_, added) in fields.items()),
            "Single probe exceeds rolling allowance")
    while True:
        active = [row for row in attempts if row["provider"] == provider and row["start_ms"] > start - 60000]
        if all(profile[limit] is None or added + (sum(row[field] for row in active) if field else len(active))
               <= profile[limit] for limit, (field, added) in fields.items()):
            return start
        start = active[0]["start_ms"] + 60000


def assess(probe, data, usage):
    expected = probe["expected"]
    out = {"usage_consistent": usage is not None}
    if expected["shape"] == "vector":
        return {**out, "dimensions": len(data["data"][0]["embedding"]),
                "norm": hypot(*data["data"][0]["embedding"])}
    result = completion_from_wire(data)
    choice = result.choices[0]
    out.update(finish_reason=choice.finish_reason, has_content=bool(choice.message.content),
               provider_refusal=bool(choice.message.refusal))
    frame = json.loads(probe["body"]["messages"][1]["content"])
    if expected["shape"] == "standalone":
        out["expected_shape_and_content"] = (choice.finish_reason == "stop" and not choice.message.refusal
                                              and choice.message.content == expected["answer"])
    elif expected["shape"] == "entity":
        entity = entity_result(result, frame)
        out.update(entity_state=entity["state"], expected_shape_and_content=(
            entity["state"] == "resolved" and entity["antecedent"]["quote"] == expected["antecedent"]
            and entity["reference"]["quote"] == expected["reference"]
        ))
    else:
        item, = frame["evidence"]
        passage = Evidence.from_row("C1", {**SCOPE, **item, "doc_id": "capability-flag",
                                           "chunk_id": "capability-shape"}, SCOPE)
        answer = validate_completion(result, {"C1": passage})
        out.update(validated_state=answer.state, abstention_reason=answer.abstention_reason,
                   expected_shape_and_content=answer.state == expected["state"] and (
                       (bool(answer.citations) and len(answer.claims) == 1
                        and answer.claims[0].text == item["text"]) if answer.state == "answer" else (
                           not answer.citations and answer.abstention_reason == "model_abstention")
                   ))
    return out


def check_meter(probe, data, allowance, signed_bound):
    usage = data.get("usage") or {}
    input_seen = usage.get("prompt_tokens", 0)
    output_seen = usage.get("completion_tokens", 0)
    reasoning = max(0, usage.get("completion_tokens_details", {}).get("reasoning_tokens", 0))
    reported = max(usage.get("total_tokens", 0), input_seen + max(output_seen, reasoning))
    over = max(0, reported - (probe["inputs"] + probe["outputs"]))
    if input_seen > probe["inputs"] or max(output_seen, reasoning) > probe["outputs"] or over:
        allowance["tokens"] -= over
        raise RunStopped("usage_exceeded_reservation")
    if signed_bound and signed_bound["source"] != "unverified_research":
        expected_input, expected_output = signed_bound["input_bound"], signed_bound["all_output_bound"]
        if input_seen > expected_input or max(output_seen, reasoning) > expected_output or reported > expected_input + expected_output:
            raise RunStopped("meter_evidence_contradicted")


def quota_headers(response, provider, row):
    if provider not in {"freellm", "groq"}:
        return {}
    prefixes = ("remaining",) if provider == "freellm" else ("remaining", "limit", "reset")
    observed = {}
    for prefix in prefixes:
        for unit in ("requests", "tokens"):
            name = f"x-ratelimit-{prefix}-{unit}"
            values = response.headers.get_list(name)
            if len(values) != 1:
                continue
            value = values[0]
            label = ("daily_" if provider == "freellm" or unit == "requests" else "minute_") + unit + "_" + prefix
            if prefix != "reset" and re.fullmatch(r"[0-9]{1,12}", value):
                observed[label] = int(value)
            if prefix == "reset" and 1 <= len(value) <= 32 and re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?(?:ms|s|m|h|d))+", value):
                observed[label] = value
    row["upstream_quota_headers"] = observed
    return observed


def apply_quota(provider, observed, row, allowance, profile):
    if provider == "freellm":
        if len(observed) != 2:
            raise RunStopped("shared_ip_headers_unverified")
        discovery = row.get("quota_discovery") is True
        for key, cap in (("requests", 1), ("tokens", profile.get("second_probe_reserve", 0))):
            allowance[key] = min(cap if discovery else allowance[key], observed[f"daily_{key}_remaining"])
    if provider == "groq":
        if len(observed) != 6 or any(not 0 <= observed[f"{key}_remaining"] <= observed[f"{key}_limit"]
                                    or not observed[f"{key}_limit"] for key in ("daily_requests", "minute_tokens")):
            raise RunStopped("groq_quota_headers_unverified")
        allowance["requests"] = min(allowance["requests"], observed["daily_requests_remaining"])
        profile["tpm"] = min(profile["tpm"], observed["minute_tokens_limit"])
        profile["observed_tpm_remaining"] = observed["minute_tokens_remaining"]


async def dispatch(client, probe, row, deadline, clock, authorization, limits, allowance, profile, signed_bound):
    request = canonical(probe["body"])
    headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
    if authorization:
        headers["Authorization"] = authorization
    require(row["request_sha256"] == digest(request) and clock.now + limits["max_attempt_seconds"] * 1000 <= deadline,
            "Sealed payload or dispatch deadline changed")
    client.cookies.clear()
    async with asyncio.timeout(limits["max_attempt_seconds"]):
        async with client.stream("POST", probe["endpoint"], headers=headers, content=request) as response:
            row["http_status"] = response.status_code
            row["headers_utc"] = datetime.now(timezone.utc).isoformat()
            provider = probe["provider"]
            observed = quota_headers(response, provider, row)
            if response.status_code == 429:
                row["retry_after_seconds"] = retry_after(response.headers.get("retry-after"))
                raise RunStopped("rate_limited")
            if response.status_code != 200:
                raise RunStopped("http_failure")
            require(response.headers.get("content-encoding", "identity").lower() == "identity",
                    "Encoded response refused")
            raw = bytearray()
            async for block in response.aiter_bytes():
                require(len(raw) + len(block) <= limits["max_response_bytes"], "Preflight response too large")
                raw.extend(block)
            row["response_sha256"] = digest(raw)
            data, usage = response_data(raw, probe["role"], probe["body"]["model"])
            row["usage"] = usage
            row["reported_usage_fields"] = data["usage"]
            row["provider_model"] = data["model"]
            row["assessment"] = assess(probe, data, usage)
            check_meter(probe, data, allowance, signed_bound)
            if usage is None:
                raise RunStopped("usage_missing_or_inconsistent")
            if (provider == "groq" and signed_bound and signed_bound["source"] == "unverified_research"
                    and usage["reasoning_tokens"] is None):
                raise RunStopped("groq_reasoning_usage_unobserved")
            apply_quota(provider, observed, row, allowance, profile)
            return data


async def execute(client, journal, plan, probes, profiles, clock, auth, meter_bounds=None):
    limits = plan["limits"]
    deadline = min(limits["global_deadline_seconds"] * 1000, *(p["valid_until_ms"] for p in profiles.values()))
    ledger = journal.state["attempts"]
    for probe in probes:
        provider = probe["provider"]
        reserved = probe["inputs"] + probe["outputs"]
        allowance = journal.state["remaining"][provider]
        profile = profiles[provider]
        row = {"probe": probe["id"], "provider": provider, "role": probe["role"], "outcome": "in_flight",
               "endpoint": probe["endpoint"], "method": "POST",
               "request_sha256": digest(canonical(probe["body"])), "reserved_tokens": reserved,
               "input_reserve": probe["inputs"], "output_reserve": probe["outputs"], "usage": None}
        if provider == "freellm" and profile.get("balance_source") == "approved_first_sealed_probe":
            row["quota_discovery"] = probe["id"] == "freellm-grounded"

        def stop(reason):
            row["outcome"] = reason
            journal.state["blocked_probe"] = probe["id"]
            journal.stop(reason)
            return journal.state

        try:
            pre = limits["preflight"]
            require(row["request_sha256"] == plan["probe_body_sha256"][probe["id"]], "Sealed request changed")
            if (len(ledger) >= pre["attempts"] or sum(a["reserved_tokens"] for a in ledger) + reserved > pre["reserved_tokens"]
                    or sum(a["provider"] == provider for a in ledger) >= pre["requests_by_provider"][provider]):
                return stop("phase_cap")
            if allowance["requests"] < 1 or allowance["tokens"] < reserved:
                return stop("no_verified_allowance")
            if provider == "groq" and profile.get("observed_tpm_remaining", reserved) < reserved:
                return stop("groq_observed_minute_headroom")
            start = max(clock.now, ledger[-1]["start_ms"] + limits["start_gap_seconds"] * 1000) if ledger else clock.now
            start = eligible_start(ledger, provider, profile, start, probe)
            if start + limits["max_attempt_seconds"] * 1000 > deadline:
                return stop("deadline_or_expiry")
            await clock.wait(max(0, start - clock.now))
            if clock.now + limits["max_attempt_seconds"] * 1000 > deadline:
                return stop("deadline_or_expiry")
            row["start_ms"] = clock.now
            row["start_utc"] = datetime.now(timezone.utc).isoformat()
            ledger.append(row)
            allowance["requests"] -= 1
            allowance["tokens"] -= reserved
            journal.save()
            signed_bound = meter_bounds[probe["id"]] if meter_bounds is not None else None
            data = await dispatch(client, probe, row, deadline, clock, auth[provider], limits, allowance, profile, signed_bound)
            journal.retain(row, f"{len(ledger):02d}.response.json", data)
            row["outcome"] = "received"
            journal.save()
        except asyncio.CancelledError:
            row["outcome"] = "uncertain_cancellation"
            journal.stop("uncertain_cancellation")
            raise
        except RunStopped as exc:
            return stop(str(exc))
        except (httpx.HTTPError, TimeoutError) as exc:
            return stop(transport_error(exc))
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError, OSError):
            return stop("request_response_or_journal_failure")
    journal.state["status"] = "completed"
    journal.save()
    return journal.state


def mock_response(probe, remaining):
    provider, name = probe["provider"], probe["id"]
    body = {"model": probe["body"]["model"]}
    headers = {}
    if provider == "jina":
        body.update(data=[{"index": 0, "embedding": [0.6, 0.8] + [0.0] * 766}], usage={"total_tokens": 11})
    else:
        content = None
        finish = "stop"
        if name == "groq-medium64":
            finish = "length"  # Deliberately synthetic truncation.
        elif name == "groq-low256-entity":
            content = '{"state":"resolved","reference":"it","antecedent":{"turn":"U1","quote":"paper iris catch"}}'
        elif provider == "groq":
            content = probe["expected"]["answer"]
        elif name == "freellm-grounded":
            content = '{"state":"answer","claims":[{"text":"The test reed flag is teal.","evidence":["C1"]}]}'
        else:
            content = '{"state":"abstain"}'
        output = 64 if finish == "length" else 45
        body.update(choices=[{"finish_reason": finish, "message": {"role": "assistant", "refusal": None, "content": content}}],
                    usage={"prompt_tokens": 130, "completion_tokens": output, "total_tokens": 130 + output})
        if provider == "groq":
            body["usage"]["completion_tokens_details"] = {"reasoning_tokens": 64 if finish == "length" else 12}
            headers = {"x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "990",
                       "x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "4800",
                       "x-ratelimit-reset-requests": "2m59.56s", "x-ratelimit-reset-tokens": "7.66s"}
        if provider == "freellm":
            headers = {"x-ratelimit-remaining-" + key: str(value) for key, value in remaining.items()}
    return httpx.Response(200, content=canonical(body), headers=headers)


def client_for(transport, limits):
    return httpx.AsyncClient(transport=transport, verify=True, trust_env=False, follow_redirects=False,
                             timeout=httpx.Timeout(limits["read_seconds"], connect=limits["connect_seconds"],
                                                   write=limits["connect_seconds"], pool=limits["connect_seconds"]))


async def run_mock(directory, plan, probes, ceilings, *, respond=mock_response, clock=None):
    profiles = mock_profiles(plan, ceilings)
    with start_journal(directory, plan, profiles, mode="mock-only") as journal:
        def handle(request):
            attempt = journal.state["attempts"][-1]
            probe = probes[len(journal.state["attempts"]) - 1]
            require(request.method == "POST" and str(request.url) == probe["endpoint"]
                    and request.content == canonical(probe["body"]), "Mock request failed exact-boundary inspection")
            return respond(probe, journal.state["remaining"][attempt["provider"]])
        async with client_for(httpx.MockTransport(handle), plan["limits"]) as client:
            return await execute(client, journal, plan, probes, profiles, clock or MockClock(),
                                 {"jina": None, "groq": None, "freellm": "Bearer free"})


def read_approval(directory, plan, probes, ceilings, approval_path, signature_path, owner_key_path):
    require(hash_value(plan.get("owner_execution", {}).get("owner_ed25519_public_sha256")),
            "Live owner trust anchor is unset")
    now = datetime.now(timezone.utc)
    approval = read_json(approval_path)
    require(signature_path.stat().st_size == 64 and owner_key_path.stat().st_size == 32,
            "Ed25519 signature or owner key size invalid")
    profiles = verify_approval(plan, probes, ceilings, approval, signature_path.read_bytes(), owner_key_path.read_bytes(),
                               directory, now=now)
    return approval, profiles


async def run_live(directory, plan, probes, ceilings, approval_path, signature_path, owner_key_path):
    clock = LiveClock()
    approval, profiles = read_approval(directory, plan, probes, ceilings, approval_path, signature_path, owner_key_path)
    # The one pinned destination is consumed once. All checks precede network creation.
    with start_journal(directory, plan, profiles, mode="approved-live-preflight",
                       approval_hash=digest(canonical(approval)), meter_policy=approval["meter_policy"]) as journal:
        auth = credential_headers()
        transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0)
        async with client_for(transport, plan["limits"]) as client:
            return await execute(client, journal, plan, probes, profiles, clock, auth, approval["meter_bounds"])


def receipt(state):
    rows = state["attempts"]
    usage = [row["usage"] for row in rows if row.get("usage") is not None]
    low = [row["probe"] for row in rows if row["probe"] in {"groq-low64", "groq-low128"}
           and row.get("assessment", {}).get("expected_shape_and_content") and row["outcome"] == "received"]
    return {"schema": "cyphr-model-dev-v3-owner-execution-receipt", "journal": state,
            "journal_state_sha256": digest(canonical(state)),
            "attempt_count": len(rows), "retained_reservations": sum(row["reserved_tokens"] for row in rows),
            "reported_usage_count": len(usage), "reported_total_tokens": sum(row["total_tokens"] for row in usage),
            "groq_plain_cap_for_independent_review": low[0] if low and state["status"] == "completed" else None,
            "configuration_adopted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("mock", "check-approval", "live-preflight", "review", "seal-interrupted", "receipt"))
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--owner-key", type=Path)
    parser.add_argument("--reviewed-v3", action="store_true", help="Verify an original V3 journal")
    args = parser.parse_args()
    require(not args.reviewed_v3 or args.mode in {"review", "receipt"}, "Original V3 journals are review-only")
    plan, probes, ceilings = load_preflight(reviewed_v3=args.reviewed_v3)
    if args.mode == "mock":
        result = asyncio.run(run_mock(args.journal, plan, probes, ceilings))
    elif args.mode in {"check-approval", "live-preflight"}:
        require(all((args.approval, args.signature, args.owner_key)), "Owner approval files required")
        inputs = (args.journal, plan, probes, ceilings, args.approval, args.signature, args.owner_key)
        if args.mode == "check-approval":
            require(not args.journal.exists(), "One-time journal already exists")
            approval, _ = read_approval(*inputs)
            print(json.dumps({"status": "signature_and_schema_verified", "approval_sha256": digest(canonical(approval))}))
            return
        result = asyncio.run(run_live(*inputs))
    else:
        result = inspect_journal(args.journal, plan, seal=args.mode == "seal-interrupted")
    if args.mode == "receipt":
        print(json.dumps(receipt(result), indent=2))
        return
    total = sum(row["reserved_tokens"] for row in result["attempts"])
    print(json.dumps({"mode": result["mode"], "attempts": len(result["attempts"]), "reserved_tokens": total,
                      "status": result["status"], "stop_reason": result["stop_reason"]}))
    raise SystemExit(int(result["status"] != "completed"))


if __name__ == "__main__":
    main()

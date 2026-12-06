"""Mock-only tests for the sealed capability probes and live approval boundary."""

import asyncio
import json
import socket
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.evals import m08r2a_preflight as precap
from tests.evals.scoring import canonical, digest


def test_eight_exact_probe_bodies_no_sockets_and_separate_budgets(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected socket or credential access")
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket.socket, "sendto", forbidden)
    monkeypatch.setattr(precap, "credential_headers", forbidden)
    plan, probes, ceilings = precap.load_preflight()
    path = tmp_path / "run"
    result = asyncio.run(precap.run_mock(path, plan, probes, ceilings))
    assert result["status"] == "completed"
    assert precap.inspect_journal(path, plan) == result
    rows = result["attempts"]
    assert [row["request_sha256"] for row in rows] == [digest(canonical(probe["body"])) for probe in probes]
    assert Counter(row["provider"] for row in rows) == {"jina": 2, "groq": 4, "freellm": 2}
    assert sum(row["reserved_tokens"] for row in rows) == 25856
    assert plan["limits"]["cumulative"] == {"attempts": 230, "reserved_tokens": 800336}
    assert all(right["start_ms"] - left["start_ms"] >= 3000 for left, right in zip(rows, rows[1:]))
    assert rows[5]["start_ms"] - rows[2]["start_ms"] >= 60000
    assert rows[2]["upstream_quota_headers"]["minute_tokens_remaining"] == 4800
    assert rows[2]["assessment"]["finish_reason"] == "length"
    assert not rows[2]["assessment"]["has_content"]
    assert rows[2]["usage"]["reasoning_tokens"] == rows[2]["usage"]["output_tokens"] == 64
    assert rows[3]["assessment"]["expected_shape_and_content"]
    assert rows[5]["assessment"]["entity_state"] == "resolved"
    assert [row["assessment"]["validated_state"] for row in rows[-2:]] == ["answer", "abstain"]
    assert all(decode["body"]["messages"] == probes[2]["body"]["messages"] for decode in probes[2:5])


@pytest.mark.parametrize(("event", "reason", "count"), [
    ("timeout", "read_timeout", 1),
    ("429", "rate_limited", 1),
    ("redirect", "http_failure", 1),
    ("malformed", "request_response_or_journal_failure", 1),
    ("wrong-model", "request_response_or_journal_failure", 1),
    ("freellm-no-headers", "shared_ip_headers_unverified", 7),
    ("freellm-dropped-headroom", "no_verified_allowance", 7),
    ("reported-overage", "usage_exceeded_reservation", 1),
])
def test_failed_dispatch_persists_debit_and_never_retries(tmp_path, event, reason, count):
    plan, probes, ceilings = precap.load_preflight()
    attempts = []
    def respond(probe, remaining):
        attempts.append(probe["id"])
        if event == "timeout":
            raise httpx.ReadTimeout("request detail must stay private")
        if event == "429":
            return httpx.Response(429, headers={"retry-after": "42"})
        if event == "redirect":
            return httpx.Response(302, headers={"location": "https://invalid.example/redirect"})
        if event == "malformed":
            return httpx.Response(200, content=b'{"x":1,"x":2}')
        response = precap.mock_response(probe, remaining)
        if event == "wrong-model":
            return httpx.Response(200, content=response.content.replace(b"jina-embeddings-v3", b"other"))
        if event == "reported-overage":
            return httpx.Response(200, content=response.content.replace(b'"total_tokens":11', b'"total_tokens":257'))
        if probe["provider"] == "freellm":
            headers = {} if event == "freellm-no-headers" else {
                "x-ratelimit-remaining-requests": "0", "x-ratelimit-remaining-tokens": "3"}
            return httpx.Response(200, content=response.content, headers=headers)
        return response
    path = tmp_path / "run"
    got = asyncio.run(precap.run_mock(path, plan, probes, ceilings, respond=respond))
    assert got["status"] == "stopped" and got["stop_reason"] == reason
    assert len(attempts) == len(got["attempts"]) == count
    assert precap.inspect_journal(path, plan) == got
    assert b"request detail" not in (path / "journal.json").read_bytes()
    if event == "429":
        assert got["attempts"][0]["retry_after_seconds"] == 42
    with pytest.raises(FileExistsError):
        asyncio.run(precap.run_mock(path, plan, probes, ceilings, respond=respond))


def test_unknown_usage_keeps_full_reserve_and_stops(tmp_path):
    plan, probes, ceilings = precap.load_preflight()
    def respond(probe, remaining):
        response = precap.mock_response(probe, remaining)
        data = response.json()
        data.pop("usage")
        return httpx.Response(200, content=canonical(data), headers=response.headers)
    got = asyncio.run(precap.run_mock(tmp_path / "run", plan, probes, ceilings, respond=respond))
    assert got["stop_reason"] == "usage_missing_or_inconsistent"
    assert len(got["attempts"]) == 1 and got["attempts"][0]["usage"] is None
    assert got["remaining"]["jina"]["tokens"] == ceilings["jina"]["balance_tokens"] - 256


def test_expiry_rechecked_after_wait_and_before_debit(tmp_path):
    plan, probes, ceilings = precap.load_preflight()
    class LateClock(precap.MockClock):
        async def wait(self, millis):
            self.now = 719000
    def forbidden(*args):
        pytest.fail("Dispatch after deadline")
    got = asyncio.run(precap.run_mock(tmp_path / "run", plan, probes, ceilings,
                                      respond=forbidden, clock=LateClock()))
    assert got["stop_reason"] == "deadline_or_expiry" and not got["attempts"]


def test_total_transport_deadline_keeps_uncertain_debit(tmp_path):
    plan, probes, ceilings = precap.load_preflight()
    plan["limits"]["max_attempt_seconds"] = 0.01
    async def block(*args):
        await asyncio.Event().wait()
    got = asyncio.run(precap.run_mock(tmp_path / "run", plan, probes, ceilings, respond=block))
    assert got["stop_reason"] == "attempt_timeout"
    assert len(got["attempts"]) == 1 and got["remaining"]["jina"]["tokens"] == ceilings["jina"]["balance_tokens"] - 256


def test_failed_reservation_write_prevents_dispatch(tmp_path, monkeypatch):
    plan, probes, ceilings = precap.load_preflight()
    original = precap.Journal.save
    count = 0
    def save(self):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("simulated write failure")
        return original(self)
    def forbidden(*args):
        pytest.fail("Dispatch without durable reservation")
    monkeypatch.setattr(precap.Journal, "save", save)
    got = asyncio.run(precap.run_mock(tmp_path / "run", plan, probes, ceilings, respond=forbidden))
    assert got["stop_reason"] == "request_response_or_journal_failure"
    assert got["attempts"][0]["reserved_tokens"] == 256


def test_interrupted_journal_retains_reservations(tmp_path):
    plan, probes, ceilings = precap.load_preflight()
    directory = tmp_path / "run"
    with precap.start_journal(directory, plan, precap.mock_profiles(plan, ceilings), mode="mock-only") as journal:
        journal.state["attempts"].append({"probe": probes[0]["id"], "outcome": "in_flight", "reserved_tokens": 256})
        journal.state["remaining"]["jina"]["tokens"] -= 256
        journal.save()
        saved = (directory / "journal.json").read_bytes()
    (directory / "journal.json").write_bytes(saved)
    state = precap.inspect_journal(directory, plan, seal=True)
    assert state["stop_reason"] == "interrupted" and state["attempts"][0]["outcome"] == "interrupted_in_flight"
    assert state["remaining"]["jina"]["tokens"] == ceilings["jina"]["balance_tokens"] - 256


def approval_material(tmp_path):
    plan, probes, ceilings = precap.load_preflight()
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    now = datetime.now(timezone.utc)
    directory = tmp_path / "approved"
    plan["owner_execution"].update(owner_ed25519_public_sha256=digest(public), one_time_journal_directory=str(directory))
    tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    document = {"schema": "cyphr-model-dev-v3-owner-execution", "scope": "preflight-only", "max_spend": 0,
                "meter_policy": "documented_bounds",
                "plan_sha256": digest(canonical(plan)), "journal_directory": str(directory),
                "owner": "Synthetic unit test signer", "approved_utc": (now - timedelta(seconds=10)).isoformat(),
                "expires_utc": (now + timedelta(minutes=14)).isoformat(),
                "risk_disposition": {key: "Synthetic test acknowledgement" for key in precap.RISK_FIELDS},
                "meter_bounds": {probe["id"]: {
                    "body_sha256": plan["probe_body_sha256"][probe["id"]], "input_bound": probe["inputs"],
                    "all_output_bound": probe["outputs"], "source": "provider_confirmed_upper_bound",
                    "evidence_sha256": "0" * 64,
                } for probe in probes}, "allowances": {}}
    for provider, scope in {"jina": "evaluation-key", "groq": "free-organization", "freellm": "same-public-ip"}.items():
        cap = ceilings[provider]
        document["allowances"][provider] = {
            "scope": scope, "requests": cap["balance_requests"], "tokens": cap["balance_tokens"],
            "balance_source": "provider_account_evidence",
            "rpm": cap["rpm"], "tpm": cap["tpm"], "as_of_utc": (now - timedelta(seconds=5)).isoformat(),
            "reset_or_expiry_utc": (tomorrow if provider == "freellm" else now + timedelta(minutes=15)).isoformat(),
            "free_only": True, "no_topup_or_overage": True, "shared_consumers_accounted_for": True,
            "separate_token_limits_confirmed": True, "evidence_sha256": "1" * 64,
        }
    return plan, probes, ceilings, key, public, now, directory, document


@pytest.mark.parametrize("change", ["scope", "body", "meter", "allowance", "rolling-cap", "billing", "signature",
                                    "expiry", "path"])
def test_signed_approval_rejects_invalid_scope_or_evidence(tmp_path, change):
    plan, probes, ceilings, key, public, now, directory, document = approval_material(tmp_path)
    if change == "scope":
        document["scope"] = "full-study"
    if change == "body":
        document["meter_bounds"][probes[0]["id"]]["body_sha256"] = "f" * 64
    if change == "meter":
        document["meter_bounds"][probes[0]["id"]]["input_bound"] = 257
    if change == "allowance":
        document["allowances"]["groq"]["tokens"] = 1
    if change == "rolling-cap":
        document["allowances"]["groq"]["tpm"] = 2303
    if change == "billing":
        document["allowances"]["jina"]["no_topup_or_overage"] = False
    if change == "expiry":
        document["expires_utc"] = now.isoformat()
    if change == "path":
        directory = tmp_path / "other"
    signature = key.sign(canonical(document))
    with pytest.raises(ValueError):
        precap.verify_approval(plan, probes, ceilings, document, bytes(64) if change == "signature" else signature,
                               public, directory, now=now)


def test_shipped_lock_blocks_transport_and_credentials(tmp_path, monkeypatch):
    plan, probes, ceilings = precap.load_preflight()
    def forbidden(*args, **kwargs):
        pytest.fail("Live transport or credentials reached without owner approval")
    monkeypatch.setattr(precap, "credential_headers", forbidden)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", forbidden)
    path = tmp_path / "absent"
    with pytest.raises(ValueError, match="trust anchor is unset"):
        asyncio.run(precap.run_live(path, plan, probes, ceilings, path, path, path))
    assert not path.exists()


def allow_discovery(plan, document):
    document["freellm_first_probe_discovery"] = plan["probe_body_sha256"]["freellm-grounded"]
    document["allowances"]["freellm"].update(balance_source="approved_first_sealed_probe", requests=None, tokens=None)


@pytest.mark.parametrize("bad", ["unsigned-discovery", "invented-balance", "wrong-probe", "unknown-meter", "fake-bound"])
def test_discovery_and_research_modes_require_specific_signed_evidence(tmp_path, bad):
    plan, probes, ceilings, key, public, now, directory, document = approval_material(tmp_path)
    allow_discovery(plan, document)
    if bad == "unsigned-discovery":
        document.pop("freellm_first_probe_discovery")
    if bad == "invented-balance":
        document["allowances"]["freellm"]["tokens"] = 10000000
    if bad == "wrong-probe":
        document["freellm_first_probe_discovery"] = plan["probe_body_sha256"]["freellm-insufficient"]
    if bad in {"unknown-meter", "fake-bound"}:
        document["meter_bounds"]["groq-medium64"].update(source="unverified_research", input_bound=None,
                                                        all_output_bound=None, evidence_sha256=None)
        if bad == "fake-bound":
            document["meter_policy"] = "reported_usage_research"
            document["meter_bounds"]["groq-medium64"]["all_output_bound"] = 64
    with pytest.raises(ValueError):
        precap.verify_approval(plan, probes, ceilings, document, key.sign(canonical(document)), public, directory, now=now)


@pytest.mark.parametrize(("event", "stop", "count"), [
    ("success", None, 8),
    ("research-success", None, 8),
    ("counter-contradiction", "meter_evidence_contradicted", 1),
    ("discovery-success", None, 8),
    ("discovery-low", "no_verified_allowance", 7),
    ("discovery-429", "rate_limited", 7),
    ("discovery-missing", "shared_ip_headers_unverified", 7),
    ("groq-minute", "groq_observed_minute_headroom", 3),
    ("groq-daily", "no_verified_allowance", 3),
    ("groq-malformed", "groq_quota_headers_unverified", 3),
    ("research-hidden", "groq_reasoning_usage_unobserved", 3),
])
def test_signed_live_branch_with_only_substituted_transport(tmp_path, monkeypatch, event, stop, count):
    plan, probes, ceilings, key, public, _, directory, document = approval_material(tmp_path)
    # Make the clock well clear of the signed UTC reset for each unit test.
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    document["approved_utc"] = now.isoformat()
    document["expires_utc"] = (now + timedelta(minutes=14)).isoformat()
    if event == "counter-contradiction":
        document["meter_bounds"]["jina-passage"]["input_bound"] = 10
    if event.startswith("discovery"):
        allow_discovery(plan, document)
    if event.startswith("research"):
        document["meter_policy"] = "reported_usage_research"
        for row in document["meter_bounds"].values():
            row.update(source="unverified_research", input_bound=None, all_output_bound=None, evidence_sha256=None)
    for row in document["allowances"].values():
        row["as_of_utc"] = now.isoformat()
        row["reset_or_expiry_utc"] = (now + timedelta(hours=12)).isoformat()
    class Date:
        @staticmethod
        def now(_tz):
            return now
    monkeypatch.setattr(precap, "datetime", Date)
    paths = [tmp_path / name for name in ("owner.json", "owner.sig", "owner.pub")]
    for path, value in zip(paths, (canonical(document), key.sign(canonical(document)), public), strict=True):
        path.write_bytes(value)
    monkeypatch.setattr(precap, "LiveClock", precap.MockClock)
    monkeypatch.setenv("JINA_EVAL_API_KEY", "synthetic-jina")
    monkeypatch.setenv("GROQ_EVAL_API_KEY", "synthetic-groq")
    outbound = []
    def handle(request):
        expected = probes[len(outbound)]
        assert request.method == "POST" and str(request.url) == expected["endpoint"]
        assert request.content == canonical(expected["body"])
        assert "cookie" not in request.headers
        assert request.headers["authorization"] == {
            "jina": "Bearer synthetic-jina", "groq": "Bearer synthetic-groq", "freellm": "Bearer free",
        }[expected["provider"]]
        outbound.append(expected["id"])
        response = precap.mock_response(expected, {"requests": 90, "tokens": 30000})
        if expected["id"] == "freellm-grounded":
            if event == "discovery-low":
                response.headers["x-ratelimit-remaining-tokens"] = "8191"
            if event == "discovery-missing":
                del response.headers["x-ratelimit-remaining-tokens"]
            if event == "discovery-429":
                return httpx.Response(429, headers={"retry-after": "2", "x-ratelimit-remaining-requests": "0"})
        if expected["id"] == "groq-medium64":
            if event == "groq-minute":
                response.headers["x-ratelimit-remaining-tokens"] = "2111"
                response.headers["x-ratelimit-reset-tokens"] = "0s"
            if event == "groq-daily":
                response.headers["x-ratelimit-remaining-requests"] = "0"
            if event == "groq-malformed":
                response.headers["x-ratelimit-remaining-tokens"] = "8001"
            if event == "research-hidden":
                payload = response.json()
                del payload["usage"]["completion_tokens_details"]
                return httpx.Response(200, content=canonical(payload), headers=response.headers)
        response.headers["set-cookie"] = "transient=synthetic; Path=/; Secure"
        return response
    def transport(**kwargs):
        assert kwargs == {"verify": True, "trust_env": False, "retries": 0}
        return httpx.MockTransport(handle)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    approval, _ = precap.read_approval(directory, plan, probes, ceilings, *paths)
    assert approval == document and not directory.exists() and not outbound
    got = asyncio.run(precap.run_live(directory, plan, probes, ceilings, *paths))
    assert got["stop_reason"] == stop
    with pytest.raises(FileExistsError):
        asyncio.run(precap.run_live(directory, plan, probes, ceilings, *paths))
    assert len(outbound) == count and "synthetic-groq" not in json.dumps(got)
    receipt = precap.receipt(precap.inspect_journal(directory, plan))
    assert receipt["attempt_count"] == count
    if event.startswith("discovery"):
        assert got["balance_sources"]["freellm"] == "approved_first_sealed_probe"
        assert got["attempts"][6]["quota_discovery"] is True
        assert got["remaining"]["freellm"]["tokens"] == (8191 if event == "discovery-low" else 0)
    if event == "discovery-429":
        assert got["attempts"][6]["upstream_quota_headers"] == {"daily_requests_remaining": 0}
    if event == "research-success":
        assert receipt["groq_plain_cap_for_independent_review"] == "groq-low64"

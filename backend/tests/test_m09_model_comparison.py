"""Offline reservation, protocol and custody checks for the five-model study."""

import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tests.evals import m09_model_comparison as study
from tests.evals.scoring import canonical, digest


@pytest.fixture(scope="module")
def inputs():
    return asyncio.run(study.prepare())


def test_prompt_identity_and_quotas(inputs):
    plan, cases = inputs
    assert len(cases) == 30
    assert sum(row["corpus_state"] == "answer" for row in plan["actual_retrieval"].values()) == 22
    for wave in range(1, 4):
        scoped = study.wave_plan(plan, wave)
        schedule = scoped["schedule"]
        assert len(schedule) == 100
        assert scoped["required_balances"]["groq"]["total"] <= 200_000
        for position in range(5):
            assert Counter(row["arm"] for row in schedule[position::5]) == dict.fromkeys(study.MODELS, 4)
        for start in range(0, len(schedule), 5):
            comparable = schedule[start:start + 5]
            assert len({row["messages_sha256"] for row in comparable}) == 1
            assert {row["arm"] for row in comparable} == study.MODELS.keys()
    for key in study.ORACLES:
        assert set(cases[key, "oracle"].label["required"]) == {
            item.citation.chunk_id for item in cases[key, "oracle"].evidence.values()
        }
    assert cases["drawer-paraphrase", "actual"].label["state"] == "abstain"
    assert cases["drawer-paraphrase", "oracle"].label["state"] == "answer"
    assert len(plan["protected_sha256"]) == 26


def allowances(scoped, now):
    return {
        provider: {"scope": scope, "free_only": True, "no_paid_overage": True, "shared_usage_accounted_for": True,
                   "model_and_shared_limits_checked": True, "rpm": 30, "tpm": 8000,
                   "input_tpm": 8000, "output_tpm": None,
                   "valid_from_utc": now.isoformat(), "valid_until_utc": (now + timedelta(hours=2)).isoformat(),
                   "requests_remaining": rows["requests"], "total_tokens_remaining": rows["total"]}
        for provider, rows in scoped["required_balances"].items()
        for scope in [study.EXPECTED_SCOPES[provider]]
    }


def test_admission_rejects_deficits_and_no_authority(tmp_path, inputs):
    plan, cases = inputs
    scoped = study.wave_plan(plan, 1)
    now = datetime.now(timezone.utc)
    claims = allowances(scoped, now)
    claims["groq"]["total_tokens_remaining"] -= 1
    with pytest.raises(ValueError, match="daily allowances"):
        study.quota_profiles(scoped, claims, now)
    claims["groq"]["total_tokens_remaining"] += 1
    claims["gemini"]["input_tpm"] = 1
    with pytest.raises(ValueError, match="Single request"):
        study.quota_profiles(scoped, claims, now)
    with pytest.raises(ValueError, match="Explicit live authority"):
        asyncio.run(study.execute(tmp_path / "wave-1", scoped, cases, {}, wave=1, auth={},
                                  manifest_sha256=digest(canonical(plan))))


def test_protocol_failure_quota_stop_and_blinded_export(tmp_path, inputs):
    plan, cases = inputs
    scoped = study.wave_plan(plan, 1)
    now = datetime.now(timezone.utc)
    profiles = study.quota_profiles(scoped, allowances(scoped, now), now)
    tmp_path.chmod(0o700)
    calls = Counter()
    raw_rejection = b'{"error":{"message":"account restriction"}}'

    def respond(request):
        model = json.loads(request.content)["model"]
        calls[model] += 1
        if model == "gemini-3.8-flash":
            return httpx.Response(400, content=raw_rejection)
        if model == "free-ai" and calls[model] == 2:
            return httpx.Response(429, content=raw_rejection)
        headers = {"x-ratelimit-remaining-requests": "1000", "x-ratelimit-limit-requests": "1000",
                   "x-ratelimit-remaining-tokens": "8000", "x-ratelimit-limit-tokens": "8000",
                   "x-ratelimit-reset-requests": "1h", "x-ratelimit-reset-tokens": "10s"}
        if model == "free-ai":
            headers["x-ratelimit-remaining-tokens"] = "1000000"
        choice = {"finish_reason": "stop", "message": {"role": "assistant", "content": '{"state":"abstain"}'}}
        if model == "gemini-3.5-flash-lite" and calls[model] == 1:
            choice = {"finish_reason": "content_filter"}
        if model == "openai/gpt-oss-20b" and calls[model] == 1:
            choice["message"]["content"] = "Unstructured answer"
        data = {"model": model, "usage": {"prompt_tokens": 500, "completion_tokens": 50, "total_tokens": 550},
                "choices": [choice]}
        return httpx.Response(200, json=data, headers=headers)

    wave = tmp_path / "wave-1"
    state = asyncio.run(study.execute(wave, scoped, cases, profiles, wave=1,
                                      auth=dict.fromkeys(study.EXPECTED_SCOPES, "synthetic-local"),
                                      manifest_sha256=digest(canonical(plan)), transport=httpx.MockTransport(respond)))
    assert state["status"] == "partial"
    assert calls == {"gemini-3.8-flash": 1, "gemini-3.5-flash-lite": 20, "free-ai": 2,
                     "openai/gpt-oss-20b": 20, "openai/gpt-oss-120b": 20}
    for row in state["attempts"]:
        if row["http_status"] in {400, 429}:
            assert (wave / f'{row["attempt"]:03d}.raw-response.bin').read_bytes() == raw_rejection
    output = tmp_path / "review"
    receipt = study.export(tmp_path, output, plan, cases, mode="mock")
    assert receipt["mode"] == "mock"
    metrics = receipt["reported_metrics"]
    assert metrics["gemini-lite"]["validated"]["actual"]["provider_refusals"] == 1
    assert sum(row["protocol_rejections"] for row in metrics["oss-20b"]["validated"].values()) == 1
    rejected = [json.loads(line) for line in (output / "blinded-rejected-answers.jsonl").read_text().splitlines()]
    assert len(rejected) == 1 and rejected[0]["raw_answer"] == "Unstructured answer"
    assert all(field not in rejected[0] for field in ("arm", "context", "model", "repeat", "provider"))
    assert len(json.loads((output / "per-trial.private.json").read_text())) == 300
    assert len(json.loads((output / "paired-contexts.private.json").read_text())) == 60

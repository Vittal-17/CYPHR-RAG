"""One owner-authorized continuation of the stopped five-model wave one."""

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from tests.evals import m09_model_comparison as study
from tests.evals.hosted_generation import transport_error

MANIFEST = "ad9dda95cc578060ae255307127cc3e335ce27b4fb4513c03893dcd2cf7f0186"
ORIGINAL_JOURNAL = "b6f87dc5e9cce3e6af56eb779e71b06f8721c68cdd87fe299f5216a3d0dc4eeb"
ORIGINAL_ALLOWANCE = "f2c982c1fcdf8ac28b86049057627fc49e9ba04af8ee8c02a4ea398dcbdf4876"
MAX_ATTEMPTS = 98
MAX_RESERVE = 484_041
PARENT = study.PRIVATE / "wave-one-continuation"


class ContinuationWire(study.ComparisonWire):
    async def exchange(self, row, raw, payload, model, balance):
        try:
            return await super().exchange(row, raw, payload, model, balance)
        except (TimeoutError, httpx.TimeoutException) as exc:
            reason = transport_error(exc)
            row["transport_reason"] = reason
            self.disabled[row["arm"]] = reason
            self.reject(row, "transport_failure")
            return None

    async def send(self, trial, body):
        previous = len(self.ledger)
        await super().send(trial, body)
        if len(self.ledger) > previous and (status := self.ledger[-1].get("meter_status")):
            self.stop(status)


def continuation_inputs(plan, prior, allowance, now):
    scoped = study.wave_plan(plan, 1)
    attempts = prior["attempts"]
    used = sum(row["reserved_tokens"] for row in attempts)
    remaining = scoped["schedule"][len(attempts):]
    limits = scoped["limits"]
    fields = ("wave", "arm", "case", "context", "repeat", "request_sha256", "messages_sha256", "reserved_tokens")
    study.require(prior["status"] == "stopped" and prior["stop_reason"] == "attempt_timeout"
                  and [row["outcome"] for row in attempts] == ["completion_received", "transport_failure"]
                  and all(all(row[key] == trial[key] for key in fields)
                          for row, trial in zip(attempts, scoped["schedule"]))
                  and len(remaining) == MAX_ATTEMPTS
                  and sum(row["reserved_tokens"] for row in remaining) == MAX_RESERVE
                  and used + MAX_RESERVE == limits["reserved_tokens"]
                  and limits["authorized_spend"] == limits["retries"] == 0,
                  "Continuation does not match the approved wave-one remainder")
    issued, expiry = (study.timestamp(allowance[key]) for key in ("approval_utc", "approval_expiry_utc"))
    started = study.timestamp(prior["started_utc"])
    end = min(expiry, started + timedelta(seconds=limits["absolute_execution_seconds"]))
    study.require(allowance["wave"] == 1 and allowance["manifest_sha256"] == prior["manifest_sha256"]
                  and issued <= started <= study.timestamp(prior["finished_utc"]) <= now < end
                  and expiry <= issued + timedelta(hours=72)
                  and all(allowance[key] == prior["quota_windows"][key]
                          for key in ("approval_utc", "approval_expiry_utc")),
                  "Original wave-one allowance is outside its authorized interval")
    bounds = {provider: dict(row) for provider, row in allowance["providers"].items()}
    for provider, bound in bounds.items():
        study.require(all(bound[key] == prior["quota_windows"][provider][key]
                          for key in ("valid_from_utc", "valid_until_utc")), "Original quota window changed")
        bound["valid_until_utc"] = min(end, study.timestamp(bound["valid_until_utc"])).isoformat()
        if provider != "freellm":
            for key in ("requests", "tokens"):
                field = f"{key}_remaining" if key == "requests" else "total_tokens_remaining"
                bound[field] = min(bound[field], prior["remaining"][provider][key])
    balances = {provider: {**row, "tokens": row["total"]}
                for provider, row in study.reservations(remaining, "provider").items()}
    scoped["required_balances"] = balances
    profiles = study.quota_profiles({**scoped, "schedule": remaining}, bounds, now)
    return scoped, remaining, profiles, used


def initial_artifacts(original, prior):
    outputs = {}
    for index, row in enumerate(prior["attempts"], 1):
        study.require(row["attempt"] == index and set(row["exact"]) <= {"request", "raw-response"}
                      and row["exact"]["request"]["sha256"] == row["request_sha256"], "Invalid prior attempt")
        refs = {f"{index:03d}.{kind}.bin": ref for kind, ref in row["exact"].items()}
        if "saved_sha256" in row:
            refs[f"{index:03d}.response.json"] = {"sha256": row["saved_sha256"], "bytes": row["saved_bytes"]}
        for name, ref in refs.items():
            raw = study.private_read(original / name)
            study.require(ref == {"sha256": study.digest(raw), "bytes": len(raw)}, "Original artifact changed")
            outputs[name] = raw
    return outputs


async def execute(directory, prior, files, inputs, cases, clock, transport, auth, *, mode):
    scoped, remaining, profiles, used = inputs
    study.require((mode == "mock" and isinstance(transport, httpx.MockTransport)) or
                  (mode == "live" and directory == PARENT / "wave-1"
                   and isinstance(transport, httpx.AsyncHTTPTransport)), "Unexpected continuation transport")
    study.private_parent(directory)
    directory.mkdir(mode=0o700)
    with study.checkpoint_lock(directory):
        for name, raw in files.items():
            study.atomic_write(directory / name, raw)
        state = {**prior, "status": "running", "stop_reason": None,
                 "attempts": list(prior["attempts"]), "disabled": dict(prior["disabled"]),
                 "original_journal_sha256": study.digest(study.canonical(prior)),
                 "continuation_source_sha256": study.digest(Path(__file__).read_bytes()),
                 "continuation_started_utc": datetime.now(timezone.utc).isoformat(),
                 "remaining": {key: {"requests": row["balance_requests"], "tokens": row["balance_tokens"]}
                               for key, row in profiles.items()}}
        state.pop("finished_utc")
        journal = study.StudyJournal(directory, state, scoped["limits"]["max_run_artifact_bytes"])
        journal.save()
        try:
            elapsed = clock.now
            remaining_ms = min(row["valid_until_ms"] for row in profiles.values())
            for profile in profiles.values():
                profile["valid_until_ms"] += elapsed
            async with asyncio.timeout(remaining_ms / 1000), study.client_for(transport, scoped["limits"]) as client:
                wire = ContinuationWire(scoped, journal, profiles, clock, client, auth)
                wire.reserved = used
                wire.counts["generation"] = len(prior["attempts"])
                for trial in remaining:
                    case = cases[trial["case"], trial["context"]]
                    await wire.send(trial, study.request_body(trial["arm"], case.request.messages))
            complete = len(state["attempts"]) == len(scoped["schedule"]) and not state["disabled"]
            state["status"] = "completed" if complete else "partial"
        except study.RunStopped as exc:
            journal.stop(str(exc))
        except TimeoutError:
            journal.stop("deadline_or_allowance_expiry")
        except BaseException:
            journal.stop("incomplete_exit")
            raise
        finally:
            state["finished_utc"] = datetime.now(timezone.utc).isoformat()
            journal.save()
    return state


def main():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("mode", choices=("check", "live", "export"))
    command.add_argument("--authorize")
    args = command.parse_args()
    plan, cases = asyncio.run(study.prepare())
    raw = study.canonical(plan)
    study.require(study.MANIFEST.read_bytes() == raw and study.digest(raw) == MANIFEST, "Manifest changed")
    original = study.PRIVATE / "wave-1"
    prior = study.checked_journal(original, MANIFEST, 1)
    study.require(prior["mode"] == "live" and study.digest(study.canonical(prior)) == ORIGINAL_JOURNAL,
                  "The owner-authorized original journal is required")
    if args.mode == "export":
        combined = study.checked_journal(PARENT / "wave-1", MANIFEST, 1)
        study.require(combined["original_journal_sha256"] == ORIGINAL_JOURNAL
                      and combined["status"] != "running"
                      and combined["attempts"][:2] == prior["attempts"], "Continuation prefix or status changed")
        receipt = study.export(PARENT, PARENT / "review", plan, cases)
        print(json.dumps(receipt["waves"]))
        return
    allowance_bytes = study.private_read(study.PRIVATE / "allowance-1.json", 16384)
    study.require(study.digest(allowance_bytes) == ORIGINAL_ALLOWANCE, "Original quota evidence changed")
    allowance = json.loads(allowance_bytes, object_pairs_hook=study.unique_keys)
    now = datetime.now(timezone.utc)
    inputs = continuation_inputs(plan, prior, allowance, now)
    files = initial_artifacts(original, prior)
    if args.mode == "check":
        print(f"Verified {MAX_ATTEMPTS} untouched slots and {MAX_RESERVE} additional reserved tokens")
        return
    study.require(args.authorize == ORIGINAL_JOURNAL, "Explicit owner continuation authorization is required")
    auth = {"freellm": "Bearer free"}
    for provider in study.KEY_VARS:
        path = study.PRIVATE / f"{provider}.eval-key"
        key = study.private_read(path, 1026).rstrip(b"\r\n")
        study.require(path.stat().st_mtime <= study.timestamp(prior["started_utc"]).timestamp()
                      and 1 <= len(key) <= 1024 and all(33 <= byte <= 126 for byte in key),
                      "Invalid or changed evaluation key file")
        auth[provider] = "Bearer " + key.decode("ascii")
    study.private_parent(PARENT)
    PARENT.mkdir(mode=0o700)
    clock = study.LiveClock()
    clock.started -= (now - study.timestamp(prior["started_utc"])).total_seconds()
    transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0)
    state = asyncio.run(execute(PARENT / "wave-1", prior, files, inputs, cases, clock, transport, auth, mode="live"))
    print(json.dumps({key: state[key] for key in ("wave", "status", "stop_reason", "disabled")}))


if __name__ == "__main__":
    main()

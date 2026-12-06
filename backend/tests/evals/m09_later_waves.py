"""Admit sealed Waves 2 and 3 from the verified partial Wave 1 custody."""

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from tests.evals import m09_model_comparison as study
from tests.evals import m09_wave_one_continuation as wave_one
from tests.evals.scoring import canonical, digest, require, unique_keys

CONTINUATION = "52f60f6470a87ac3114ee76362281d325dcbe2c65d850c552036ff3f023c8b1b"
WAVE_ONE_RECEIPTS = (
    "6e31f4fa9bca25ca61d01fe44aefe76ef7a4ff43bad60d9abf90a590e270025a",
    "5c946f54d743681381bb780ae8fc1e19ff5ae8d9aa42f42ccfdc157773925c72",
)
RESET_ZONES = {"gemini": ZoneInfo("America/Los_Angeles"), "freellm": timezone.utc}


def wave_snapshot(directory, plan, wave):
    state = study.checked_journal(directory, wave_one.MANIFEST, wave)
    require(state["mode"] == "live" and state["status"] in {"completed", "partial", "stopped"},
            "A closed live journal is required")
    files = {"journal.json": study.private_read(directory / "journal.json")}
    envelope = json.loads(files["journal.json"], object_pairs_hook=unique_keys)
    require(envelope["state"] == state and envelope["sha256"] == digest(canonical(state)),
            "Journal changed during verification")
    for key in ("started_utc", "finished_utc"):
        study.timestamp(state[key])
    trials = iter(study.wave_trials(plan, wave))
    identity = ("wave", "provider", "arm", "case", "context", "repeat", "endpoint", "request_sha256",
                "request_bytes", "messages_sha256", "input_reserve", "output_reserve", "reserved_tokens")
    skipped_arms = set()
    for row in state["attempts"]:
        for trial in trials:
            if all(row.get(key) == trial[key] for key in identity):
                break
            skipped_arms.add(trial["arm"])
        else:
            raise ValueError("Journal attempt identity or order changed")
        # A paused arm never resumes in the same window, even for identical repeat bytes.
        require(row["arm"] not in skipped_arms, "Journal attempt identity or order changed")
    files.update(wave_one.initial_artifacts(directory, state))
    return state, files


def verified_wave_one(plan):
    require(read_allowance(1)[1] == wave_one.ORIGINAL_ALLOWANCE, "Original Wave 1 allowance changed")
    archives = (study.PRIVATE, wave_one.PARENT)
    original, combined = [wave_snapshot(parent / "wave-1", plan, 1) for parent in archives]
    for parent, (state, _), journal_sha, receipt_sha in zip(
        archives, (original, combined), (wave_one.ORIGINAL_JOURNAL, CONTINUATION), WAVE_ONE_RECEIPTS,
    ):
        require(digest(canonical(state)) == journal_sha, "Wave 1 journal seal changed")
        review = parent / "review"
        receipt = study.private_read(review / "receipt.json")
        require(digest(receipt) == receipt_sha, "Wave 1 receipt seal changed")
        record = json.loads(receipt, object_pairs_hook=unique_keys)
        require(record["manifest_sha256"] == wave_one.MANIFEST and record["waves"]["1"]["sha256"] == journal_sha
                and all(digest(study.private_read(review / name)) == sha
                        for name, sha in record["artifact_sha256"].items()), "Wave 1 export changed")
    prior, prior_files = original
    merged, merged_files = combined
    require(prior["status"] == "stopped" and len(prior["attempts"]) == 2
            and merged["status"] == "partial" and len(merged["attempts"]) == 63
            and merged["original_journal_sha256"] == wave_one.ORIGINAL_JOURNAL
            and merged["continuation_source_sha256"] == digest(Path(wave_one.__file__).read_bytes())
            and merged["quota_windows"] == prior["quota_windows"]
            and merged["attempts"][:2] == prior["attempts"]
            and all(merged_files.get(name) == raw for name, raw in prior_files.items() if name != "journal.json"),
            "Continuation does not preserve original Wave 1 custody")
    return combined


def read_allowance(wave):
    raw = study.private_read(study.PRIVATE / f"allowance-{wave}.json", 16384)
    return json.loads(raw, object_pairs_hook=unique_keys), digest(raw)


def custody(previous, allowance_sha):
    return {"wave_one_original_sha256": wave_one.ORIGINAL_JOURNAL, "wave_one_continuation_sha256": CONTINUATION,
            "predecessor_sha256": digest(canonical(previous)), "allowance_sha256": allowance_sha}


def admission(wave, first, previous, allowance, now, plan, approval):
    require(approval == CONTINUATION, "Explicit owner approval of the continuation seal is required")
    require(wave in (2, 3) and allowance["wave"] == wave and allowance["manifest_sha256"] == wave_one.MANIFEST,
            "Free-only quota record does not match the approved wave")
    require(previous["wave"] == wave - 1 and previous["mode"] == "live"
            and previous["status"] in {"completed", "partial"}, "Previous wave is not eligible for continuation")
    approval_fields = ("approval_utc", "approval_expiry_utc")
    require(all(first["quota_windows"][key] == previous["quota_windows"][key] == allowance[key]
                for key in approval_fields), "The original authorization window must be preserved")
    issued, expires = (study.timestamp(allowance[key]) for key in approval_fields)
    require(issued <= now < expires <= issued + timedelta(hours=72), "The bounded campaign authorization expired")
    bounds = allowance["providers"]
    scoped = study.wave_plan(plan, wave)
    require((len(scoped["schedule"]), scoped["limits"]["reserved_tokens"]) ==
            (100, {2: 461_310, 3: 445_050}[wave]), "Remaining wave budget changed")
    profiles = study.quota_profiles(scoped, bounds, now)
    windows = {key: allowance[key] for key in approval_fields}
    for provider, bound in bounds.items():
        keys = ("valid_from_utc", "valid_until_utc")
        start, end = (study.timestamp(bound[key]) for key in keys)
        previous_end = study.timestamp(previous["quota_windows"][provider]["valid_until_utc"])
        require(start >= previous_end and now >= study.timestamp(previous["finished_utc"]),
                "Distinct provider quota windows are unverified")
        if provider in RESET_ZONES:
            zone = RESET_ZONES[provider]
            local = start.astimezone(zone)
            prior_start = study.timestamp(previous["quota_windows"][provider]["valid_from_utc"])
            midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            require(prior_start.astimezone(zone).date() < local.date() and end <= midnight,
                    "Quota record must use a new daily window")
        deadline = min(study.timestamp(profiles[provider]["valid_until_utc"]), expires)
        require(deadline - now >= timedelta(minutes=1), "Insufficient time before authorization expires")
        profiles[provider].update(valid_until_utc=deadline.isoformat(),
                                  valid_until_ms=int((deadline - now).total_seconds() * 1000))
        windows[provider] = {key: bound[key] for key in keys}
    disabled = {key: reason for key, reason in previous["disabled"].items() if reason != "rate_limited"}
    if disabled.get("gemini") == "http_failure":
        last = next((row for row in reversed(previous["attempts"]) if row["provider"] == "gemini"), {})
        if last.get("http_status") == 503 and last.get("outcome") == "http_failure":
            del disabled["gemini"]  # New, distinct-window slots only. The prior request remains sealed.
    return scoped, profiles, windows, disabled


def live(wave, approval, allowance_sha, plan, cases, first):
    require(approval == CONTINUATION, "Explicit owner approval of the continuation seal is required")
    previous = first
    if wave == 3:
        previous, _ = wave_snapshot(study.PRIVATE / "wave-2", plan, 2)
        _, previous_allowance_sha = read_allowance(2)
        require(previous["quota_windows"].get("continuation_custody") == custody(first, previous_allowance_sha),
                "Wave 2 does not bind the verified predecessor and allowance")
    allowance, recorded_sha = read_allowance(wave)
    require(recorded_sha == allowance_sha, "Exact owner-verified allowance digest is required")
    destination = study.PRIVATE / f"wave-{wave}"
    require(not destination.exists(), "Wave journal already exists; no redispatch")
    scoped, profiles, windows, disabled = admission(wave, first, previous, allowance, datetime.now(timezone.utc),
                                                   plan, approval)
    windows["continuation_custody"] = custody(previous, recorded_sha)
    auth = {"freellm": "Bearer free"}
    for provider in study.KEY_VARS:
        path = study.PRIVATE / f"{provider}.eval-key"
        key = study.private_read(path, 1026).rstrip(b"\r\n")
        require(path.stat().st_mtime <= study.timestamp(first["started_utc"]).timestamp()
                and 1 <= len(key) <= 1024 and all(33 <= byte <= 126 for byte in key),
                "Invalid or changed evaluation key file")
        auth[provider] = "Bearer " + key.decode("ascii")
    return asyncio.run(study.execute(destination, scoped, cases, profiles, wave=wave, auth=auth,
                                     manifest_sha256=wave_one.MANIFEST, quota_windows=windows,
                                     prior_disabled=disabled, authorized=True))


def export(plan, cases, first_snapshot):
    snapshots = [first_snapshot]
    for wave in (2, 3):
        directory = study.PRIVATE / f"wave-{wave}"
        if not directory.exists():
            require(not (study.PRIVATE / "wave-3").exists(), "Wave 3 is missing its predecessor")
            break
        snapshot = wave_snapshot(directory, plan, wave)
        _, allowance_sha = read_allowance(wave)
        require(snapshot[0]["quota_windows"].get("continuation_custody") == custody(snapshots[-1][0], allowance_sha),
                "Later wave custody does not match its predecessor and allowance")
        snapshots.append(snapshot)
    count = len(snapshots)
    require(count >= 2, "Wave 1 already has a verified review export")
    output = wave_one.PARENT / f"review-waves-1-{count}"
    with TemporaryDirectory(dir=study.PRIVATE) as directory:
        parent = Path(directory)
        for wave, (_, files) in enumerate(snapshots, 1):
            target = parent / f"wave-{wave}"
            target.mkdir(mode=0o700)
            for name, raw in files.items():
                study.atomic_write(target / name, raw)
        return study.export(parent, output, plan, cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("verify", "live", "export"))
    parser.add_argument("--wave", type=int, choices=(2, 3))
    parser.add_argument("--approve-custody")
    parser.add_argument("--allowance-sha256")
    args = parser.parse_args()
    plan, cases = asyncio.run(study.prepare())
    raw = canonical(plan)
    require(study.MANIFEST.read_bytes() == raw and digest(raw) == wave_one.MANIFEST, "Manifest changed")
    snapshot = verified_wave_one(plan)
    if args.mode == "verify":
        print(json.dumps({"wave_one": snapshot[0]["status"], "attempts": len(snapshot[0]["attempts"]),
                          "continuation_sha256": CONTINUATION}))
    elif args.mode == "live":
        require(args.wave is not None, "Specify Wave 2 or Wave 3")
        state = live(args.wave, args.approve_custody, args.allowance_sha256, plan, cases, snapshot[0])
        print(json.dumps({key: state[key] for key in ("wave", "status", "stop_reason", "disabled")}))
    else:
        print(json.dumps(export(plan, cases, snapshot)["reported_metrics"], indent=2))


if __name__ == "__main__":
    main()

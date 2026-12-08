"""Durable local journal for the two fixed M-09V hosted generation runs."""

import asyncio
import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from tests.evals.hosted_generation import (
    INTERVAL_SECONDS, MAX_REQUESTS, MAX_TOKENS, MODEL, RETRY_SECONDS,
    AttemptBudget, token_charge, utc_now,
)
from tests.evals.scoring import digest, require, unique_keys


SCHEMA = "cyphr-m09v-checkpoint-v1"
FINAL_OUTCOMES = {
    "completion_received", "transport_failure", "http_failure", "interrupted_in_flight",
    "usage_exceeded_reservation", "unexpected_response_model",
}
TRANSPORT_ERRORS = {
    "attempt_timeout", "connect_timeout", "read_timeout", "write_timeout", "pool_timeout", "connect_error",
    "read_error", "write_error", "protocol_error", "decoding_error", "request_error",
}


def atomic_write(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temp, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def checkpoint_lock(directory):
    with (directory / "checkpoint.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another evaluation execution owns this checkpoint") from None
        yield


def timestamp(value):
    try:
        time = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("Invalid checkpoint timestamp") from None
    require(time.utcoffset() == timezone.utc.utcoffset(time), "Checkpoint timestamp must be UTC")
    return time


def copy_json(value):
    return json.loads(checkpoint_bytes(value))


def checkpoint_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()


class Checkpoint:
    def __init__(self, path, binding, seed_rows, seed_attempts, replay_case):
        self.path = path
        self.binding = binding
        self.seed_rows = seed_rows
        self.seed_attempts = seed_attempts
        self.replay_case = replay_case
        self.case_ids = binding["case_order"]
        self.case_position = {case_id: i for i, case_id in enumerate(self.case_ids)}
        if path.exists():
            envelope = json.loads(path.read_bytes(), object_pairs_hook=unique_keys)
            require(set(envelope) == {"sha256", "state"}
                    and digest(checkpoint_bytes(envelope["state"])) == envelope["sha256"],
                    "Checkpoint integrity hash mismatch")
            self.state = envelope["state"]
        else:
            self.state = {"schema": SCHEMA, "binding": binding, "segments": [], "attempts": [], "runs": [
                {"cases": copy_json(seed_rows), "isolation_probes": None},
                {"cases": [], "isolation_probes": None},
            ]}
        self.validate()

    def save(self):
        atomic_write(self.path, checkpoint_bytes({"state": self.state,
                     "sha256": digest(checkpoint_bytes(self.state))}) + b"\n")

    @property
    def attempts(self):
        return self.state["attempts"]

    @property
    def segments(self):
        return self.state["segments"]

    @property
    def runs(self):
        return self.state["runs"]

    @property
    def run_number(self):
        return 2 if self.runs[0]["isolation_probes"] is not None else 1

    def attempts_for(self, run, case_id):
        return [entry["record"] for entry in self.attempts if entry["run"] == run and entry["case_id"] == case_id]

    def budget(self):
        items = self.seed_attempts + [entry["record"] for entry in self.attempts]
        return AttemptBudget(requests=len(items), token_allowance_consumed=sum(map(token_charge, items)))

    def validate(self):
        require(set(self.state) == {"schema", "binding", "segments", "attempts", "runs"}
                and self.state["schema"] == SCHEMA and self.state["binding"] == self.binding,
                "Checkpoint configuration, protected artifacts or prompts changed")
        require(len(self.runs) == 2 and self.runs[0]["cases"][:len(self.seed_rows)] == self.seed_rows,
                "Checkpoint changed original hosted cases")
        self.validate_segments()
        previous = (1, len(self.seed_rows))
        previous_segment = 0
        case_attempts = {}
        for i, entry in enumerate(self.attempts, len(self.seed_attempts) + 1):
            record = entry["record"]
            run, case_id = entry["run"], entry["case_id"]
            require(type(run) is int and run in (1, 2) and case_id in self.case_position
                    and record["request"] == i, "Checkpoint request sequence or case changed")
            position = (run, self.case_position[case_id])
            require(position >= previous and position[1] <= len(self.runs[run - 1]["cases"])
                    and (run != 1 or position[1] >= len(self.seed_rows)) and entry["segment"] >= previous_segment,
                    "Invalid checkpoint attempt order")
            previous = position
            previous_segment = entry["segment"]
            self.validate_attempt(entry, i == len(self.seed_attempts) + len(self.attempts))
            case_attempts.setdefault((run, case_id), []).append(entry)

        for number, arm in enumerate(self.runs, 1):
            rows = arm["cases"]
            require([row["id"] for row in rows] == self.case_ids[:len(rows)], "Duplicate or out-of-order checkpoint cases")
            self.validate_arm(arm)
            require(number == 1 or not rows or self.runs[0]["isolation_probes"] is not None,
                    "Run 2 began before run 1 was verified")
            for row in rows[len(self.seed_rows) if number == 1 else 0:]:
                entries = case_attempts.get((number, row["id"]), [])
                require(entries and entries[-1]["record"]["outcome"] == "completion_received"
                        and sum(e["record"]["outcome"] == "completion_received" for e in entries) == 1,
                        "Checkpoint case has no unique recorded completion")
                expected = self.replay_case(row, [e["record"] for e in entries], entries[-1]["completion"])
                require(row == expected, "Checkpoint case disagrees with its saved completion")
            entries = case_attempts.get((number, self.case_ids[len(rows)]), []) if len(rows) < len(self.case_ids) else []
            require(not any(e["record"]["outcome"] == "completion_received" for e in entries[:-1]),
                    "Duplicate checkpoint completion")
        require(self.run_number == 2 or all(entry["run"] == 1 for entry in self.attempts),
                "Run 2 request before run 1 was verified")
        budget = self.budget()
        require(budget.requests <= MAX_REQUESTS and budget.token_allowance_consumed <= MAX_TOKENS,
                "Checkpoint exceeded the cumulative budget")

    def validate_segments(self):
        previous_end = None
        for index, segment in enumerate(self.segments, 1):
            start = timestamp(segment["started_utc"])
            end = timestamp(segment["ended_utc"]) if segment["ended_utc"] else None
            require(type(segment["number"]) is int and segment["number"] == index
                    and (index == 1 or previous_end is not None and start >= previous_end)
                    and (end is None and index == len(self.segments) and segment["stop"] is None
                         or end is not None and end >= start and segment["stop"] is not None),
                    "Checkpoint segment order changed")
            previous_end = end

    def validate_attempt(self, entry, last):
        case_id, segment, raw = entry["case_id"], entry["segment"], entry["completion"]
        record = entry["record"]
        meta = self.binding["cases"][case_id]
        if meta.get("derived"):
            # A follow-up the runtime condenses has no pre-computable prompt: its
            # text is model output, so the attempt is bound to its own accounting.
            require(type(record["reserved_tokens"]) is int and record["reserved_tokens"] > 0
                    and (segment is None or type(segment) is int and 1 <= segment <= len(self.segments)),
                    "Checkpoint prompt or reservation changed")
        else:
            require(entry["prompt_sha256"] == meta["prompt_sha256"] and record["reserved_tokens"] == meta["reserved_tokens"]
                    and type(segment) is int and 1 <= segment <= len(self.segments), "Checkpoint prompt or reservation changed")
        segment_record = self.segments[segment - 1]
        start = timestamp(record["started_utc"])
        require(start >= timestamp(segment_record["started_utc"]), "Attempt predates its segment")
        outcome = record["outcome"]
        if outcome == "in_flight":
            require(last and segment_record["ended_utc"] is None and raw is None and record["usage"] is None,
                    "Unexpected in-flight checkpoint attempt")
            return
        require(outcome in FINAL_OUTCOMES and (raw is not None) == (outcome == "completion_received"),
                "Invalid checkpoint attempt outcome")
        end = timestamp(record["ended_utc"])
        require(end >= start and (segment_record["ended_utc"] is None or end <= timestamp(segment_record["ended_utc"])),
                "Invalid checkpoint attempt timestamps")
        status = record["http_status"]
        if outcome == "transport_failure":
            require(record.get("transport_error") in TRANSPORT_ERRORS and record["usage"] is None,
                    "Invalid sanitized transport outcome")
        if outcome == "http_failure":
            require(type(status) is int and 300 <= status <= 599
                    and record.get("retryable") is (status == 408 or 500 <= status < 600)
                    and record["usage"] is None, "Invalid HTTP failure outcome")
        if raw is not None:
            require(type(status) is int and 200 <= status < 300 and set(raw) == {"choices", "model", "usage"}
                    and raw["model"] in (None, MODEL) and raw["model"] == record["response_model"]
                    and raw["usage"] == record["usage"], "Invalid saved completion metadata")

    def validate_arm(self, arm):
        if arm["isolation_probes"] is not None:
            require(len(arm["cases"]) == len(self.case_ids)
                    and all(not row["isolation_violations"] for row in arm["cases"])
                    and arm["isolation_probes"] == self.binding["isolation_probes"],
                    "Checkpoint finalized an incomplete or unsafe arm")

    async def begin(self):
        require(self.runs[1]["isolation_probes"] is None, "Both runs are already complete")
        if self.segments and self.segments[-1]["stop"]:
            require(self.segments[-1]["stop"]["resume_allowed"], "Previous checkpoint stop requires investigation")
        if self.attempts:
            last = self.attempts[-1]["record"]
            require(last["outcome"] not in {"usage_exceeded_reservation", "unexpected_response_model"}
                    and (last["outcome"] != "http_failure" or last["retryable"]),
                    "Previous provider stop requires investigation")
            if last["outcome"] == "in_flight":
                last.update(outcome="interrupted_in_flight", ended_utc=utc_now())
            cooldown = self.cooldown(last)
        else:
            # The original execution did not record wall-clock attempt times.
            cooldown = RETRY_SECONDS
        if self.segments and self.segments[-1]["ended_utc"] is None:
            self.finish({"reason": "interrupted", "resume_allowed": True})
        self.segments.append({"number": len(self.segments) + 1, "started_utc": utc_now(), "ended_utc": None, "stop": None})
        self.save()
        if cooldown:
            await asyncio.sleep(cooldown)

    @staticmethod
    def cooldown(record):
        now = datetime.now(timezone.utc)
        if (record["outcome"] in {"transport_failure", "interrupted_in_flight"} or record.get("retryable")):
            return max(0.0, RETRY_SECONDS - (now - timestamp(record["ended_utc"])).total_seconds())
        return max(0.0, INTERVAL_SECONDS - (now - timestamp(record["started_utc"])).total_seconds())

    def finish(self, stop):
        segment = self.segments[-1]
        segment.update(ended_utc=utc_now(), stop=stop)
        self.save()

    def start_attempt(self, case_id, prompt_sha256, record):
        run = self.run_number
        require(case_id == self.case_ids[len(self.runs[run - 1]["cases"])], "Attempt is for the wrong checkpoint case")
        entry = {"run": run, "case_id": case_id, "segment": len(self.segments), "prompt_sha256": prompt_sha256,
                 "record": copy_json(record), "completion": None}
        budget = self.budget()
        require(record["request"] == budget.requests + 1 and record["request"] <= MAX_REQUESTS
                and budget.token_allowance_consumed + record["reserved_tokens"] <= MAX_TOKENS,
                "Attempt would violate the cumulative budget")
        self.validate_attempt(entry, True)
        self.attempts.append(entry)
        self.save()

    def finish_attempt(self, record, completion):
        entry = self.attempts[-1]
        require(entry["record"]["outcome"] == "in_flight" and entry["record"]["request"] == record["request"],
                "Finishing an unreserved checkpoint attempt")
        entry.update(record=copy_json(record), completion=copy_json(completion))
        self.validate_attempt(entry, True)
        self.save()

    def recover_completion(self, case_id):
        if not self.attempts:
            return None
        entry = self.attempts[-1]
        if entry["run"] == self.run_number and entry["case_id"] == case_id:
            return copy_json(entry["completion"])
        return None

    def commit_case(self, row):
        run = self.runs[self.run_number - 1]
        require(row["id"] == self.case_ids[len(run["cases"])], "Duplicate or unexpected checkpoint case")
        run["cases"].append(copy_json(row))
        self.save()

    def commit_probes(self, probes):
        run = self.runs[self.run_number - 1]
        candidate = {**run, "isolation_probes": probes}
        self.validate_arm(candidate)
        run["isolation_probes"] = copy_json(probes)
        self.save()

"""Durable FreeLLM admission and settlement shared by all beta workers."""

import asyncio
import logging
from datetime import datetime, timezone
from math import ceil
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError


logger = logging.getLogger(__name__)
DAY_MS = 86_400_000
SEND_WINDOW_MS = 500
SPACING_MS = 1_000 + SEND_WINDOW_MS
LEASE_MS = 120_000
ATTEMPT_SECONDS = 75
COOLDOWN_WRITE_SECONDS = 5
STATE_ID = "freellm-v1"
EMPTY = {"requests": 0, "tokens": 0}
STORE_FAILURE = "FreeLLM quota service is unavailable."
WORKER_FAILURE = "Beta worker start blocked. Verify the paused ledger and previous worker before recovery."


def next_midnight(now):
    return (now // DAY_MS + 1) * DAY_MS


def iso_utc(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def limited(detail, delay_ms, reason=None):
    headers = {}
    if delay_ms is not None:
        headers["Retry-After"] = str(max(1, ceil(delay_ms / 1000)))
    if reason:
        headers["X-FreeLLM-Limit-Reason"] = reason
    return HTTPException(429, detail, headers=headers)


class FreeLLMQuota:
    """A single majority-acknowledged, versioned ledger for the deployment."""

    def __init__(self, records, settings, *, minimum_reserve=1, require_worker=False):
        self.records = records
        self.settings = settings
        self.minimum_reserve = minimum_reserve
        self.pending_cooldowns = set()
        self.cooldown_unconfirmed = False
        self.require_worker = require_worker
        self.worker_id = None

    async def claim_worker(self):
        """Claim an operator-paused ledger once. Never expire or release it automatically."""
        worker_id = uuid4().hex
        try:
            async with asyncio.timeout(COOLDOWN_WRITE_SECONDS):
                result = await self.records.update_one(
                    {"_id": STATE_ID, "paused": True, "worker_id": {"$exists": False}},
                    {"$set": {"worker_id": worker_id}, "$currentDate": {"worker_started_at": True},
                     "$inc": {"revision": 1}},
                )
            if result.matched_count == 1:
                self.worker_id = worker_id
                return
        except (PyMongoError, TimeoutError):
            pass  # An unacknowledged write may have landed. Require operator recovery.
        raise RuntimeError(WORKER_FAILURE) from None

    def _ledger_match(self):
        if not self.require_worker:
            return {"_id": STATE_ID}
        if self.worker_id is None:
            raise ValueError(WORKER_FAILURE)
        return {"_id": STATE_ID, "worker_id": self.worker_id}

    async def _snapshot(self):
        pipeline = [
            {"$match": self._ledger_match()},
            {"$set": {"clock": {"$toLong": "$$NOW"}}},
        ]
        rows = await self.records.aggregate(pipeline).to_list(length=1)
        if not rows:
            if self.require_worker:
                raise ValueError(WORKER_FAILURE)
            try:
                await self.records.update_one({"_id": STATE_ID}, {"$setOnInsert": {
                    "revision": 0, "days": {}, "active": {}, "next_start": 0,
                    "cooldown": 0, "paused": False,
                }}, upsert=True)
            except DuplicateKeyError:
                pass  # Another worker initialized the singleton.
            rows = await self.records.aggregate(pipeline).to_list(length=1)
        state = rows[0]
        now = state["clock"]
        state["active"] = {key: lease for key, lease in state["active"].items() if lease["expires"] > now}
        keep = {self._day(now), *(lease["day"] for lease in state["active"].values())}
        state["days"] = {key: day for key, day in state["days"].items() if key in keep}
        return state

    @staticmethod
    def _day(now):
        return str(now // DAY_MS)

    @staticmethod
    def _totals(state, user):
        day = state["days"].get(FreeLLMQuota._day(state["clock"]), {})
        return day.get("users", {}).get(user, EMPTY), day.get("total", EMPTY)

    async def _save(self, state, *, ticket):
        match = {**self._ledger_match(), "revision": state["revision"]}
        fields = {key: state[key] for key in ("days", "active", "next_start", "cooldown")}
        # Keep reservations on the correct UTC day and anchor pacing at the write.
        clock = {"$toLong": "$$NOW"}
        match["$expr"] = {"$and": [
            {"$gte": [clock, state["clock"]]},
            {"$lt": [clock, next_midnight(state["clock"])]},
        ]}
        values = {key: {"$literal": value} for key, value in fields.items()}
        values["revision"] = {"$add": ["$revision", 1]}
        values["next_start"] = {"$add": [clock, SPACING_MS]}
        update = [
            {"$set": values},
            {"$set": {f"active.{ticket}.expires": {"$add": [clock, LEASE_MS]}}},
        ]
        result = await self.records.update_one(match, update)
        return result.matched_count == 1

    def _availability(self, state, user, tokens):
        now = state["clock"]
        own, deployment = self._totals(state, user)
        limits = self.settings
        reset = next_midnight(now) - now
        if state["paused"]:
            return "disabled", None, 0
        if self.cooldown_unconfirmed:
            return "unavailable", None, 0
        if self.pending_cooldowns:
            return "throttled", "upstream", 1_000
        if own["requests"] >= limits.user_requests or own["tokens"] >= limits.user_tokens:
            return "exhausted", "account", reset
        if deployment["requests"] >= limits.deployment_requests or deployment["tokens"] >= limits.deployment_tokens:
            return "exhausted", "deployment", reset
        if tokens > min(limits.user_tokens - own["tokens"], limits.deployment_tokens - deployment["tokens"]):
            return "exhausted", "insufficient_reserve", reset
        if state["cooldown"] > now:
            return "throttled", "upstream", state["cooldown"] - now
        active = tuple(state["active"].values())
        if len(active) >= 2 or any(lease["user"] == user for lease in active):
            return "busy", None, 1_000
        if state["next_start"] > now:
            return "busy", None, state["next_start"] - now
        return "ready", None, 0

    async def reserve(self, user, tokens):
        loop = asyncio.get_running_loop()
        try:
            for _ in range(3):
                state = await self._snapshot()
                now = state["clock"]
                status, reason, delay = self._availability(state, user, tokens)
                if status == "disabled":
                    raise HTTPException(503, "FreeLLM is paused.")
                if status == "unavailable":
                    raise HTTPException(503, STORE_FAILURE)
                if status != "ready":
                    detail = {
                        "account": "Your FreeLLM daily allowance is exhausted. It resets at 00:00 UTC.",
                        "deployment": "The shared FreeLLM daily allowance is exhausted. It resets at 00:00 UTC.",
                        "insufficient_reserve": "The remaining FreeLLM allowance cannot cover this request's token reserve.",
                        "upstream": "FreeLLM is temporarily rate limited upstream.",
                        None: "FreeLLM is busy. Try again shortly.",
                    }[reason]
                    # A smaller approved question may still fit after a request-specific denial.
                    raise limited(detail, delay if reason != "insufficient_reserve" else None, reason)
                day_id = self._day(now)
                day = state["days"].setdefault(day_id, {"total": EMPTY.copy(), "users": {}})
                own = day["users"].setdefault(user, EMPTY.copy())
                for totals in (own, day["total"]):
                    totals["tokens"] += tokens
                    totals["requests"] += 1
                ticket = uuid4().hex
                state["active"][ticket] = {"user": user, "day": day_id, "tokens": tokens}
                started = loop.time()
                if await self._save(state, ticket=ticket):
                    # No wire call if the DB acknowledgment arrived too late.
                    if loop.time() >= started + SEND_WINDOW_MS / 1000:
                        await self.settle(ticket, usage=0, unsent=True)
                        raise HTTPException(503, STORE_FAILURE)
                    return ticket, started + SEND_WINDOW_MS / 1000
        except (PyMongoError, KeyError, TypeError, IndexError, ValueError):
            logger.warning("FreeLLM quota reservation could not be confirmed.")
            raise HTTPException(503, STORE_FAILURE) from None
        raise HTTPException(503, STORE_FAILURE)

    async def settle(self, ticket, *, usage=None, unsent=False):
        try:
            field = f"active.{ticket}"
            match = {**self._ledger_match(), field: {"$exists": True}}
            increment = {"revision": 1}
            if usage is not None:
                state = await self._snapshot()
                lease = state["active"].get(ticket)
                if lease is None:
                    return  # Already settled or expired with its full reservation charged.
                match["$expr"] = {"$gt": [f"${field}.expires", {"$toLong": "$$NOW"}]}
                day = f"days.{lease['day']}"
                for totals in (f"{day}.users.{lease['user']}", f"{day}.total"):
                    increment[f"{totals}.tokens"] = usage - lease["tokens"]
                    if unsent:
                        increment[f"{totals}.requests"] = -1
            # Only one settlement can remove the ticket. Concurrent reservations
            # observe the changed revision and refresh their admission snapshot.
            await self.records.update_one(match, {"$inc": increment, "$unset": {field: ""}})
            return
        except (PyMongoError, KeyError, TypeError, IndexError, ValueError):
            pass
        logger.warning("FreeLLM quota reconciliation could not be confirmed.")
        raise HTTPException(503, STORE_FAILURE)

    def observe_cooldown(self, ticket, delay):
        task = asyncio.create_task(self._persist_cooldown(ticket, delay))
        self.pending_cooldowns.add(task)
        task.add_done_callback(self.pending_cooldowns.discard)
        return task

    async def _persist_cooldown(self, ticket, delay):
        # An observed 429 changes the shared deadline even if its lease expired.
        # A revision-independent update cannot lose to unrelated reservations.
        for _ in range(2):
            try:
                async with asyncio.timeout(COOLDOWN_WRITE_SECONDS):
                    result = await self.records.update_one(self._ledger_match(), [
                        {"$set": {
                            "cooldown": {"$max": ["$cooldown", {"$add": [{"$toLong": "$$NOW"}, delay * 1000]}]},
                            "revision": {"$add": ["$revision", 1]},
                        }},
                        {"$unset": f"active.{ticket}"},
                    ])
                if result.matched_count == 1:
                    return True
            except (PyMongoError, TimeoutError, ValueError):
                pass
        self.cooldown_unconfirmed = True
        logger.error("FreeLLM upstream cooldown could not be persisted. Paused this worker.")
        return False

    async def close(self):
        await asyncio.gather(*self.pending_cooldowns)

    def configured_totals(self):
        return {"tokens_limit": self.settings.user_tokens, "requests_limit": self.settings.user_requests}

    async def usage(self, user):
        try:
            state = await self._snapshot()
            own, _ = self._totals(state, user)
            status, reason, delay = self._availability(state, user, self.minimum_reserve)
            return {
                **self.configured_totals(),
                "availability": status,
                "limit_reason": reason,
                "tokens_used": own["tokens"],
                "requests_used": own["requests"],
                "tokens_remaining": max(0, self.settings.user_tokens - own["tokens"]),
                "requests_remaining": max(0, self.settings.user_requests - own["requests"]),
                "observed_at": iso_utc(state["clock"]),
                "reset_at": iso_utc(next_midnight(state["clock"])),
                "retry_after_seconds": ceil(delay / 1000) if delay else None,
            }
        except (PyMongoError, KeyError, TypeError, IndexError, ValueError):
            logger.warning("FreeLLM quota usage unavailable.")
            raise HTTPException(503, STORE_FAILURE) from None

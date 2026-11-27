"""Guests (slice 4c): someone who makes a plan without signing in (decision #51).

A guest is a random id in an httpOnly cookie (`cfc_guest`). Their one plan lives in Redis
for 24 hours, not in Postgres: nobody owns it yet, so it should disappear by itself. When
the guest signs in, the plan is claimed into Postgres (slice 4c-3).

Redis key (expires with the plan):
  guest:<guest id>:plan   JSON {id, handle, created_at, expires_at, constraints, items}

Two different random values, on purpose:
  guest id  the cookie's value: whoever has it can read the plan, so it must never appear
            in a response body (page scripts could read it there, defeating httpOnly)
  plan id   "g_..." shown to the page; knowing it gives no access to anything

Design reasons: docs/decisions.md #64.
"""

import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import redis

from cf_coach.agent.tools import PlanStore, SavedConstraints, SavedItem

GUEST_COOKIE = "cfc_guest"
GUEST_PLAN_TTL = timedelta(hours=24)
# what new_guest_id() makes: 24 random bytes -> 32 url-safe characters
GUEST_ID = re.compile(r"[A-Za-z0-9_-]{32}")


def new_guest_id() -> str:
    return secrets.token_urlsafe(24)


def valid_guest_id(value: str | None) -> bool:
    """A cookie we could have set. Anything else is treated as "no guest" (never used as a
    Redis key), so a hand-made cookie can't point at other keys."""
    return value is not None and GUEST_ID.fullmatch(value) is not None


def guest_plan_key(guest_id: str) -> str:
    return f"guest:{guest_id}:plan"


class RedisPlanStore(PlanStore):
    """save_plan's store for a guest run: one plan per guest, replaced by the next one
    (like an account's active plan), gone after GUEST_PLAN_TTL."""

    def __init__(self, r: redis.Redis, guest_id: str, now: datetime | None = None):
        self.r = r
        self.guest_id = guest_id
        self.now = now                      # tests fix the clock; None = the real time

    def save(self, handle: str, constraints: SavedConstraints, items: list[SavedItem]) -> str:
        now = self.now or datetime.now(timezone.utc)
        plan_id = "g_" + secrets.token_urlsafe(9)
        record = {"id": plan_id, "handle": handle,
                  "created_at": now.isoformat(),
                  "expires_at": (now + GUEST_PLAN_TTL).isoformat(),
                  "constraints": constraints.model_dump(),
                  "items": [i.model_dump() for i in items]}
        # EX = Redis deletes the key itself after 24 h; no clean-up job needed
        self.r.set(guest_plan_key(self.guest_id), json.dumps(record),
                   ex=int(GUEST_PLAN_TTL.total_seconds()))
        return plan_id


@dataclass
class GuestPlan:
    id: str
    handle: str
    created_at: datetime
    expires_at: datetime
    constraints: dict            # raw JSON, read by plans.read_plan like a Postgres row's
    items: list


def load_guest_plan(r: redis.Redis, guest_id: str | None) -> GuestPlan | None:
    """The guest's plan, or None (no valid cookie, never made one, or it expired)."""
    if not valid_guest_id(guest_id):
        return None
    raw = r.get(guest_plan_key(guest_id))
    if raw is None:
        return None
    d = json.loads(raw)
    return GuestPlan(id=d["id"], handle=d["handle"],
                     created_at=datetime.fromisoformat(d["created_at"]),
                     expires_at=datetime.fromisoformat(d["expires_at"]),
                     constraints=d["constraints"], items=d["items"])

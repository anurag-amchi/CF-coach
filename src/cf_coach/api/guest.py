"""Guests (slice 4c): someone who makes a plan without signing in (decision #51).

A guest is a random id in an httpOnly cookie (`cfc_guest`). Their one plan lives in Redis
for 24 hours, not in Postgres: nobody owns it yet, so it should disappear by itself. When
the guest signs in, the plan is claimed into Postgres (slice 4c-3).

Redis keys (all expire):
  guest:<guest id>:plan       JSON {id, handle, created_at, expires_at, constraints, items}
  guest:ip:<ip>:<YYYY-MM-DD>  how many guest plan runs this IP started that day (UTC)

A guest may start one plan run per IP per day (slice 4c-2): plans cost LLM tokens, and a
new guest cookie is free to get, so the cap can't be per cookie.

Two different random values, on purpose:
  guest id  the cookie's value: whoever has it can read the plan, so it must never appear
            in a response body (page scripts could read it there, defeating httpOnly)
  plan id   "g_..." shown to the page; knowing it gives no access to anything

At sign-in, claim_guest_plan (4c-3) moves the plan into Postgres as the account's plan.

Design reasons: docs/decisions.md #64 (the plan store), #65 (guest runs, the IP cap),
#66 (the claim).
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

import redis
from fastapi import Cookie, Request, Response
from sqlalchemy.orm import Session

from cf_coach.agent.tools import DbPlanStore, PlanStore, SavedConstraints, SavedItem
from cf_coach.db.models import Account

log = logging.getLogger("cf_coach.api")

GUEST_COOKIE = "cfc_guest"
GUEST_PLAN_TTL = timedelta(hours=24)
GUEST_PLANS_PER_DAY = 1                # per IP

# a route reads the guest cookie by naming this as a parameter's type
GuestCookie = Annotated[str | None, Cookie(alias=GUEST_COOKIE)]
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

    def __init__(self, r: redis.Redis, guest_id: str, now: datetime | None = None,
                 from_showcase: bool = False):
        self.r = r
        self.guest_id = guest_id
        self.now = now                      # tests fix the clock; None = the real time
        # A copy of a showcase plan (tourist's week, copied so the buttons work). It is
        # never claimed at sign-in: it says nothing about who the guest is (#105).
        self.from_showcase = from_showcase

    def save(self, handle: str, constraints: SavedConstraints, items: list[SavedItem]) -> str:
        now = self.now or datetime.now(timezone.utc)
        plan_id = "g_" + secrets.token_urlsafe(9)
        record = {"id": plan_id, "handle": handle,
                  "created_at": now.isoformat(),
                  "expires_at": (now + GUEST_PLAN_TTL).isoformat(),
                  "constraints": constraints.model_dump(),
                  "items": [i.model_dump() for i in items],
                  "from_showcase": self.from_showcase}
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
    from_showcase: bool = False  # a copy of a showcase plan: never claimed (#105)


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
                     constraints=d["constraints"], items=d["items"],
                     from_showcase=d.get("from_showcase", False))   # older records: False


# ---------- guest runs (slice 4c-2) ----------

def guest_owner(guest_id: str) -> str:
    """The run owner / lock name for a guest: "g:" + a SHA-256 of the cookie (#71).
    A hash, because it is stored (Redis keys, agent_runs.owner) and the cookie is a
    secret: whoever reads the database can't turn the hash back into a working cookie.
    Firebase uids never contain ":", so this can't equal an account's uid."""
    return "g:" + hashlib.sha256(guest_id.encode()).hexdigest()[:32]


def set_guest_cookie(response: Response, guest_id: str) -> None:
    """Set (or refresh) the cookie for as long as the plan it leads to lives. Same flags
    as the session cookie: page scripts can't read it, HTTPS only, no cross-site POSTs."""
    response.set_cookie(GUEST_COOKIE, guest_id, max_age=int(GUEST_PLAN_TTL.total_seconds()),
                        path="/", httponly=True, secure=True, samesite="lax")


def trusted_proxy_hops() -> int:
    """How many proxies in front of the API add themselves to X-Forwarded-For.
    0 (the default, running locally) = there are none, so the header is ignored.
    Set TRUSTED_PROXY_HOPS when deploying (#54), once it's checked what Vercel and Caddy send."""
    return int(os.environ.get("TRUSTED_PROXY_HOPS", "0"))


def client_ip(peer: str | None, forwarded_for: str | None, hops: int) -> str:
    """The caller's IP for the guest cap.

    Each proxy appends the address it got the request from to X-Forwarded-For, so the
    list reads "what the client claimed, ..., what proxy 1 saw, what proxy 2 saw".
    Only the last `hops` entries were written by our own proxies; anything left of them
    the caller can type themselves. So the client is the hops-th entry from the right,
    never the first one. With fewer entries than hops, use the leftmost real one.
    """
    if hops <= 0 or not forwarded_for:
        return peer or "unknown"
    parts = [p.strip() for p in forwarded_for.split(",") if p.strip()]
    if not parts:
        return peer or "unknown"
    return parts[-hops] if len(parts) >= hops else parts[0]


# Our Vercel proxy (frontend/src/proxy.ts) puts the visitor's IP in CLIENT_IP_HEADER, with
# the shared secret beside it (#115). Behind Vercel, X-Forwarded-For can't be used: Caddy
# only sees Vercel's machines, and Vercel publishes no fixed list of them to trust.
CLIENT_IP_HEADER = "x-cfc-client-ip"
PROXY_SECRET_HEADER = "x-cfc-proxy-secret"


def proxy_secret() -> str | None:
    """PROXY_SECRET, the same value in the server's .env and in Vercel's settings.
    Unset (locally, in tests) = no request is believed, X-Forwarded-For rules alone."""
    return os.environ.get("PROXY_SECRET") or None


def vouched_ip(headers: Mapping[str, str], secret: str | None) -> str | None:
    """The visitor's IP as our proxy reported it, or None if the request can't prove it came
    from our proxy. Anyone can type these two headers; only our proxy knows the secret.
    compare_digest takes the same time whatever the first wrong character, so the secret
    can't be guessed one character at a time by timing the replies."""
    if not secret:
        return None
    sent = headers.get(PROXY_SECRET_HEADER)
    if not sent or not hmac.compare_digest(sent.encode(), secret.encode()):
        return None
    try:   # it becomes part of a Redis key: only a real IP address gets in
        return str(ipaddress.ip_address(headers.get(CLIENT_IP_HEADER, "").strip()))
    except ValueError:
        return None


def request_ip(request: Request) -> str:
    """The caller's IP for the guest caps: what our Vercel proxy vouches for, else what
    Caddy saw (X-Forwarded-For, TRUSTED_PROXY_HOPS), else the direct peer."""
    vouched = vouched_ip(request.headers, proxy_secret())
    if vouched is not None:
        return vouched
    return client_ip(request.client.host if request.client else None,
                     request.headers.get("x-forwarded-for"), trusted_proxy_hops())


def ip_key(ip: str, now: datetime) -> str:
    return f"guest:ip:{ip}:{now.date().isoformat()}"


def seconds_to_midnight(now: datetime) -> int:
    """Seconds until the next UTC midnight, when the day's counter starts again."""
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


def code_ip_key(ip: str, now: datetime) -> str:
    """The code-only plans' counter (#89): apart from the AI plan's, so one never uses up
    the other."""
    return f"guest:code:{ip}:{now.date().isoformat()}"


def take_daily_slot(r: redis.Redis, key: str, cap: int, now: datetime) -> int | None:
    """Count one use of a per-day cap. None = allowed; a number = over the cap, the
    seconds until it resets (for retry_after_s).

    INCR is atomic: two requests at the same moment get 1 and 2, never 1 and 1, so a
    "read the count, then write count+1" race can't let both through.
    """
    count = r.incr(key)
    if count == 1:
        # the first use today: the key deletes itself after midnight (+60 s of margin)
        r.expire(key, seconds_to_midnight(now) + 60)
    if count > cap:
        return seconds_to_midnight(now)
    return None


def take_guest_slot(r: redis.Redis, ip: str, now: datetime) -> int | None:
    """Count one guest AI plan run for this IP today (see take_daily_slot)."""
    return take_daily_slot(r, ip_key(ip, now), GUEST_PLANS_PER_DAY, now)


def give_back_guest_slot(r: redis.Redis, ip: str, now: datetime) -> None:
    """The run didn't start after all (this guest already has one going): undo the count."""
    r.decr(ip_key(ip, now))


# ---------- the claim at sign-in (slice 4c-3) ----------

def claim_handle(account_handle: str | None, plan_handle: str) -> str | None:
    """Which handle a claimed plan is saved under, or None = don't claim it.

    An account with no handle yet takes the plan's (that's who the guest planned for).
    An account linked to another handle keeps its own plans: the guest plan was for
    someone else, and moving it in would replace the account's real plan."""
    if account_handle is None:
        return plan_handle
    return account_handle if account_handle.lower() == plan_handle.lower() else None


def claim_guest_plan(session: Session, r: redis.Redis, account: Account,
                     guest_id: str | None) -> int | None:
    """Move the guest's Redis plan into Postgres as the account's active plan. Returns the
    new Postgres plan id, or None when there was nothing to claim.

    Postgres first, then delete the Redis key: if the write fails, the guest plan is still
    there to claim on the next sign-in. (Two sign-ins at the same moment could both copy
    it; the second copy just replaces the first as the active plan.)"""
    plan = load_guest_plan(r, guest_id)
    if plan is None:
        return None
    if plan.from_showcase:
        # tourist's week, copied to try the buttons: not the guest's own plan, and its
        # handle isn't theirs. Left to expire; the account links its own handle (#105).
        log.info("guest plan %s is a showcase copy: not claimed", plan.id)
        return None
    handle = claim_handle(account.handle, plan.handle)
    if handle is None:
        log.info("guest plan %s is for %s, account %s is %s: not claimed",
                 plan.id, plan.handle, account.uid, account.handle)
        return None
    account.handle = handle            # committed by the store's commit, with the plan
    plan_id = DbPlanStore(session).save(handle, SavedConstraints.model_validate(plan.constraints),
                                        [SavedItem.model_validate(i) for i in plan.items])
    r.delete(guest_plan_key(guest_id))
    return plan_id


def delete_guest_cookie(response: Response) -> None:
    response.delete_cookie(GUEST_COOKIE, path="/", httponly=True, secure=True, samesite="lax")


def save_guest_items(r: redis.Redis, guest_id: str, items: list[SavedItem]) -> bool:
    """Replace the items of the guest's plan (slice 7's buttons). KEEPTTL: the plan still
    expires when it was going to; a button press doesn't buy another 24 hours.
    False if the plan expired in the meantime."""
    key = guest_plan_key(guest_id)
    raw = r.get(key)
    if raw is None:
        return False
    record = json.loads(raw)
    record["items"] = [i.model_dump() for i in items]
    r.set(key, json.dumps(record), keepttl=True)
    return True

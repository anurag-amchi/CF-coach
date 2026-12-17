"""Showcase handles (#84, #90): a real AI plan per handle (tourist, rainboy, a friend's
beginner account), stored so a visitor sees it at once, with when it was made and a
labelled replay of the run that made it. No fake delay: the plan says when it was made.

  GET  /api/showcase                  every showcase handle that has a stored plan
  GET  /api/showcase/{handle}         one of them
  POST /api/showcase/{handle}/copy    a guest's own copy, so swap / easier / harder work
                                      without changing the stored plan

Storage: plans rows with status "showcase" (the current one) and "showcase_old" (earlier
weeks). Plans are keyed by handle, and anyone can link `tourist` to an account (handles
aren't verified, #84), so a showcase row must never become an account's active plan:
ShowcasePlanStore never touches "active" rows, and plans_query skips both statuses.
Its agent_runs row has owner "showcase", which makes the trace public (runs.get_run).

The worker re-makes each one once a week (make_showcase, worker.showcase_due).
"""

import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from cf_coach.agent.tools import PlanStore
from cf_coach.api import budget, guest
from cf_coach.api.auth import AUTH_ERRORS, OptionalAccount
from cf_coach.api.common import ERRORS, ApiError, DbSession, Handle, RedisConn
from cf_coach.api.contract import PlanOut, ShowcaseOut, ShowcasesOut
from cf_coach.api.guest import GuestCookie
from cf_coach.api.plans import guest_plan_out, plans_out, read_plan
from cf_coach.db.models import AgentRun, Plan

log = logging.getLogger("cf_coach.api")
router = APIRouter(prefix="/api/showcase", tags=["showcase"])

SHOWCASE_OWNER = "showcase"          # agent_runs.owner of a showcase run: readable by anyone
SHOWCASE, SHOWCASE_OLD = "showcase", "showcase_old"
DEFAULT_HANDLES = "tourist,rainboy"  # the friend's beginner handle is added in the env
KEEP_FOR = timedelta(days=6)         # a showcase plan younger than this isn't made again


def showcase_handles() -> list[str]:
    """SHOWCASE_HANDLES, comma separated: config, not code (a handle is added without a
    deploy of new code)."""
    raw = os.environ.get("SHOWCASE_HANDLES", DEFAULT_HANDLES)
    return [h.strip() for h in raw.split(",") if h.strip()]


class ShowcasePlanStore(PlanStore):
    """save_plan's store for a showcase run: the handle's previous showcase plan becomes
    "showcase_old" and the new one "showcase", in one transaction. Active plans untouched."""

    def __init__(self, session: Session):
        self.session = session

    def save(self, handle, constraints, items):
        session = self.session
        try:
            session.execute(update(Plan)
                            .where(Plan.handle == handle, Plan.status == SHOWCASE)
                            .values(status=SHOWCASE_OLD))
            plan = Plan(handle=handle, constraints=constraints.model_dump(),
                        items=[i.model_dump() for i in items], status=SHOWCASE)
            session.add(plan)
            session.flush()
            plan_id = plan.id
            session.commit()
        except Exception:
            session.rollback()
            raise
        return plan_id


# ---------- making one (the worker's weekly job) ----------

def is_recent(made_at: datetime | None, now: datetime) -> bool:
    """Redis has no volume, so a restart forgets the weekly key and the jobs are queued
    again; Postgres remembers when the plan was made, so no tokens are spent twice."""
    return made_at is not None and now - made_at < KEEP_FOR


def make_showcase(r, handle: str) -> bool:
    """Sync the handle, then a plain "plan my week" web run saved with ShowcasePlanStore and
    logged with a web run id + owner "showcase" (so the replay can read its steps).
    True = the handle has a current plan (made now, or recent enough to keep); False = the
    worker should try again tomorrow."""
    from cf_coach.agent.llm import GroqLLM
    from cf_coach.agent.loop import MAX_RUN_TOKENS, run_agent, save_run
    from cf_coach.agent.request import DEFAULT_COUNT
    from cf_coach.agent.tools import ToolContext
    from cf_coach.api.common import find_user
    from cf_coach.api.item_actions import running_contests_cached
    from cf_coach.api.sync_job import sync_steps
    from cf_coach.db.session import get_engine

    with Session(get_engine()) as session:
        current = session.scalar(showcase_query(handle))
        if is_recent(current.created_at if current else None, datetime.now(timezone.utc)):
            log.info("showcase %s: made %s, kept", handle, current.created_at)
            return True
        # Visitors' runs come first: no showcase run when the site can't afford one; the
        # old plan stays, and the worker tries again tomorrow (#105 minor, #119).
        if not budget.site_has_room(budget.tokens_used_today(session, datetime.now(timezone.utc))):
            log.warning("showcase %s: not enough of today's budget left, kept", handle)
            return False
    sync_steps(handle)
    with Session(get_engine()) as session:
        user = find_user(session, handle)
        if user is None:
            log.error("showcase %s: not synced", handle)
            return False
        ctx = ToolContext(user.handle, session, datetime.now(timezone.utc),
                          running_contests=running_contests_cached(r),
                          plan_store=ShowcasePlanStore(session), count=DEFAULT_COUNT)
        result = run_agent(GroqLLM(), ctx, "plan my week", max_tokens=MAX_RUN_TOKENS)
        save_run(session, user.handle, result, web_run_id="r_" + secrets.token_urlsafe(12),
                 owner=SHOWCASE_OWNER, kind="plan")
        log.info("showcase %s: %s, plan %s, %d tokens", user.handle, result.outcome,
                 result.plan_id, result.input_tokens + result.output_tokens)
        return result.plan_id is not None


# ---------- reading ----------

def showcase_query(handle: str):
    return (select(Plan).where(func.lower(Plan.handle) == handle.lower(),
                               Plan.status == SHOWCASE)
            .order_by(Plan.id.desc()).limit(1))


def load_showcase(session: Session, handle: str) -> tuple[Plan, AgentRun] | None:
    """The handle's current showcase plan and the run that made it. (Tests replace this.)"""
    plan = session.scalar(showcase_query(handle))
    if plan is None:
        return None
    run = session.scalar(select(AgentRun).where(AgentRun.plan_id == plan.id,
                                                AgentRun.owner == SHOWCASE_OWNER))
    return (plan, run) if run is not None and run.web_run_id else None


def showcase_out(session, plan: Plan, run: AgentRun) -> ShowcaseOut:
    return ShowcaseOut(handle=plan.handle, plan=plans_out(session, [plan])[0],
                       run_id=run.web_run_id, recorded_at=run.created_at,
                       steps=run.llm_calls or 0,
                       tokens=run.input_tokens + run.output_tokens,
                       latency_ms=run.latency_ms)


@router.get("", responses=ERRORS)
def get_showcases(session: DbSession) -> ShowcasesOut:
    found = [load_showcase(session, h) for h in showcase_handles()]
    return ShowcasesOut(showcases=[showcase_out(session, *f) for f in found if f])


@router.get("/{handle}", responses=ERRORS)
def get_showcase(handle: Handle, session: DbSession) -> ShowcaseOut:
    found = load_showcase(session, handle)
    if found is None:
        raise ApiError(404, "not_found", f"no showcase plan for {handle}")
    return showcase_out(session, *found)


@router.post("/{handle}/copy", responses=AUTH_ERRORS)
def copy_showcase(handle: Handle, session: DbSession, r: RedisConn, me: OptionalAccount,
                  response: Response, guest_id: GuestCookie = None) -> PlanOut:
    """Put a copy of the stored plan in the guest's own slot (replacing what was there),
    so swap / easier / harder change the copy. The stored showcase plan never changes.
    Accounts plan only for their own handle (#63), so they can't."""
    if me is not None:
        raise ApiError(422, "validation", "sign out to try a showcase plan's buttons")
    found = load_showcase(session, handle)
    parsed = read_plan(found[0].constraints, found[0].items) if found else None
    if parsed is None:
        raise ApiError(404, "not_found", f"no showcase plan for {handle}")
    if not guest.valid_guest_id(guest_id):
        guest_id = guest.new_guest_id()
    guest.RedisPlanStore(r, guest_id, from_showcase=True).save(found[0].handle, *parsed)
    guest.set_guest_cookie(response, guest_id)
    return guest_plan_out(session, guest.load_guest_plan(r, guest_id))

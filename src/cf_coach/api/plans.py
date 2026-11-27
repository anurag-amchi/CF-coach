"""/api/plans routes (slice 5): the current plan and the saved plans, read from Postgres
(an account's) or Redis (a guest's, slice 4c: api/guest.py), and the 0-token
swap / easier / harder buttons (slice 7: api/item_actions.py).

Same split as users.py: pure functions (read_plan, plan_out) build the response from plain
rows and are unit-tested; the routes only do the DB reads. The plans table is keyed by CF
handle, so an account sees the plans of the handle it set with PATCH /api/me.

Try it:  uv run python -m cf_coach.api.app   then (signed in) open
         http://127.0.0.1:8000/api/plans/current
Design reasons: docs/decisions.md #61.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cf_coach.agent.tools import SavedConstraints, SavedItem, plan_summary
from cf_coach.analytics.selection import (
    ProblemRow, Profile, build_profile, load_problems, load_solved,
)
from cf_coach.api import item_actions
from cf_coach.api.auth import AUTH_ERRORS, CurrentAccount, OptionalAccount, SignedIn
from cf_coach.api.common import ApiError, DbSession, RedisConn
from cf_coach.api.contract import ItemActionIn, PlanItemOut, PlanOut, PlansOut
from cf_coach.api.guest import GuestCookie, GuestPlan, load_guest_plan, save_guest_items
from cf_coach.db.models import Plan, Problem

log = logging.getLogger("cf_coach.api")
router = APIRouter(prefix="/api/plans", tags=["plans"])

MAX_PLANS_SHOWN = 20           # GET /api/plans: the newest 20


def problem_url(contest_id: int, idx: str) -> str:
    return f"https://codeforces.com/problemset/problem/{contest_id}/{idx}"


def read_plan(constraints: dict, items: list) -> tuple[SavedConstraints, list[SavedItem]] | None:
    """The stored JSON as the models save_plan wrote it, or None for a plan saved before
    items had id / rating / gap / facts (decisions #35, #40): those can't be shown."""
    try:
        return (SavedConstraints.model_validate(constraints),
                [SavedItem.model_validate(i) for i in items])
    except ValidationError:
        return None


def plan_out(plan_id: int | str, handle: str, created_at, constraints: SavedConstraints,
             items: list[SavedItem], names: dict[tuple[int, str], str],
             solved: set[tuple[int, str]], expires_at: datetime | None = None) -> PlanOut:
    """One plan for the page. `solved` comes from the latest sync, so a problem
    solved after the plan was made shows as done without changing the stored plan.
    expires_at set = a guest plan (saved=False), gone from Redis at that time."""
    return PlanOut(
        id=str(plan_id), handle=handle, created_at=created_at,
        difficulty=constraints.difficulty, hours=constraints.hours,
        avoid_tags=constraints.avoid_tags,
        summary=plan_summary(constraints, items),
        items=[PlanItemOut(
            id=i.id,
            # every saved item came from the problems table; the id is only a fallback
            name=names.get((i.contest_id, i.idx), i.id),
            url=problem_url(i.contest_id, i.idx),
            tag=i.tag, rating=i.rating, gap=i.gap, facts=i.facts, reason=i.reason,
            solved=(i.contest_id, i.idx) in solved,
        ) for i in items],          # stored easiest first (#36): keep that order
        saved=expires_at is None, expires_at=expires_at)


# ---------- DB reads (the tests replace these three) ----------

def load_plans(session: Session, handle: str, active_only: bool, limit: int) -> list[Plan]:
    query = select(Plan).where(func.lower(Plan.handle) == handle.lower())
    if active_only:
        query = query.where(Plan.status == "active")
    return list(session.scalars(query.order_by(Plan.id.desc()).limit(limit)))


def load_names(session: Session, keys: set[tuple[int, str]]) -> dict[tuple[int, str], str]:
    """Problem names for these (contest_id, idx) keys, in one query."""
    if not keys:
        return {}
    rows = session.execute(select(Problem.contest_id, Problem.idx, Problem.name)
                           .where(Problem.contest_id.in_({c for c, _ in keys})))
    return {(c, i): name for c, i, name in rows if (c, i) in keys}


def plans_out(session: Session, rows: list[Plan]) -> list[PlanOut]:
    """Rows -> PlanOut, skipping (and logging) plans in the old format."""
    readable = []
    for row in rows:
        parsed = read_plan(row.constraints, row.items)
        if parsed is None:
            log.info("plan %s is in the old format; not shown", row.id)
        else:
            readable.append((row, *parsed))
    if not readable:
        return []
    keys = {(i.contest_id, i.idx) for _, _, items in readable for i in items}
    names = load_names(session, keys)
    solved = load_solved(session, readable[0][0].handle)   # one handle per request
    return [plan_out(row.id, row.handle, row.created_at, c, items, names, solved)
            for row, c, items in readable]


def guest_plan_out(session: Session, plan: GuestPlan) -> PlanOut | None:
    """A guest's Redis plan -> PlanOut, with names and solved from Postgres like any plan.
    None if it can't be read (it was written by this code, so that would be a bug: logged)."""
    parsed = read_plan(plan.constraints, plan.items)
    if parsed is None:
        log.error("guest plan %s is unreadable", plan.id)
        return None
    constraints, items = parsed
    names = load_names(session, {(i.contest_id, i.idx) for i in items})
    return plan_out(plan.id, plan.handle, plan.created_at, constraints, items, names,
                    load_solved(session, plan.handle), expires_at=plan.expires_at)


def account_handle(me: SignedIn) -> str:
    if me.account.handle is None:
        raise ApiError(404, "not_found", "set your Codeforces handle first")
    return me.account.handle


# ---------- routes ----------

@router.get("/current", responses=AUTH_ERRORS)
def get_current_plan(session: DbSession, r: RedisConn, me: OptionalAccount,
                     guest_id: GuestCookie = None) -> PlanOut:
    if me is None:
        # a guest: the plan lives in Redis under the guest cookie (4c)
        plan = load_guest_plan(r, guest_id)
        out = guest_plan_out(session, plan) if plan else None
        if out is None:
            raise ApiError(404, "not_found", "no plan yet: make one first")
        return out
    # signed in: the account's plan only, even if a guest cookie is still there
    # (4c-3 claims that guest plan into Postgres at sign-in)
    plans = plans_out(session, load_plans(session, account_handle(me), active_only=True, limit=1))
    if not plans:
        raise ApiError(404, "not_found", "no plan yet: make one first")
    return plans[0]


@router.get("", responses=AUTH_ERRORS)
def get_plans(session: DbSession, me: CurrentAccount) -> PlansOut:
    # Newest first: the active plan, then the ones it replaced.
    rows = load_plans(session, account_handle(me), active_only=False, limit=MAX_PLANS_SHOWN)
    return PlansOut(plans=plans_out(session, rows))


# ---------- the 0-token buttons (slice 7) ----------

@dataclass
class ActionData:
    problems: list[ProblemRow]
    solved: set[tuple[int, str]]
    running: set[int]
    profile: Profile


def load_action_data(session: Session, r, handle: str) -> ActionData:
    """What pick_replacement needs: the same inputs find_problems uses. (Tests replace it.)"""
    from cf_coach.sync.cf_client import CFError
    try:
        running = item_actions.running_contests_cached(r)
    except CFError:
        # without the list we can't keep running contests out (the guardrail), so refuse
        raise ApiError(502, "cf_unavailable", "Codeforces isn't answering; try again in a minute")
    return ActionData(load_problems(session), load_solved(session, handle), running,
                      build_profile(session, handle, datetime.now(timezone.utc)))


def changed_items(session: Session, r, handle: str, constraints: SavedConstraints,
                  items: list[SavedItem], item_id: str, action) -> list[SavedItem]:
    d = load_action_data(session, r, handle)
    try:
        return item_actions.apply_action(items, item_id.strip().upper(), action, d.problems,
                                         d.solved, d.running, constraints, d.profile)
    except KeyError:
        raise ApiError(404, "not_found", f"{item_id} isn't in your current plan")
    except item_actions.NoReplacement as e:
        raise ApiError(404, "not_found", str(e))


@router.post("/current/items/{item_id}", responses=AUTH_ERRORS)
def post_item_action(item_id: str, body: ItemActionIn, session: DbSession, r: RedisConn,
                     me: OptionalAccount, guest_id: GuestCookie = None) -> PlanOut:
    """Swap one problem, or make it easier or harder: code only, no LLM, 0 tokens.
    The plan keeps its id; the changed item gets a reason written by code."""
    if me is None:
        plan = load_guest_plan(r, guest_id)
        parsed = read_plan(plan.constraints, plan.items) if plan else None
        if parsed is None:
            raise ApiError(404, "not_found", "no plan yet: make one first")
        new = changed_items(session, r, plan.handle, *parsed, item_id, body.action)
        if not save_guest_items(r, guest_id, new):
            raise ApiError(404, "not_found", "your guest plan has expired; make a new one")
        return guest_plan_out(session, load_guest_plan(r, guest_id))
    rows = load_plans(session, account_handle(me), active_only=True, limit=1)
    parsed = read_plan(rows[0].constraints, rows[0].items) if rows else None
    if parsed is None:
        raise ApiError(404, "not_found", "no plan yet: make one first")
    row = rows[0]
    new = changed_items(session, r, row.handle, *parsed, item_id, body.action)
    # Updated in place: the plan keeps its id (the page and agent_runs point at it). A new
    # list is assigned, so SQLAlchemy sees the JSON column change and writes it.
    row.items = [i.model_dump() for i in new]
    session.commit()
    return plans_out(session, [row])[0]

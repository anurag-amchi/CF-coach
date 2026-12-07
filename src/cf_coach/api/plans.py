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

from fastapi import APIRouter, Request, Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cf_coach.agent.tools import SavedConstraints, SavedItem, plan_summary
from cf_coach.analytics.selection import (
    ProblemRow, Profile, build_profile, load_problems, load_solved,
)
from cf_coach.api import item_actions
from cf_coach.api.auth import AUTH_ERRORS, CurrentAccount, OptionalAccount, SignedIn
from cf_coach.api import guest
from cf_coach.api.common import ApiError, DbSession, RedisConn, synced_user
from cf_coach.api.contract import CodePlanIn, ItemActionIn, PlanItemOut, PlanOut, PlansOut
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
        saved=expires_at is None, expires_at=expires_at, made_by=constraints.made_by)


# ---------- DB reads (the tests replace these three) ----------

SHOWCASE_STATUSES = ("showcase", "showcase_old")   # api/showcase.py (#90): never an account's


def plans_query(handle: str, active_only: bool):
    """A handle's plans, newest first. Showcase rows share the handle (anyone can link
    `tourist`) but never show up as an account's plan or history."""
    query = (select(Plan).where(func.lower(Plan.handle) == handle.lower())
             .where(Plan.status.not_in(SHOWCASE_STATUSES)))
    if active_only:
        query = query.where(Plan.status == "active")
    return query.order_by(Plan.id.desc())


def load_plans(session: Session, handle: str, active_only: bool, limit: int) -> list[Plan]:
    return list(session.scalars(plans_query(handle, active_only).limit(limit)))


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


# ---------- the code-only plan (#89): when the AI can't run ----------

CODE_PLANS_PER_IP = 10      # a guest's code plans per IP per UTC day: 0 tokens, but up to
                            # 15 problemset searches each, so not unlimited


def code_plan_for(session, r, handle: str, body: CodePlanIn, store) -> int | str | None:
    """Build and save the plan (agent/code_plan.py). Tests replace this (it needs Postgres).
    `store` None = the account's plans table; a RedisPlanStore = the guest's slot."""
    from cf_coach.agent.code_plan import make_code_plan
    from cf_coach.agent.request import DEFAULT_COUNT
    from cf_coach.agent.schemas import PlanConstraints
    from cf_coach.agent.tools import ToolContext

    ctx = ToolContext(
        handle, session, datetime.now(timezone.utc),
        running_contests=item_actions.running_contests_cached(r), plan_store=store,
        user_constraints=PlanConstraints(hours=body.hours, avoid_tags=body.avoid_tags),
        difficulty=body.difficulty,
        count=DEFAULT_COUNT if body.hours is None else None)   # as plan_limits does
    return make_code_plan(ctx)


def refuse_while_running(r, owner: str) -> None:
    """409 while this person's AI run still holds its lock: the page may have lost the
    stream, but the worker can still save that run's plan, and the two would overwrite each
    other (#105 minor). The lock is gone within seconds of the run's end."""
    from cf_coach.api.run_job import lock_key   # run_job imports this module
    if r.get(lock_key(owner)) is not None:
        raise ApiError(409, "run_in_progress",
                       "your AI run is still going; wait a moment for it to finish")


@router.post("/code", status_code=201, responses=AUTH_ERRORS)
def post_code_plan(body: CodePlanIn, session: DbSession, r: RedisConn, me: OptionalAccount,
                   request: Request, response: Response,
                   guest_id: GuestCookie = None) -> PlanOut:
    """A plan made by code alone: the page asks for it when POST /api/runs is refused for
    budget reasons or the AI run fails. 0 tokens, so no budget check, and a guest's free
    AI plan isn't used up (it has its own, bigger cap)."""
    if me is not None:
        own = account_handle(me)
        if body.handle.lower() != own.lower():
            raise ApiError(422, "validation", f"you can only plan for your own handle ({own})")
        refuse_while_running(r, me.account.uid)
        handle = synced_user(session, own).handle
        plan_id = code_plan_for(session, r, handle, body, None)
        if plan_id is None:
            raise ApiError(404, "not_found", "not enough problems in your band for a week")
        return plans_out(session, [session.get(Plan, plan_id)])[0]

    handle = synced_user(session, body.handle).handle          # 404 if never synced
    if guest.valid_guest_id(guest_id):
        refuse_while_running(r, guest.guest_owner(guest_id))   # before the cap is counted
    else:
        guest_id = guest.new_guest_id()
    now = datetime.now(timezone.utc)
    ip = guest.client_ip(request.client.host if request.client else None,
                         request.headers.get("x-forwarded-for"), guest.trusted_proxy_hops())
    retry_after = guest.take_daily_slot(r, guest.code_ip_key(ip, now), CODE_PLANS_PER_IP, now)
    if retry_after is not None:
        raise ApiError(429, "guest_limit", "that's enough plans for today; sign in for more",
                       retry_after_s=retry_after)
    plan_id = code_plan_for(session, r, handle, body, guest.RedisPlanStore(r, guest_id))
    if plan_id is None:
        raise ApiError(404, "not_found", "not enough problems in your band for a week")
    guest.set_guest_cookie(response, guest_id)
    return guest_plan_out(session, load_guest_plan(r, guest_id))

"""/api/users/{handle}/... routes (slice 3): sync, sync status, profile, progress.

Same split as the tools: a pure *_out() function builds the response from plain rows
(unit-tested), and the route does only the DB read. Handles are case-insensitive.

Try it:  uv run python -m cf_coach.api.app   then open
         http://127.0.0.1:8000/api/users/TitanCoder1258/profile
         http://127.0.0.1:8000/api/users/TitanCoder1258/progress?since=2026-10-01
Design reasons: docs/decisions.md #58, #59.
"""

import json
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from statistics import median

import redis
from fastapi import APIRouter

from cf_coach.agent.tools import (
    first_solves_since, problem_id, skill_changes, topic_tags, untried_tag_counts,
)
from cf_coach.analytics.attempts import SubmissionRow, build_attempts, load_rows
from cf_coach.analytics.elo import tag_skills
from cf_coach.analytics.insights import build_insights
from cf_coach.analytics.selection import (
    IGNORED_TAGS, is_special, load_problems, load_solved, measured_floor, round_skill,
)
from cf_coach.analytics.signals import TagSignals, contest_solve_times, tag_signals, upsolve_backlog
from cf_coach.analytics.tag_profile import DEFAULT_START_RATING
from cf_coach.api.common import ERRORS, ApiError, DbSession, Handle, RedisConn, synced_user
from cf_coach.api.contract import (
    InsightOut, ProfileOut, ProgressOut, SolvedOut, SuggestionOut, SyncStatusOut, TagChangeOut,
    TagOut,
)
from cf_coach import worker
from cf_coach.api.sync_job import is_fresh, start_sync, sync_status

router = APIRouter(prefix="/api/users", tags=["users"])

PROGRESS_DAYS = 7              # no ?since= -> the last week (plans are weekly)
MAX_SOLVED_SHOWN = 50          # solved_total still counts them all


# ---------- sync ----------

@router.post("/{handle}/sync", status_code=202, responses=ERRORS)
def post_sync(handle: Handle, session: DbSession, r: RedisConn) -> SyncStatusOut:
    # 202 Accepted: "started, not finished". The browser then polls GET .../sync.
    # Calling it again while a sync runs starts nothing and just returns the status, and
    # so does a handle synced in the last 10 minutes (is_fresh, #84).
    if not is_fresh(session, r, handle, datetime.now(timezone.utc)) and start_sync(r, handle):
        worker.enqueue(r, "sync", handle=handle)    # the worker process runs it (#68)
    return sync_status(session, r, handle)


@router.get("/{handle}/sync", responses=ERRORS)
def get_sync(handle: Handle, session: DbSession, r: RedisConn) -> SyncStatusOut:
    return sync_status(session, r, handle)


# ---------- profile ----------


def profile_out(handle: str, rating: int | None, synced_at: datetime,
                rows: list[SubmissionRow], now: datetime,
                never_tried: dict[str, int] | None = None) -> ProfileOut:
    """The profile page's numbers, from one user's submissions (joined with problems).

    Computed from the rows on each request, like find_problems does, so the page shows
    the same skills the plan's facts lines use. `never_tried` = tag -> unsolved problems at
    the user's level, for tags they never attempted (needs the problemset: the route
    works it out).
    """
    start = rating if rating is not None else DEFAULT_START_RATING   # unrated -> 1400
    attempts = build_attempts(rows, now)
    skills = tag_skills(attempts, start)
    signals = tag_signals(rows, now)

    # The same backlog get_upsolve_backlog shows the agent: special rounds left out (#57)
    backlog = [b for b in upsolve_backlog(rows) if not is_special(b.tags)]
    backlog_by_tag: dict[str, int] = {}
    for b in backlog:
        for tag in b.tags:
            backlog_by_tag[tag] = backlog_by_tag.get(tag, 0) + 1

    tags = []
    for tag, elo in sorted(skills.items(), key=lambda kv: (kv[1].skill, kv[0])):  # weakest first
        if tag in IGNORED_TAGS:
            continue
        s = signals.get(tag, TagSignals())
        avg_wrong = s.avg_wrong_before_ac
        tags.append(TagOut(
            tag=tag, skill=round(elo.skill), level=round_skill(elo.skill),
            attempts=elo.attempts, solved=s.solved, abandon_rate=round(s.abandon_rate, 2),
            avg_wrong_before_ac=None if avg_wrong is None else round(avg_wrong, 2),
            backlog=backlog_by_tag.get(tag, 0)))

    minutes = [m for _, m in contest_solve_times(rows)]
    last_ac = max((r.created_at for r in rows if r.verdict == "OK"), default=None)
    cards = build_insights(tags, rating, backlog, last_ac, never_tried or {}, len(attempts), now)
    return ProfileOut(
        handle=handle, rating=rating, synced_at=synced_at,
        solved_total=len({(r.contest_id, r.idx) for r in rows if r.verdict == "OK"}),
        backlog_total=len(backlog),
        median_solve_minutes=round(median(minutes), 1) if minutes else None,
        tags=tags,
        insights=[InsightOut(kind=c.kind, tag=c.tag, text=c.text, facts=c.facts) for c in cards],
        measured_floor=measured_floor(len(attempts)),
        last_solved_on=None if last_ac is None else last_ac.date())


NEVER_TRIED_TTL_S = 24 * 3600     # the problemset changes once a day (worker refresh, #69)


def never_tried_key(handle: str, synced_at: datetime) -> str:
    """One cache entry per handle per sync: a new sync can change what's tried or solved."""
    return f"profile:never_tried:{handle.lower()}:{int(synced_at.timestamp())}"


def cached_json(r, key: str, compute: Callable[[], dict]) -> dict:
    """compute() once, then read it back from Redis. Redis down -> just compute: the card
    is a nice-to-have and must never break the profile."""
    try:
        raw = r.get(key)
        if raw is not None:
            return json.loads(raw)
    except redis.RedisError:
        return compute()
    value = compute()
    try:
        r.set(key, json.dumps(value), ex=NEVER_TRIED_TTL_S)
    except redis.RedisError:
        pass
    return value


@router.get("/{handle}/profile", responses=ERRORS)
def get_profile(handle: Handle, session: DbSession, r: RedisConn) -> ProfileOut:
    # A plain `def`, not `async def`: SQLAlchemy's session blocks while it waits for
    # Postgres, so FastAPI runs this in a worker thread and the server stays free.
    user = synced_user(session, handle)
    rows = load_rows(session, user.handle)
    now = datetime.now(timezone.utc)
    start = user.rating if user.rating is not None else DEFAULT_START_RATING

    def never_tried() -> dict:
        # "tried" = the tags that have a skill, as in the starter week (#56): CE / SKIPPED-
        # only submissions don't count. Reading the 11.5k-row problemset is ~350 ms, so the
        # result is cached per sync.
        tried = set(tag_skills(build_attempts(rows, now), start))
        return untried_tag_counts(load_problems(session), load_solved(session, user.handle),
                                  tried, start)

    counts = cached_json(r, never_tried_key(user.handle, user.synced_at), never_tried)
    return profile_out(user.handle, user.rating, user.synced_at, rows, now, counts)


# ---------- suggested week ----------

def suggestion_out(quota: dict[str, int], gaps: dict[str, list[int]], new: list[str],
                   results: list[str]) -> SuggestionOut | None:
    """What pick_week chose, as the profile's suggestion. Pure (unit-tested).

    quota / gaps / new = ctx.tag_quota / tag_gaps / week_new after pick_week; `results` =
    its find_problems replies (JSON). Tags come easiest level first; the band is the
    ratings of the problems at the levels the week actually uses. None = no week rules
    (pick_week couldn't fill a week, so a plan run would let the model plan freely).
    """
    if not quota:
        return None
    ratings = [p["rating"] for content in results for p in json.loads(content)["problems"]
               if p["gap"] in gaps.get(p["matched_tag"], ())]
    if not ratings:
        return None
    tags = sorted(quota, key=lambda t: min(gaps.get(t, [0])))   # stable: ties keep pick order
    return SuggestionOut(tags=tags, new_tags=[t for t in tags if t in new],
                         low=min(ratings), high=max(ratings))


def week_suggestion(session, r, handle: str, now: datetime) -> SuggestionOut | None:
    """Run the week pick a plain "plan my week" run would make: the profile call, then
    pick_week with the same defaults (5 problems, normal). Code only, 0 LLM calls.
    Running contests come from the 5-minute Redis cache, so a profile view rarely waits
    for Codeforces. Tests replace this function (it needs Postgres)."""
    from cf_coach.agent.loop import pick_week, run_tool
    from cf_coach.agent.request import DEFAULT_COUNT
    from cf_coach.agent.tools import TOOL_FUNCTIONS, ToolContext
    from cf_coach.api.item_actions import running_contests_cached

    ctx = ToolContext(handle, session, now, running_contests=running_contests_cached(r),
                      count=DEFAULT_COUNT)
    profile_json = run_tool("get_tag_profile", "{}", ctx, TOOL_FUNCTIONS)
    _, results = pick_week(ctx, profile_json, TOOL_FUNCTIONS)
    return suggestion_out(ctx.tag_quota, ctx.tag_gaps, ctx.week_new, results)


@router.get("/{handle}/suggestion", responses=ERRORS)
def get_suggestion(handle: Handle, session: DbSession, r: RedisConn) -> SuggestionOut:
    user = synced_user(session, handle)
    suggestion = week_suggestion(session, r, user.handle, datetime.now(timezone.utc))
    if suggestion is None:
        raise ApiError(404, "not_found", "not enough problems to suggest a week")
    return suggestion


# ---------- progress ----------

def progress_out(rows: list[SubmissionRow], since: date, now: datetime,
                 start: int) -> ProgressOut:
    """Problems first solved on or after `since` (newest first) and how each tag's skill
    moved since then. The same helpers as the get_progress_since tool, so the page and
    the agent agree; only the list length (50, not 30) and the API models differ."""
    since_dt = datetime.combine(since, time(), tzinfo=timezone.utc)   # midnight UTC
    solves = first_solves_since(rows, since_dt)
    return ProgressOut(
        since=since,
        solved_total=len(solves),
        solved=[SolvedOut(id=problem_id(r.contest_id, r.idx), rating=r.rating,
                          tags=topic_tags(r.tags), solved_on=r.created_at.date())
                for r in solves[:MAX_SOLVED_SHOWN]],
        # the tool returns its own TagChangeOut class; copy the fields into the API's
        skill_changes=[TagChangeOut(**c.model_dump())
                       for c in skill_changes(rows, since_dt, now, start)],
    )


@router.get("/{handle}/progress", responses=ERRORS)
def get_progress(handle: Handle, session: DbSession, since: date | None = None) -> ProgressOut:
    # ?since=2026-10-01 -> FastAPI turns the text into a `date`; "2026-13-01" is a 422
    now = datetime.now(timezone.utc)
    since = since or now.date() - timedelta(days=PROGRESS_DAYS)
    if since > now.date():
        raise ApiError(422, "validation", f"since: {since} is in the future")
    user = synced_user(session, handle)
    start = user.rating if user.rating is not None else DEFAULT_START_RATING
    return progress_out(load_rows(session, user.handle), since, now, start)

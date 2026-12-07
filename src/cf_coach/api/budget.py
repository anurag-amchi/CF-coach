"""The daily token budget and the question chips (slice 9c, decision #73).

    GET /api/budget     -> {day, used_tokens, cap_tokens, guest_plans_left}
    GET /api/questions  -> {questions: [...]}   the plan page's one-tap questions

The budget is shared by everyone: Groq's free tier allows 200k tokens a day on our one
API key, whoever spends them. The site's cap is 150k, which leaves ~50k for CLI runs,
evals and testing on the same key, so Groq's own 429 never comes first. Slice 10 will
refuse new runs once it is spent; this slice only reports it.

"Used today" is a SUM over today's agent_runs rows (UTC day): every run is logged there,
web, CLI and evals alike, which is exactly what Groq counts.

Slice 10 (#74) enforces it before a run starts (check_run_budget), in three layers:
  the site    150k a day in total                         -> 503 budget_exhausted
  guests      all guests together, 30% of it (45k)        -> 503 budget_exhausted
  an account  40k a day each                              -> 429 rate_limited
A run is refused once less than RUN_RESERVE (a typical run) is left, so a started run
rarely pushes a total past its cap; the per-run ceiling (loop.MAX_RUN_TOKENS, 20k)
bounds the rest.
"""

import os
from datetime import datetime, time, timezone

from fastapi import APIRouter, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cf_coach.api import guest
from cf_coach.api.auth import AUTH_ERRORS, OptionalAccount
from cf_coach.api.common import ApiError, DbSession, RedisConn
from cf_coach.api.contract import BudgetOut, QuestionsOut
from cf_coach.db.models import AgentRun

router = APIRouter(prefix="/api", tags=["budget"])

DEFAULT_DAILY_CAP = 150_000
GUEST_SHARE = 0.30            # of the daily cap, for all guests together (#74)
ACCOUNT_DAILY_TOKENS = 40_000
RUN_RESERVE = 10_000          # what a run usually costs: refuse when less than this is left

# Answerable from the read-only tools (profile, backlog, problems, progress); a question
# run gets only those (loop.READ_ONLY_TOOLS).
QUESTIONS = [
    "Which of my tags is weakest, and why?",
    "Which tags do I give up on most often?",
    "Which problems in my upsolve backlog should I do first?",
    "What did I solve in the last 30 days, and what improved?",
    "Which tag should I practise to reach the next rating level?",
]


def daily_cap() -> int:
    """DAILY_TOKEN_CAP in the environment overrides the default (a paid Groq tier, say)."""
    return int(os.environ.get("DAILY_TOKEN_CAP", DEFAULT_DAILY_CAP))


def start_of_day(now: datetime) -> datetime:
    return datetime.combine(now.date(), time.min, tzinfo=timezone.utc)


def tokens_used_today(session: Session, now: datetime, owner: str | None = None,
                      guests: bool = False) -> int:
    """Input + output tokens of the runs since UTC midnight (uses ix_agent_runs_created_at):
    every run, one owner's (an account uid), or all guests' (owner "g:...")."""
    query = (select(func.coalesce(func.sum(AgentRun.input_tokens + AgentRun.output_tokens), 0))
             .where(AgentRun.created_at >= start_of_day(now)))
    if owner is not None:
        query = query.where(AgentRun.owner == owner)
    if guests:
        query = query.where(AgentRun.owner.startswith("g:"))
    return int(session.scalar(query))


def guest_cap() -> int:
    return int(daily_cap() * GUEST_SHARE)


def site_has_room(used_today: int) -> bool:
    """Can the site afford one more run today? (Used by the weekly showcase job too.)"""
    return used_today + RUN_RESERVE <= daily_cap()


def check_run_budget(session: Session, owner: str, is_guest: bool, now: datetime) -> None:
    """Raise ApiError if this run would start without enough budget left (#74).
    Cheapest message first: the user's own limit, then guests', then the site's."""
    wait = guest.seconds_to_midnight(now)
    if not is_guest and tokens_used_today(session, now, owner=owner) + RUN_RESERVE > ACCOUNT_DAILY_TOKENS:
        raise ApiError(429, "rate_limited",
                       "you've used today's share of the coach; it resets at 05:30 IST",
                       retry_after_s=wait)
    if is_guest and tokens_used_today(session, now, guests=True) + RUN_RESERVE > guest_cap():
        raise ApiError(503, "budget_exhausted",
                       "today's guest plans are used up; sign in to make one", retry_after_s=wait)
    if not site_has_room(tokens_used_today(session, now)):
        raise ApiError(503, "budget_exhausted",
                       "the coach has used today's budget; it resets at 05:30 IST",
                       retry_after_s=wait)


def guest_plans_left(r, ip: str, now: datetime) -> int:
    used = int(r.get(guest.ip_key(ip, now)) or 0)
    return max(0, guest.GUEST_PLANS_PER_DAY - used)


@router.get("/budget", responses=AUTH_ERRORS)
def get_budget(session: DbSession, r: RedisConn, me: OptionalAccount,
               request: Request) -> BudgetOut:
    now = datetime.now(timezone.utc)
    left = None
    mine = None
    if me is not None:  # an account: its own share left (the page greys out AI buttons at 0)
        mine = max(0, ACCOUNT_DAILY_TOKENS - tokens_used_today(session, now, owner=me.account.uid))
    if me is None:      # a guest: how many plans this IP may still start today
        ip = guest.client_ip(request.client.host if request.client else None,
                             request.headers.get("x-forwarded-for"), guest.trusted_proxy_hops())
        left = guest_plans_left(r, ip, now)
        if tokens_used_today(session, now, guests=True) + RUN_RESERVE > guest_cap():
            left = 0                    # this IP has a plan left, but guests' share is spent
    return BudgetOut(day=now.date(), used_tokens=tokens_used_today(session, now),
                     cap_tokens=daily_cap(), guest_plans_left=left, my_tokens_left=mine)


@router.get("/questions")
def get_questions() -> QuestionsOut:
    return QuestionsOut(questions=QUESTIONS)

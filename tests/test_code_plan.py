"""The code-only plan (agent/code_plan.py): the fallback when the AI can't run (#84).
The real pick_week, find_problems and save_plan run on an in-memory problemset; only the
profile tool (Postgres) is faked."""

from datetime import datetime, timezone

from cf_coach.agent.code_plan import code_reason, make_code_plan
from cf_coach.agent.schemas import PlanConstraints, TagProfileOut, TagSkillOut
from cf_coach.agent.tools import TOOL_FUNCTIONS, MemoryPlanStore, ToolContext
from cf_coach.analytics.selection import ProblemRow, Profile

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
TAGS = [("geometry", 7), ("strings", 32), ("trees", 6), ("dp", 26)]     # weakest first


def problemset(tags=tuple(t for t, _ in TAGS), ratings=(1400, 1500, 1600)):
    """2 problems per tag per rating, each with one tag."""
    rows, cid = [], 2000
    for tag in tags:
        for rating in ratings:
            for idx in "AB":
                rows.append(ProblemRow(cid, idx, f"{tag} {rating}", rating, (tag,)))
            cid += 1
    return rows


def fake_profile(ctx, args):
    return TagProfileOut(rating=1400, tags=[
        TagSkillOut(tag=t, skill=1400, attempts=a, abandon_rate=0.0) for t, a in TAGS])


def ctx_for(problems, count=5, hours=None, avoid=()):
    store = MemoryPlanStore()
    ctx = ToolContext("me", session=None, now=NOW, running_contests=set(), count=count,
                      user_constraints=PlanConstraints(hours=hours, avoid_tags=list(avoid)),
                      plan_store=store)
    ctx._problems, ctx._solved = problems, set()
    ctx._profile = Profile(1400, {t: 1400.0 for t, _ in TAGS}, newest_contest_id=2100)
    return ctx, store


TOOLS = {**TOOL_FUNCTIONS, "get_tag_profile": fake_profile}


def test_a_code_plan_follows_the_weeks_quota_and_ladder():
    ctx, store = ctx_for(problemset())
    plan_id = make_code_plan(ctx, TOOLS)
    assert plan_id is not None
    constraints, items = store.plans[plan_id]
    assert len(items) == 5
    assert {i.tag for i in items} == set(ctx.tag_quota)
    for tag, gaps in ctx.tag_gaps.items():          # every item sits on its rung
        assert sorted(i.gap for i in items if i.tag == tag) == sorted(gaps)
    assert constraints.made_by == "code"


def test_reasons_are_unique_and_have_no_numbers():
    ctx, store = ctx_for(problemset())
    _, items = store.plans[make_code_plan(ctx, TOOLS)]
    reasons = [i.reason for i in items]
    assert len(set(reasons)) == len(reasons)        # validate_plan rejects equal ones (#40)
    assert not any(c.isdigit() for r in reasons for c in r)   # code facts carry numbers (#45)


def test_hours_set_the_size():
    ctx, store = ctx_for(problemset(), count=None, hours=2)
    _, items = store.plans[make_code_plan(ctx, TOOLS)]
    assert 1 <= len(items) < 5                     # 2 hours fit fewer than 5 problems


def test_a_week_that_cant_be_filled_saves_nothing():
    """Every tag has problems at 1400 only: no tag fills the band, so pick_week sets no
    rules (plan Review Focus 4)."""
    ctx, store = ctx_for(problemset(ratings=(1400,)))
    assert make_code_plan(ctx, TOOLS) is None
    assert store.plans == {}


def test_code_reason_words():
    assert code_reason("warm-up", "dp", set()) == "Warm-up: DP at your level."
    assert code_reason("step-up", "geometry", set()) == "Step-up: geometry, a step harder."
    assert code_reason("stretch", "trees", set()) == "Stretch: trees, the hardest rung of your week."
    taken = {"Warm-up: DP at your level."}
    assert code_reason("warm-up", "dp", taken) == "Warm-up: DP at your level, another one."

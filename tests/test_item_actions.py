"""Slice 7: swap / easier / harder on one plan item (0 tokens), pure rules + the route."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cf_coach.agent.tools import SavedConstraints, SavedItem
from cf_coach.analytics.selection import ProblemRow, Profile
from cf_coach.api import guest, item_actions, plans
from cf_coach.api.app import app
from cf_coach.api.auth import SignedIn, optional_account
from cf_coach.api.common import get_redis, get_session
from cf_coach.api.firebase import Identity
from cf_coach.db.models import Account, Plan

WHEN = datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)
PROFILE = Profile(rating=1400, skills={"dp": 1415.0}, newest_contest_id=2200)


def P(cid, idx, rating, tags=("dp",)):
    return ProblemRow(cid, idx, f"name {cid}{idx}", rating, tuple(tags))


PROBLEMS = [
    P(2100, "A", 1400), P(2050, "B", 1400), P(2000, "C", 1400),   # dp 1400, newest first
    P(1900, "A", 1300), P(2101, "A", 1500),
    P(2102, "A", 1400, ("greedy",)),            # another tag
    P(2103, "A", 1400, ("dp", "*special")),     # special round (#57)
    P(2104, "A", 1400),                         # solved
    P(2105, "A", 1400),                         # from a running contest
    P(2106, "A", 1400, ("dp", "geometry")),     # has an avoided tag
    P(800, "A", 800),
]
SOLVED = {(2104, "A")}
RUNNING = {2105}
CONSTRAINTS = SavedConstraints(hours=None, avoid_tags=["geometry"])


def item(cid, idx, rating, gap, reason="the model's why"):
    return SavedItem(id=f"{cid}{idx}", contest_id=cid, idx=idx, tag="dp", rating=rating,
                     gap=gap, facts="...", reason=reason)


PLAN = [item(2050, "B", 1400, 0), item(2101, "A", 1500, 100)]


def act(items, item_id, action):
    return item_actions.apply_action(items, item_id, action, PROBLEMS, SOLVED, RUNNING,
                                     CONSTRAINTS, PROFILE)


# ---------- pure ----------

def test_ranked_at_uses_find_problems_filters():
    got = item_actions.ranked_at(PROBLEMS, "dp", 1400, SOLVED, RUNNING, {"geometry"}, PROFILE)
    assert [(p.contest_id, p.idx) for p in got] == [(2100, "A"), (2050, "B"), (2000, "C")]


def test_swap_moves_forward_and_wraps_instead_of_bouncing():
    once = act(PLAN, "2050B", "swap")
    assert [i.id for i in once] == ["2000C", "2101A"]     # the one after 2050B
    twice = act(once, "2000C", "swap")
    assert twice[0].id == "2100A"                          # wraps round, not back to 2050B
    assert twice[0].reason.startswith("Swapped in by you")
    assert twice[1] == PLAN[1]                             # the other item is untouched


def test_easier_goes_one_level_down_and_the_plan_stays_easiest_first():
    out = act(PLAN, "2050B", "easier")
    assert [(i.id, i.rating, i.gap) for i in out] == [("1900A", 1300, -100), ("2101A", 1500, 100)]
    assert out[0].facts.startswith("dp skill 1415 (level 1400)")
    assert out[0].facts.endswith("1300 = level -100")      # facts rewritten by code


def test_harder_never_picks_a_problem_already_in_the_plan():
    with pytest.raises(item_actions.NoReplacement, match="no unsolved dp problem rated 1500"):
        act(PLAN, "2050B", "harder")                       # 2101A is the only 1500, in the plan


def test_nothing_below_800():
    with pytest.raises(item_actions.NoReplacement, match="already the easiest"):
        act([item(800, "A", 800, -600)], "800A", "easier")


def test_swap_with_no_other_problem_says_so():
    with pytest.raises(item_actions.NoReplacement, match="no other unsolved dp problem"):
        act([item(1900, "A", 1300, -100)], "1900A", "swap")


def test_an_id_not_in_the_plan_is_a_key_error():
    with pytest.raises(KeyError):
        act(PLAN, "9999Z", "swap")


class FakeRedis:
    def __init__(self):
        self.data, self.ex, self.calls = {}, {}, 0

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None, keepttl=False):
        self.data[key] = value
        if not keepttl:
            self.ex[key] = ex
        return True


def test_running_contests_are_cached_for_5_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(item_actions, "running_contest_ids", lambda: calls.append(1) or {7, 3})
    r = FakeRedis()
    assert item_actions.running_contests_cached(r) == {3, 7}
    assert item_actions.running_contests_cached(r) == {3, 7}
    assert len(calls) == 1 and r.ex[item_actions.RUNNING_KEY] == 300


# ---------- the route ----------

class FakeSession:
    commits = 0

    def commit(self):
        FakeSession.commits += 1


@pytest.fixture
def client(monkeypatch):
    seen = {"redis": FakeRedis(), "rows": []}
    FakeSession.commits = 0
    data = plans.ActionData(PROBLEMS, SOLVED, RUNNING, PROFILE)
    monkeypatch.setattr(plans, "load_action_data", lambda session, r, handle: data)
    monkeypatch.setattr(plans, "load_plans", lambda session, handle, active_only, limit: seen["rows"])
    monkeypatch.setattr(plans, "load_names", lambda session, keys: {})
    monkeypatch.setattr(plans, "load_solved", lambda session, handle: set())
    app.dependency_overrides[get_session] = lambda: FakeSession()
    app.dependency_overrides[get_redis] = lambda: seen["redis"]
    yield TestClient(app, base_url="https://testserver"), seen
    app.dependency_overrides.clear()


def account(handle="TitanCoder1258"):
    who = Identity(uid="u1", email="u1@example.com", email_verified=True,
                   provider="password", auth_time=0)
    return SignedIn(who, Account(uid="u1", email="u1@example.com", handle=handle))


def press(c, item_id, action):
    return c.post(f"/api/plans/current/items/{item_id}", json={"action": action})


def test_an_account_swaps_and_the_row_is_updated_in_place(client):
    c, seen = client
    app.dependency_overrides[optional_account] = account
    row = Plan(id=9, handle="TitanCoder1258", created_at=WHEN, status="active",
               constraints=CONSTRAINTS.model_dump(), items=[i.model_dump() for i in PLAN])
    seen["rows"] = [row]
    r = press(c, "2050b", "swap")                           # any case, like the model's ids
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "9" and [i["id"] for i in body["items"]] == ["2000C", "2101A"]
    assert row.items[0]["id"] == "2000C" and FakeSession.commits == 1


def test_a_guest_presses_harder_on_its_redis_plan(client):
    c, seen = client
    app.dependency_overrides[optional_account] = lambda: None
    gid = guest.new_guest_id()
    guest.RedisPlanStore(seen["redis"], gid, now=WHEN).save(
        "TitanCoder1258", CONSTRAINTS, [item(1900, "A", 1300, -100), item(2101, "A", 1500, 100)])
    c.cookies.set(guest.GUEST_COOKIE, gid)
    r = press(c, "1900A", "harder")
    assert r.status_code == 200
    body = r.json()
    assert body["saved"] is False and body["expires_at"].startswith("2026-11-28T18:00")
    assert [i["id"] for i in body["items"]] == ["2100A", "2101A"]
    assert seen["redis"].ex[guest.guest_plan_key(gid)] == 86400   # KEEPTTL: not reset


@pytest.mark.parametrize("item_id, action, message", [
    ("9999Z", "swap", "9999Z isn't in your current plan"),
    ("2050B", "harder", "no unsolved dp problem rated 1500 to switch to"),
])
def test_refused_presses_are_404_with_the_reason(client, item_id, action, message):
    c, seen = client
    app.dependency_overrides[optional_account] = account
    seen["rows"] = [Plan(id=9, handle="TitanCoder1258", created_at=WHEN, status="active",
                         constraints=CONSTRAINTS.model_dump(),
                         items=[i.model_dump() for i in PLAN])]
    r = press(c, item_id, action)
    assert r.status_code == 404 and r.json()["error"]["message"] == message
    assert FakeSession.commits == 0


def test_no_plan_and_a_bad_action(client):
    c, seen = client
    app.dependency_overrides[optional_account] = lambda: None
    assert press(c, "2050B", "swap").status_code == 404
    assert press(c, "2050B", "shuffle").status_code == 422

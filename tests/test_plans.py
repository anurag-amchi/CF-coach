"""GET /api/plans/current and GET /api/plans (slice 5), with the account and DB faked."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cf_coach.agent.tools import SavedConstraints, SavedItem
from cf_coach.api import guest, plans
from cf_coach.api.app import app
from cf_coach.api.auth import SignedIn, optional_account
from cf_coach.api.common import get_redis, get_session
from cf_coach.api.firebase import Identity
from cf_coach.db.models import Account, Plan

WHEN = datetime(2026, 11, 4, 18, 0, tzinfo=timezone.utc)


class FakeRedis:
    """get/set in a dict; records each key's expiry (seconds) instead of expiring it."""
    def __init__(self):
        self.data, self.ex = {}, {}

    def set(self, key, value, ex=None):
        self.data[key], self.ex[key] = value, ex
        return True

    def get(self, key):
        return self.data.get(key)


def item(cid, idx, rating, gap, tag="dp"):
    return {"id": f"{cid}{idx}", "contest_id": cid, "idx": idx, "tag": tag, "rating": rating,
            "gap": gap, "facts": f"{tag} skill 1415 (level 1400) · {rating} = level +{gap}",
            "reason": f"why {cid}{idx}"}


NEW = {"hours": 5, "avoid_tags": ["geometry"], "difficulty": "normal"}
# A plan saved on 25 Oct, before items had id / rating / gap / facts
OLD_ITEMS = [{"idx": "D", "tag": "dp", "reason": "...", "contest_id": 2242}]


def row(plan_id, items, constraints=NEW, status="active"):
    return Plan(id=plan_id, handle="TitanCoder1258", created_at=WHEN, constraints=constraints,
                items=items, status=status)


def me(handle="TitanCoder1258"):
    who = Identity(uid="u1", email="u1@example.com", email_verified=True,
                   provider="password", auth_time=0)
    return SignedIn(who, Account(uid="u1", email="u1@example.com", handle=handle))


# ---------- pure ----------

def test_read_plan_rejects_the_old_format():
    assert plans.read_plan({"hours": 3, "avoid_tags": []}, OLD_ITEMS) is None
    constraints, items = plans.read_plan(NEW, [item(2000, "B", 1400, 0)])
    assert constraints.difficulty == "normal" and items[0].gap == 0


def test_old_constraints_without_difficulty_read_as_normal():
    constraints, _ = plans.read_plan({"hours": None, "avoid_tags": []}, [item(1, "A", 800, 0)])
    assert constraints.difficulty == "normal"


def test_plan_out_adds_name_url_and_solved_and_keeps_the_order():
    c, items = plans.read_plan(NEW, [item(2000, "B", 1400, 0), item(921, "01", 1600, 200)])
    out = plans.plan_out(7, "TitanCoder1258", WHEN, c, items,
                         names={(2000, "B"): "Easy One"}, solved={(921, "01")})
    assert out.id == "7" and out.saved is True and out.expires_at is None
    assert [i.id for i in out.items] == ["2000B", "92101"]
    assert out.items[0].name == "Easy One"
    assert out.items[1].name == "92101"                 # no problems row: the id
    assert out.items[1].url == "https://codeforces.com/problemset/problem/921/01"
    assert [i.solved for i in out.items] == [False, True]
    assert out.summary.startswith("Saved 2 problems, easiest first, rated 1400-1600.")
    assert out.hours == 5 and out.avoid_tags == ["geometry"]


# ---------- routes ----------

@pytest.fixture
def client(monkeypatch):
    seen = {}

    def load_plans(session, handle, active_only, limit):
        seen.update(handle=handle, active_only=active_only, limit=limit)
        rows = seen.get("rows", [])
        return [r for r in rows if r.status == "active"][:limit] if active_only else rows[:limit]

    monkeypatch.setattr(plans, "load_plans", load_plans)
    monkeypatch.setattr(plans, "load_names", lambda session, keys: {})
    monkeypatch.setattr(plans, "load_solved", lambda session, handle: set())
    app.dependency_overrides[get_session] = lambda: None
    seen["redis"] = FakeRedis()
    app.dependency_overrides[get_redis] = lambda: seen["redis"]
    yield TestClient(app), seen
    app.dependency_overrides.clear()


def signed_in(account):
    app.dependency_overrides[optional_account] = lambda: account


def test_a_guest_has_no_plan_yet(client):
    c, _ = client
    signed_in(None)
    r = c.get("/api/plans/current")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_the_plan_list_needs_an_account(client):
    c, _ = client
    signed_in(None)
    r = c.get("/api/plans")
    assert r.status_code == 401 and r.json()["error"]["code"] == "sign_in_required"


def test_a_bad_cookie_is_401_not_the_guest_view(client):
    c, _ = client
    app.dependency_overrides.pop(optional_account, None)
    from cf_coach.api.firebase import AuthFailed, get_firebase

    class Rejects:
        def verify_session_cookie(self, cookie):
            raise AuthFailed("bad")
    app.dependency_overrides[get_firebase] = lambda: Rejects()
    c.cookies.set("cfc_session", "forged")
    r = c.get("/api/plans/current")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


def test_no_handle_set_says_so(client):
    c, _ = client
    signed_in(me(handle=None))
    r = c.get("/api/plans/current")
    assert r.status_code == 404
    assert r.json()["error"]["message"] == "set your Codeforces handle first"


def test_current_is_the_active_plan(client):
    c, seen = client
    signed_in(me())
    seen["rows"] = [row(9, [item(2000, "B", 1400, 0)])]
    r = c.get("/api/plans/current")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "9" and body["items"][0]["facts"].startswith("dp skill 1415")
    assert seen["active_only"] is True and seen["limit"] == 1


def test_an_old_format_active_plan_counts_as_no_plan(client):
    c, seen = client
    signed_in(me())
    seen["rows"] = [row(8, OLD_ITEMS, constraints={"hours": 3, "avoid_tags": []})]
    assert c.get("/api/plans/current").status_code == 404


def test_the_list_is_newest_first_and_skips_old_plans(client):
    c, seen = client
    signed_in(me())
    seen["rows"] = [row(10, [item(1, "A", 800, 0)]),
                    row(9, [item(2, "A", 900, 100)], status="replaced"),
                    row(8, OLD_ITEMS, status="replaced")]
    r = c.get("/api/plans")
    assert r.status_code == 200
    assert [p["id"] for p in r.json()["plans"]] == ["10", "9"]
    assert seen["limit"] == plans.MAX_PLANS_SHOWN


# ---------- guests (slice 4c-1): the plan lives in Redis under the guest cookie ----------

GUEST = "a" * 32        # a value new_guest_id() could make (32 url-safe characters)


def saved_items():
    return [SavedItem.model_validate(item(2000, "B", 1400, 0)),
            SavedItem.model_validate(item(921, "01", 1600, 200))]


def test_redis_store_saves_one_plan_per_guest_for_24_hours():
    r = FakeRedis()
    store = guest.RedisPlanStore(r, GUEST, now=WHEN)
    plan_id = store.save("TitanCoder1258", SavedConstraints.model_validate(NEW), saved_items())
    assert plan_id.startswith("g_")
    key = guest.guest_plan_key(GUEST)
    assert r.ex[key] == 24 * 3600                       # Redis deletes it after a day
    assert GUEST not in r.data[key]                     # the cookie value never in the record
    plan = guest.load_guest_plan(r, GUEST)
    assert plan.id == plan_id and plan.handle == "TitanCoder1258"
    assert plan.created_at == WHEN and plan.expires_at == WHEN + guest.GUEST_PLAN_TTL
    # a second plan replaces the first, like an account's active plan
    second = store.save("TitanCoder1258", SavedConstraints.model_validate(NEW), saved_items()[:1])
    assert second != plan_id and guest.load_guest_plan(r, GUEST).id == second


def test_new_guest_ids_are_valid_and_odd_cookies_are_not():
    gid = guest.new_guest_id()
    assert guest.valid_guest_id(gid) and gid != guest.new_guest_id()
    for bad in (None, "", "short", "a" * 31, "a" * 33, "a" * 31 + "*", "x:" + "a" * 30):
        assert not guest.valid_guest_id(bad)
        assert guest.load_guest_plan(FakeRedis(), bad) is None


def test_guest_current_plan_from_redis(client):
    c, seen = client
    signed_in(None)
    guest.RedisPlanStore(seen["redis"], GUEST, now=WHEN).save(
        "TitanCoder1258", SavedConstraints.model_validate(NEW), saved_items())
    c.cookies.set(guest.GUEST_COOKIE, GUEST)
    r = c.get("/api/plans/current")
    assert r.status_code == 200
    body = r.json()
    assert body["id"].startswith("g_") and body["saved"] is False
    assert body["expires_at"].startswith("2026-11-05T18:00")    # WHEN + 24 h
    assert [i["id"] for i in body["items"]] == ["2000B", "92101"]
    assert body["summary"].startswith("Saved 2 problems")


def test_guest_with_an_unknown_or_bad_cookie_has_no_plan(client):
    c, seen = client
    signed_in(None)
    for cookie in ("b" * 32, "not-a-guest-id"):
        c.cookies.set(guest.GUEST_COOKIE, cookie)
        r = c.get("/api/plans/current")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_signed_in_ignores_a_leftover_guest_plan(client):
    c, seen = client
    signed_in(me())
    guest.RedisPlanStore(seen["redis"], GUEST, now=WHEN).save(
        "TitanCoder1258", SavedConstraints.model_validate(NEW), saved_items())
    c.cookies.set(guest.GUEST_COOKIE, GUEST)
    seen["rows"] = [row(9, [item(2000, "B", 1400, 0)])]
    body = c.get("/api/plans/current").json()
    assert body["id"] == "9" and body["saved"] is True


def test_save_run_logs_no_plan_id_for_a_guest_plan():
    from cf_coach.agent.loop import RunResult, save_run

    class Session:
        def add(self, run):
            self.run = run

        def commit(self):
            pass

    s = Session()
    base = dict(outcome="saved", final_text=None, messages=[], steps=2)
    save_run(s, "TitanCoder1258", RunResult(**base, plan_id="g_abc"))
    assert s.run.plan_id is None                         # agent_runs.plan_id is an FK to plans
    save_run(s, "TitanCoder1258", RunResult(**base, plan_id=9))
    assert s.run.plan_id == 9


# ---------- the code-only plan (#89): POST /api/plans/code, 0 tokens ----------

class CountingRedis(FakeRedis):
    """FakeRedis + the counter calls the daily caps make (INCR / EXPIRE)."""
    def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    def expire(self, key, seconds):
        self.ex[key] = seconds
        return True


@pytest.fixture
def code_client(client, monkeypatch):
    c, seen = client
    seen["redis"] = CountingRedis()
    # a synced user row; the route reads only .handle (CF's spelling)
    monkeypatch.setattr(plans, "synced_user", lambda session, handle: Plan(handle="TitanCoder1258"))
    seen["calls"] = []

    def fake_code_plan(session, r, handle, body, store):
        seen["calls"].append((handle, body.difficulty, store))
        if seen.get("unfillable"):
            return None
        return store.save(handle, SavedConstraints(made_by="code"), saved_items())
    monkeypatch.setattr(plans, "code_plan_for", fake_code_plan)
    return c, seen


def test_plan_out_says_who_made_the_plan():
    c, items = plans.read_plan(NEW, [item(2000, "B", 1400, 0)])
    assert plans.plan_out(1, "x", WHEN, c, items, {}, set()).made_by == "ai"   # old rows
    assert plans.plan_out(1, "x", WHEN, c, items, {}, set()).note is None      # old rows (#120)
    asked, _ = plans.read_plan({**NEW, "asked_running_contest": True}, [])
    assert "still running" in plans.plan_out(1, "x", WHEN, asked, items, {}, set()).note
    c, items = plans.read_plan({**NEW, "made_by": "code"}, [item(2000, "B", 1400, 0)])
    assert plans.plan_out(1, "x", WHEN, c, items, {}, set()).made_by == "code"


def test_a_guest_code_plan_goes_to_the_guest_slot(code_client):
    c, seen = code_client
    signed_in(None)
    r = c.post("/api/plans/code", json={"handle": "titancoder1258"})
    assert r.status_code == 201
    body = r.json()
    assert body["made_by"] == "code" and body["saved"] is False and body["id"].startswith("g_")
    assert c.cookies.get(guest.GUEST_COOKIE)                  # the guest cookie is set
    assert not any(k.startswith("guest:ip:") for k in seen["redis"].data)   # AI slot untouched


def test_guests_get_ten_code_plans_a_day(code_client):
    c, seen = code_client
    signed_in(None)
    for _ in range(plans.CODE_PLANS_PER_IP):
        assert c.post("/api/plans/code", json={"handle": "TitanCoder1258"}).status_code == 201
    r = c.post("/api/plans/code", json={"handle": "TitanCoder1258"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "guest_limit"
    assert r.json()["error"]["retry_after_s"] > 0
    assert len(seen["calls"]) == plans.CODE_PLANS_PER_IP      # the 11th built nothing


def test_an_account_makes_code_plans_for_its_own_handle_only(code_client):
    c, seen = code_client
    signed_in(me())
    r = c.post("/api/plans/code", json={"handle": "tourist"})
    assert r.status_code == 422 and "your own handle" in r.json()["error"]["message"]
    assert seen["calls"] == []


def test_no_code_plan_while_the_same_persons_ai_run_is_going(code_client):
    # The page lost the stream, but the worker's AI run may still save its plan: a code plan
    # made now would be overwritten (or overwrite it). 409, nothing built (#105 minor).
    from cf_coach.api import run_job
    c, seen = code_client
    signed_in(me())
    seen["redis"].data[run_job.lock_key("u1")] = "1"
    r = c.post("/api/plans/code", json={"handle": "TitanCoder1258"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "run_in_progress"

    signed_in(None)
    gid = guest.new_guest_id()
    c.cookies.set(guest.GUEST_COOKIE, gid)
    seen["redis"].data[run_job.lock_key(guest.guest_owner(gid))] = "1"
    r = c.post("/api/plans/code", json={"handle": "TitanCoder1258"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "run_in_progress"
    assert seen["calls"] == []


def test_a_week_that_cant_be_filled_is_404(code_client):
    c, seen = code_client
    seen["unfillable"] = True
    signed_in(None)
    r = c.post("/api/plans/code", json={"handle": "TitanCoder1258", "difficulty": "harder"})
    assert r.status_code == 404
    assert r.json()["error"]["message"] == "not enough problems in your band for a week"
    assert seen["calls"][0][1] == "harder"                   # the settings reach the plan

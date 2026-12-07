"""Showcase plans (api/showcase.py, #90): a real AI plan per showcase handle, stored apart
from every account's plan, readable by anyone, refreshed weekly by the worker."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from cf_coach import worker
from cf_coach.agent.tools import SavedConstraints, SavedItem
from cf_coach.api import guest, plans, showcase
from cf_coach.api.app import app
from cf_coach.api.auth import SignedIn, optional_account
from cf_coach.api.common import get_redis, get_session
from cf_coach.api.firebase import Identity
from cf_coach.db.models import Account, AgentRun, Plan

WHEN = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
ITEMS = [{"id": "2000B", "contest_id": 2000, "idx": "B", "tag": "geometry", "rating": 3300,
          "gap": 0, "facts": "geometry skill 3258 (level 3300) · 3300 = level +0",
          "reason": "A warm-up on geometry."}]


def sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect(),
                                 compile_kwargs={"literal_binds": True}))


class RecordingSession:
    """Just enough of a Session for a plan store: records statements and added rows."""
    def __init__(self):
        self.executed, self.added = [], []

    def execute(self, statement):
        self.executed.append(statement)

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        self.added[-1].id = 77

    def commit(self):
        pass

    def rollback(self):
        pass


# ---------- storage ----------

def test_a_showcase_save_never_touches_an_active_plan():
    """Someone may link `tourist` to their account (handles aren't verified, #84): their
    active plan and the showcase plan share the handle and must stay apart."""
    s = RecordingSession()
    plan_id = showcase.ShowcasePlanStore(s).save(
        "tourist", SavedConstraints(), [SavedItem.model_validate(ITEMS[0])])
    assert plan_id == 77 and s.added[0].status == "showcase"
    update = sql(s.executed[0])
    assert "status='showcase_old'" in update.replace(" ", "")         # the old one is set aside
    assert "status = 'showcase'" in update and "'active'" not in update


def test_an_accounts_plan_history_skips_showcase_rows():
    query = sql(plans.plans_query("tourist", active_only=False))
    assert "NOT IN ('showcase', 'showcase_old')" in query
    assert "lower(plans.handle) = 'tourist'" in query


def test_the_showcase_lookup_ignores_case():
    query = sql(showcase.showcase_query("TOURIST"))
    assert "lower(plans.handle) = 'tourist'" in query and "status = 'showcase'" in query


def test_showcase_handles_come_from_the_environment(monkeypatch):
    monkeypatch.delenv("SHOWCASE_HANDLES", raising=False)
    assert showcase.showcase_handles() == ["tourist", "rainboy"]
    monkeypatch.setenv("SHOWCASE_HANDLES", " tourist, rainboy ,my_friend,")
    assert showcase.showcase_handles() == ["tourist", "rainboy", "my_friend"]


def test_the_weekly_refresh_is_due_once_per_iso_week():
    class R:
        def __init__(self):
            self.data = {}

        def set(self, key, value, nx=False, ex=None):
            if nx and key in self.data:
                return None
            self.data[key] = value
            return True
    r = R()
    monday, sunday = datetime(2026, 11, 23, tzinfo=timezone.utc), datetime(2026, 11, 29, tzinfo=timezone.utc)
    assert worker.showcase_due(r, monday) is True
    assert worker.showcase_due(r, sunday) is False                   # same ISO week
    assert worker.showcase_due(r, datetime(2026, 11, 30, tzinfo=timezone.utc)) is True


# ---------- routes ----------

class FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None, **kw):
        self.data[key] = value
        return True

    def get(self, key):
        return self.data.get(key)


def stored(handle="tourist"):
    plan = Plan(id=77, handle=handle, created_at=WHEN, status="showcase",
                constraints={"hours": None, "avoid_tags": [], "difficulty": "normal"},
                items=ITEMS)
    run = AgentRun(web_run_id="r_show", owner="showcase", created_at=WHEN, llm_calls=2,
                   input_tokens=6000, output_tokens=500, latency_ms=4200)
    return plan, run


@pytest.fixture
def client(monkeypatch):
    r = FakeRedis()
    monkeypatch.setenv("SHOWCASE_HANDLES", "tourist,rainboy")
    monkeypatch.setattr(showcase, "load_showcase",
                        lambda session, handle: stored() if handle.lower() == "tourist" else None)
    monkeypatch.setattr(plans, "load_names", lambda session, keys: {})
    monkeypatch.setattr(plans, "load_solved", lambda session, handle: set())
    app.dependency_overrides[get_session] = lambda: None
    app.dependency_overrides[get_redis] = lambda: r
    app.dependency_overrides[optional_account] = lambda: None
    yield TestClient(app), r
    app.dependency_overrides.clear()


def test_the_list_has_only_the_handles_with_a_stored_plan(client):
    c, _ = client
    body = c.get("/api/showcase").json()["showcases"]
    assert [s["handle"] for s in body] == ["tourist"]               # rainboy has none yet
    one = body[0]
    assert (one["run_id"], one["steps"], one["tokens"], one["latency_ms"]) == ("r_show", 2, 6500, 4200)
    assert one["plan"]["items"][0]["id"] == "2000B" and one["plan"]["made_by"] == "ai"


def test_one_showcase_by_handle(client):
    c, _ = client
    assert c.get("/api/showcase/TOURIST").json()["handle"] == "tourist"
    assert c.get("/api/showcase/rainboy").status_code == 404


def test_copying_a_showcase_plan_gives_the_guest_their_own(client):
    c, r = client
    resp = c.post("/api/showcase/tourist/copy")
    assert resp.status_code == 200
    gid = c.cookies.get(guest.GUEST_COOKIE)
    assert guest.valid_guest_id(gid)
    copy = guest.load_guest_plan(r, gid)
    assert copy.handle == "tourist" and copy.items == ITEMS
    assert copy.from_showcase is True          # so sign-in never claims it (#105)
    assert resp.json()["id"].startswith("g_") and resp.json()["saved"] is False


def test_an_account_cant_copy_a_showcase_plan(client):
    c, _ = client
    who = Identity(uid="u1", email="u1@example.com", email_verified=True,
                   provider="password", auth_time=0)
    app.dependency_overrides[optional_account] = lambda: SignedIn(
        who, Account(uid="u1", email="u1@example.com", handle="TitanCoder1258"))
    resp = c.post("/api/showcase/tourist/copy")
    assert resp.status_code == 422 and "sign out" in resp.json()["error"]["message"]


def test_a_recent_showcase_isnt_made_again():
    """Redis has no volume (docker-compose.yml): a restart forgets the weekly key and the
    worker queues the jobs again. Postgres remembers when each plan was made, so a plan
    under 6 days old is kept and no tokens are spent."""
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    assert showcase.is_recent(datetime(2026, 11, 24, tzinfo=timezone.utc), now) is True
    assert showcase.is_recent(datetime(2026, 11, 23, tzinfo=timezone.utc), now) is False
    assert showcase.is_recent(None, now) is False

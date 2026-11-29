"""GET /api/budget and GET /api/questions (slice 9c, decision #73)."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cf_coach.api import budget, guest
from cf_coach.api.app import app
from cf_coach.api.auth import optional_account
from cf_coach.api.common import get_redis, get_session

NOW = datetime(2026, 11, 28, 15, 30, tzinfo=timezone.utc)


class FakeRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)


class SumSession:
    """Answers the one SUM query with a fixed number, and keeps the statement."""
    def __init__(self, total):
        self.total, self.stmt = total, None

    def scalar(self, stmt):
        self.stmt = stmt
        return self.total


def test_the_day_starts_at_utc_midnight():
    assert budget.start_of_day(NOW) == datetime(2026, 11, 28, tzinfo=timezone.utc)


def test_tokens_used_sums_todays_runs():
    s = SumSession(41_250)
    assert budget.tokens_used_today(s, NOW) == 41_250
    sql = str(s.stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "sum(agent_runs.input_tokens + agent_runs.output_tokens)" in sql
    assert "agent_runs.created_at >= '2026-11-28 00:00:00+00:00'" in sql


def test_the_cap_is_150k_unless_the_environment_says_otherwise(monkeypatch):
    monkeypatch.delenv("DAILY_TOKEN_CAP", raising=False)
    assert budget.daily_cap() == 150_000
    monkeypatch.setenv("DAILY_TOKEN_CAP", "900000")
    assert budget.daily_cap() == 900_000


def test_guest_plans_left_counts_this_ips_runs_today():
    r = FakeRedis()
    assert budget.guest_plans_left(r, "1.2.3.4", NOW) == 1
    r.data[guest.ip_key("1.2.3.4", NOW)] = "1"
    assert budget.guest_plans_left(r, "1.2.3.4", NOW) == 0
    r.data[guest.ip_key("1.2.3.4", NOW)] = "3"                  # never negative
    assert budget.guest_plans_left(r, "1.2.3.4", NOW) == 0


@pytest.fixture
def client():
    app.dependency_overrides[get_session] = lambda: SumSession(12_000)
    app.dependency_overrides[get_redis] = lambda: FakeRedis()
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_budget_for_a_guest_and_for_an_account(client):
    app.dependency_overrides[optional_account] = lambda: None
    b = client.get("/api/budget").json()
    assert (b["used_tokens"], b["cap_tokens"], b["guest_plans_left"]) == (12_000, 150_000, 1)
    from types import SimpleNamespace
    app.dependency_overrides[optional_account] = lambda: SimpleNamespace(   # signed in
        account=SimpleNamespace(uid="u1"))
    assert client.get("/api/budget").json()["guest_plans_left"] is None


def test_an_account_sees_its_own_tokens_left(client, monkeypatch):
    # The plan page greys out adjust and the chips when the account's 40k is spent, not
    # only the site's (#105 minor). Guests have no per-person tokens: None.
    from types import SimpleNamespace
    monkeypatch.setattr(budget, "tokens_used_today", spent(total=50_000, account=32_000))
    app.dependency_overrides[optional_account] = lambda: SimpleNamespace(
        account=SimpleNamespace(uid="u1"))
    assert client.get("/api/budget").json()["my_tokens_left"] == 8_000
    monkeypatch.setattr(budget, "tokens_used_today", spent(total=50_000, account=45_000))
    assert client.get("/api/budget").json()["my_tokens_left"] == 0      # never negative
    app.dependency_overrides[optional_account] = lambda: None
    assert client.get("/api/budget").json()["my_tokens_left"] is None


def test_the_question_chips(client):
    qs = client.get("/api/questions").json()["questions"]
    assert len(qs) == 5 and all(q.endswith("?") for q in qs)


# ---------- enforcing it (slice 10, decision #74) ----------

def spent(total=0, guests=0, account=0):
    """A tokens_used_today stand-in: the site's, all guests', or one account's total."""
    def used(session, now, owner=None, guests_only=False, **kw):
        if kw.get("guests"):
            return guests
        return account if owner else total
    return used


@pytest.mark.parametrize("total, guests, account, is_guest, status, code", [
    (0, 0, 0, False, None, None),
    (0, 0, 30_001, False, 429, "rate_limited"),          # 30k + a 10k run > 40k
    (0, 0, 30_000, False, None, None),                   # exactly fits
    (0, 35_001, 0, True, 503, "budget_exhausted"),       # guests: 30% of 150k = 45k
    (0, 35_001, 0, False, None, None),                   # ...accounts don't care
    (140_001, 0, 0, False, 503, "budget_exhausted"),     # the site: 150k
    (140_001, 0, 0, True, 503, "budget_exhausted"),
])
def test_check_run_budget(monkeypatch, total, guests, account, is_guest, status, code):
    monkeypatch.setattr(budget, "tokens_used_today", spent(total, guests, account))
    if status is None:
        budget.check_run_budget(None, "u1", is_guest, NOW)
        return
    with pytest.raises(budget.ApiError) as e:
        budget.check_run_budget(None, "u1", is_guest, NOW)
    assert (e.value.status, e.value.code) == (status, code)
    assert e.value.retry_after_s == 8 * 3600 + 30 * 60   # 15:30 UTC -> midnight


def test_site_has_room_for_one_more_run():
    # Shared by check_run_budget and the weekly showcase job, which skips when the site
    # can't afford a run (#105 minor: showcase runs skipped the budget).
    assert budget.site_has_room(140_000) is True        # 140k + a 10k run = 150k: fits
    assert budget.site_has_room(140_001) is False


def test_the_owner_filters_in_the_sum():
    s = SumSession(0)
    budget.tokens_used_today(s, NOW, owner="u1")
    assert "agent_runs.owner = 'u1'" in str(s.stmt.compile(compile_kwargs={"literal_binds": True}))
    budget.tokens_used_today(s, NOW, guests=True)
    assert "agent_runs.owner LIKE 'g:' || '%'" in str(
        s.stmt.compile(compile_kwargs={"literal_binds": True}))


def test_a_spent_guest_share_shows_zero_guest_plans(client, monkeypatch):
    monkeypatch.setattr(budget, "tokens_used_today", spent(total=50_000, guests=40_000))
    app.dependency_overrides[optional_account] = lambda: None
    assert client.get("/api/budget").json()["guest_plans_left"] == 0

"""The FastAPI app, without Postgres: the pure profile builder, the error shape, and
that every built route matches its row in the contract's ENDPOINTS table."""

import json
from datetime import datetime, timedelta, timezone

import pytest
import redis
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from cf_coach import worker
from cf_coach.analytics.attempts import SubmissionRow
from cf_coach.analytics.selection import round_skill
from cf_coach.api import sync_job
from cf_coach.api.app import app
from cf_coach.api.common import get_redis, get_session
from cf_coach.api import users
from cf_coach.api.contract import ENDPOINTS, SuggestionOut
from cf_coach.api.sync_job import lock_key, run_sync, start_sync
from cf_coach.api.users import (
    cached_json, never_tried_key, profile_out, progress_out, suggestion_out,
)
from cf_coach.db.models import User
from cf_coach.sync.cf_client import CFError

NOW = datetime(2026, 11, 3, tzinfo=timezone.utc)


def sub(verdict, contest, idx, rating, tags, days_ago=30, ptype="PRACTICE", rel_min=None):
    return SubmissionRow(contest, idx, verdict, NOW - timedelta(days=days_ago), rating, tags,
                         ptype, None if rel_min is None else rel_min * 60)


ROWS = [
    # 2000A dp: one WA, then AC in practice
    sub("WRONG_ANSWER", 2000, "A", 1500, ("dp",), days_ago=30),
    sub("OK", 2000, "A", 1500, ("dp",), days_ago=29),
    # 2000B dp+greedy: a WA in the contest, never solved -> given up + backlog
    sub("WRONG_ANSWER", 2000, "B", 1600, ("dp", "greedy"), ptype="CONTESTANT", rel_min=50),
    # 2001A greedy: AC in the contest after 20 minutes
    sub("OK", 2001, "A", 1200, ("greedy",), ptype="CONTESTANT", rel_min=20),
    # 2002A from a special round: given up, but never in the backlog (#57)
    sub("WRONG_ANSWER", 2002, "A", 1000, ("*special", "implementation"),
        ptype="CONTESTANT", rel_min=10),
]


# ---------- profile_out (pure) ----------

def test_profile_numbers():
    p = profile_out("someone", None, NOW, ROWS, NOW)
    assert p.rating is None                        # unrated stays None in the response
    assert p.solved_total == 2                     # 2000A, 2001A
    assert p.backlog_total == 1                    # 2000B; the special 2002A is left out
    assert p.median_solve_minutes == 20.0          # only 2001A was solved in a contest

    by_tag = {t.tag: t for t in p.tags}
    assert set(by_tag) == {"dp", "greedy", "implementation"}   # no "*special"
    dp = by_tag["dp"]
    assert (dp.attempts, dp.solved, dp.abandon_rate, dp.avg_wrong_before_ac, dp.backlog) \
        == (2, 1, 0.5, 1.0, 1)
    impl = by_tag["implementation"]
    assert (impl.solved, impl.abandon_rate, impl.avg_wrong_before_ac, impl.backlog) \
        == (0, 1.0, None, 0)


def test_tags_are_weakest_first_with_their_level():
    p = profile_out("someone", 1400, NOW, ROWS, NOW)
    skills = [t.skill for t in p.tags]
    assert skills == sorted(skills)
    assert all(t.level == round_skill(t.skill) for t in p.tags)


def test_no_submissions_gives_an_empty_profile():
    p = profile_out("newbie", None, NOW, [], NOW)
    assert (p.solved_total, p.backlog_total, p.median_solve_minutes, p.tags) == (0, 0, None, [])
    assert [i.kind for i in p.insights] == ["not_enough_data"]


def test_profile_has_insight_cards():
    p = profile_out("someone", 1400, NOW, ROWS, NOW, never_tried={"bitmasks": 40})
    kinds = [i.kind for i in p.insights]
    # ROWS: every tag has < 5 tries; 2000B is in the backlog; the last AC was 29 days ago
    assert kinds == ["not_enough_data", "upsolve", "never_tried"]
    assert all(i.text and i.facts for i in p.insights)


def test_profile_sends_the_measured_floor_and_last_solve_date():
    # The page fades chart bars and counts "topics measured" with the cards' own rule (#87),
    # and an empty progress window links to the last solve (spec §5).
    p = profile_out("someone", 1400, NOW, ROWS, NOW)
    assert p.measured_floor == 5                   # 4 attempts: max(5, ceil(2% of 4))
    assert p.last_solved_on == (NOW - timedelta(days=29)).date()   # 2000A, 29 days ago
    assert profile_out("newbie", None, NOW, [], NOW).last_solved_on is None


def test_profile_rusty_card_uses_the_last_accepted_submission():
    rows = [sub("OK", 2000, "A", 1500, ("dp",), days_ago=100),
            sub("WRONG_ANSWER", 2000, "B", 1500, ("dp",), days_ago=1)]   # a WA is not a solve
    p = profile_out("someone", 1400, NOW, rows, NOW)
    assert "rusty" in [i.kind for i in p.insights]


def test_never_tried_counts_are_cached_per_sync():
    r, calls = FakeRedis(), []
    def compute():
        calls.append(1)
        return {"geometry": 31}
    key = never_tried_key("TitanCoder1258", NOW)
    assert cached_json(r, key, compute) == {"geometry": 31}
    assert cached_json(r, key, compute) == {"geometry": 31}
    assert len(calls) == 1                                  # the problemset was read once
    assert never_tried_key("titancoder1258", NOW) == key    # handles are case-insensitive
    assert never_tried_key("TitanCoder1258", NOW + timedelta(minutes=1)) != key   # new sync


def test_never_tried_cache_down_still_answers():
    class DownRedis:
        def get(self, key):
            raise redis.RedisError("connection refused")
        def set(self, *args, **kwargs):
            raise redis.RedisError("connection refused")
    assert cached_json(DownRedis(), "k", lambda: {"dsu": 40}) == {"dsu": 40}


# ---------- the error shape, through the real app ----------

class NoUsers:
    """Stands in for the DB session: no handle has been synced (find_user finds nothing)."""
    def scalar(self, stmt):
        return None


class OneUser:
    """Stands in for the DB session: TitanCoder1258 is synced (find_user finds the row)."""
    def scalar(self, stmt):
        return User(handle="TitanCoder1258", rating=1400, synced_at=NOW)


class BrokenDb:
    def scalar(self, stmt):
        raise RuntimeError("connection refused")


class FakeRedis:
    """The 4 Redis calls the sync code makes, in a dict. Expiry (ex=) is ignored."""
    def __init__(self):
        self.data = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None                    # what real Redis returns when NX refuses
        self.data[key] = value
        return True

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)

    def rpush(self, key, value):
        self.data.setdefault(key, []).append(value)

    def blpop(self, keys, timeout=0):
        """Never waits: the oldest job, or None if the queue is empty."""
        for key in keys:
            if self.data.get(key):
                return key, self.data[key].pop(0)
        return None


@pytest.fixture
def client():
    # Redis is faked by default: the profile route reads its never-tried cache from it, and
    # FastAPI builds a route's dependencies even for a 422. Without this, those tests needed
    # REDIS_URL from .env (same trap as #75; found by running with PYTHON_DOTENV_DISABLED=1).
    app.dependency_overrides[get_redis] = lambda: FakeRedis()
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def test_unsynced_handle_is_404_not_found(client):
    app.dependency_overrides[get_session] = lambda: NoUsers()
    r = client.get("/api/users/nobody_here/profile")
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found",
                                  "message": "nobody_here has not been synced yet",
                                  "retry_after_s": None}}


def test_bad_handle_is_422_validation(client):
    # FastAPI still sets up the route's dependencies while it checks the path, so the
    # DB session is faked here too: without it this test needed DATABASE_URL from .env
    # (found by running the suite in a clean container before adding CI, #75)
    app.dependency_overrides[get_session] = lambda: NoUsers()
    r = client.get("/api/users/no!/profile")       # too short and has "!"
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation"
    assert r.json()["error"]["message"].startswith("handle:")


def test_unknown_path_and_wrong_method_are_not_found(client):
    for r in (client.get("/api/nothing"), client.post("/api/users/TitanCoder1258/profile")):
        assert r.status_code in (404, 405)
        assert r.json()["error"]["code"] == "not_found"


def test_a_crash_is_500_internal_without_details(client):
    app.dependency_overrides[get_session] = lambda: BrokenDb()
    r = client.get("/api/users/TitanCoder1258/profile")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal"
    assert "connection refused" not in r.text      # internals stay in the server log


# ---------- suggested week (pick_week, 0 tokens) ----------

def found(tag, *rating_gap):
    """One find_problems result as pick_week returns it (a JSON string)."""
    problems = [{"id": f"{r}{g}", "name": "x", "rating": r, "tags": [tag], "matched_tag": tag,
                 "tag_skill": 1400, "gap": g, "score": 1.0} for r, g in rating_gap]
    return json.dumps({"difficulty": "normal", "problems": problems})


def test_suggestion_is_the_weeks_tags_easiest_first_with_the_band():
    quota = {"geometry": 2, "combinatorics": 2, "trees": 1}
    gaps = {"geometry": [0, 200], "combinatorics": [100, 200], "trees": [0]}
    results = [found("geometry", (1400, 0), (1500, 100), (1600, 200)),
               found("combinatorics", (1400, 0), (1500, 100), (1600, 200)),
               found("trees", (1400, 0), (1700, 200))]
    s = suggestion_out(quota, gaps, [], results)
    assert s.tags == ["geometry", "trees", "combinatorics"]   # by each tag's lowest level
    # only the levels the week uses count: trees' 1700 (gap +200) isn't in its gaps
    assert (s.low, s.high) == (1400, 1600)
    assert s.new_tags == []


def test_suggestion_marks_never_tried_tags():
    s = suggestion_out({"sortings": 1, "strings": 1}, {"sortings": [0], "strings": [100]},
                       ["sortings", "strings"],
                       [found("sortings", (800, 0)), found("strings", (900, 100))])
    assert s.new_tags == ["sortings", "strings"] and (s.low, s.high) == (800, 900)


def test_no_week_rules_means_no_suggestion():
    assert suggestion_out({}, {}, [], []) is None      # pick_week couldn't fill the week


def test_suggestion_route_ok(client, monkeypatch):
    app.dependency_overrides[get_session] = lambda: OneUser()
    monkeypatch.setattr(users, "week_suggestion", lambda s, r, h, now: SuggestionOut(
        tags=["geometry", "trees"], new_tags=[], low=1400, high=1600))
    r = client.get("/api/users/titancoder1258/suggestion")
    assert r.status_code == 200
    assert r.json() == {"tags": ["geometry", "trees"], "new_tags": [], "low": 1400, "high": 1600}


def test_suggestion_route_none_is_404(client, monkeypatch):
    app.dependency_overrides[get_session] = lambda: OneUser()
    monkeypatch.setattr(users, "week_suggestion", lambda s, r, h, now: None)
    r = client.get("/api/users/TitanCoder1258/suggestion")
    assert r.status_code == 404
    assert r.json()["error"] == {"code": "not_found", "retry_after_s": None,
                                 "message": "not enough problems to suggest a week"}


def test_suggestion_route_unknown_handle_404(client):
    app.dependency_overrides[get_session] = lambda: NoUsers()
    assert client.get("/api/users/nobody_here/suggestion").status_code == 404


# ---------- progress ----------

def test_progress_counts_only_first_solves_since_the_date():
    rows = ROWS + [
        sub("OK", 2000, "A", 1500, ("dp",), days_ago=2),       # re-solve: not new
        sub("OK", 2003, "C", 1700, ("dp",), days_ago=3),       # new
    ]
    p = progress_out(rows, (NOW - timedelta(days=7)).date(), NOW, 1400)
    assert p.solved_total == 1
    assert [(s.id, s.solved_on) for s in p.solved] == [("2003C", (NOW - timedelta(days=3)).date())]
    assert [c.tag for c in p.skill_changes] == ["dp"]           # only dp moved
    assert p.skill_changes[0].after > p.skill_changes[0].before


def test_progress_since_in_the_future_is_422(client):
    app.dependency_overrides[get_session] = lambda: NoUsers()
    r = client.get("/api/users/TitanCoder1258/progress?since=2999-01-01")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation"
    r = client.get("/api/users/TitanCoder1258/progress?since=2026-13-01")   # not a date
    assert r.status_code == 422


def test_progress_of_unsynced_handle_is_404(client):
    app.dependency_overrides[get_session] = lambda: NoUsers()
    assert client.get("/api/users/nobody_here/progress").status_code == 404


# ---------- sync ----------

def test_only_one_sync_per_handle_at_a_time():
    r = FakeRedis()
    assert start_sync(r, "TitanCoder1258") is True
    assert start_sync(r, "titancoder1258") is False     # same handle, other spelling
    assert start_sync(r, "tourist") is True             # other handles aren't blocked


def test_post_sync_runs_the_job_once_and_reports_done(client, monkeypatch):
    r = FakeRedis()
    ran = []
    monkeypatch.setattr(sync_job, "sync_steps", lambda h, on_page=None: ran.append(h) or 12)
    app.dependency_overrides[get_session] = lambda: NoUsers()
    app.dependency_overrides[get_redis] = lambda: r

    resp = client.post("/api/users/TitanCoder1258/sync")
    assert resp.status_code == 202
    assert resp.json()["state"] == "queued"     # the reply is sent before the job runs
    assert ran == []                             # nothing ran in the API process
    assert worker.run_one(r) == "sync"           # the worker takes the job from the queue
    assert ran == ["TitanCoder1258"]
    assert worker.run_one(r) is None             # one job, once
    status = client.get("/api/users/TitanCoder1258/sync").json()
    assert (status["state"], status["new_submissions"], status["error"]) == ("done", 12, None)
    assert r.get(lock_key("TitanCoder1258")) is None    # lock freed: a new sync may start


class SyncedAgo:
    """A DB session where TitanCoder1258's last sync finished `minutes` ago (real clock:
    post_sync compares with now)."""
    def __init__(self, minutes):
        self.synced_at = datetime.now(timezone.utc) - timedelta(minutes=minutes)

    def scalar(self, stmt):
        return User(handle="TitanCoder1258", rating=1400, synced_at=self.synced_at)


def test_post_sync_skips_when_synced_minutes_ago(client):
    r = FakeRedis()
    app.dependency_overrides[get_session] = lambda: SyncedAgo(3)
    app.dependency_overrides[get_redis] = lambda: r
    resp = client.post("/api/users/TitanCoder1258/sync")
    assert resp.status_code == 202 and resp.json()["state"] == "done"
    assert worker.run_one(r, wait_s=0) is None             # nothing was queued
    assert r.get(lock_key("TitanCoder1258")) is None


def test_post_sync_runs_when_older_than_10_minutes(client):
    r = FakeRedis()
    app.dependency_overrides[get_session] = lambda: SyncedAgo(11)
    app.dependency_overrides[get_redis] = lambda: r
    assert client.post("/api/users/TitanCoder1258/sync").json()["state"] == "queued"


def test_a_fresh_handle_with_a_sync_running_is_not_reported_done(client):
    """Two tabs: the first started a sync; the second must see it running, not "done"
    just because the previous sync finished 3 minutes ago (plan Review Focus 3)."""
    r = FakeRedis()
    app.dependency_overrides[get_session] = lambda: SyncedAgo(3)
    app.dependency_overrides[get_redis] = lambda: r
    start_sync(r, "TitanCoder1258")
    sync_job.write_status(r, "TitanCoder1258", "running", submissions_read=500)
    resp = client.post("/api/users/titancoder1258/sync").json()
    assert (resp["state"], resp["submissions_read"]) == ("running", 500)
    assert worker.run_one(r, wait_s=0) is None             # still no second job


def test_sync_status_reports_submissions_read(client):
    r = FakeRedis()
    app.dependency_overrides[get_session] = lambda: NoUsers()
    app.dependency_overrides[get_redis] = lambda: r
    sync_job.write_status(r, "rainboy", "running", submissions_read=1500)
    assert client.get("/api/users/rainboy/sync").json()["submissions_read"] == 1500


def test_run_sync_writes_the_count_as_pages_arrive(monkeypatch):
    r, seen = FakeRedis(), []
    def steps(handle, on_page=None):
        for n in (500, 1000):
            on_page(n)
            seen.append(json.loads(r.get(sync_job.status_key(handle)))["submissions_read"])
        return 1000
    monkeypatch.setattr(sync_job, "sync_steps", steps)
    start_sync(r, "rainboy")
    run_sync(r, "rainboy")
    assert seen == [500, 1000]
    assert json.loads(r.get(sync_job.status_key("rainboy")))["state"] == "done"


def test_a_never_synced_handle_reports_never(client):
    app.dependency_overrides[get_session] = lambda: NoUsers()
    app.dependency_overrides[get_redis] = lambda: FakeRedis()
    assert client.get("/api/users/nobody_here/sync").json()["state"] == "never"


def raises(e):
    def steps(handle, on_page=None):
        raise e
    return steps


def test_unknown_cf_handle_is_an_error_state_in_plain_words(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(sync_job, "sync_steps", raises(
        CFError("user.info: HTTP 400 handles: User with handle zzq not found")))
    start_sync(r, "zzq")
    run_sync(r, "zzq")
    saved = json.loads(r.get(sync_job.status_key("zzq")))
    assert saved == {"state": "error", "new_submissions": None, "submissions_read": None,
                     "error": "Codeforces has no user called zzq", "error_kind": "no_user"}
    assert r.get(lock_key("zzq")) is None


def test_codeforces_down_is_its_own_error_kind(monkeypatch):
    # The profile page shows "Try again" for this one and a handle box for no_user (spec §6).
    r = FakeRedis()
    monkeypatch.setattr(sync_job, "sync_steps", raises(CFError("user.status: HTTP 503")))
    start_sync(r, "rainboy")
    run_sync(r, "rainboy")
    saved = json.loads(r.get(sync_job.status_key("rainboy")))
    assert saved["error_kind"] == "cf_down"
    assert sync_job.sync_status(NoUsers(), r, "rainboy").error_kind == "cf_down"


def test_a_crash_in_the_job_still_frees_the_lock(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(sync_job, "sync_steps", raises(RuntimeError("db down")))
    start_sync(r, "TitanCoder1258")
    run_sync(r, "TitanCoder1258")
    saved = json.loads(r.get(sync_job.status_key("TitanCoder1258")))
    assert saved["state"] == "error" and "db down" not in saved["error"]
    assert saved["error_kind"] == "ours"
    assert start_sync(r, "TitanCoder1258") is True


# ---------- routes vs the contract ----------

def api_routes():
    return [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")]


def test_every_built_route_matches_its_contract_row():
    table = {(e.method, e.path): e for e in ENDPOINTS}
    for route in api_routes():
        for method in route.methods:
            e = table.get((method, route.path))
            assert e is not None, f"{method} {route.path} is not in ENDPOINTS"
            assert (route.status_code or 200) == e.status, route.path
            assert route.response_model is e.response, route.path


def test_openapi_shows_the_error_shape():
    schema = app.openapi()
    assert "/api/users/{handle}/profile" in schema["paths"]
    assert "ErrorOut" in schema["components"]["schemas"]

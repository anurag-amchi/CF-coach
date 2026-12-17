"""The job queue and worker (slice 8a): jobs go in as JSON and come out once, in order."""

import json

from cf_coach import worker
from cf_coach.api import run_job, sync_job
from cf_coach.api.contract import RunIn


class FakeRedis:
    def __init__(self):
        self.data = {}

    def rpush(self, key, value):
        self.data.setdefault(key, []).append(value)

    def blpop(self, keys, timeout=0):
        for key in keys:
            if self.data.get(key):
                return key, self.data[key].pop(0)
        return None


def test_jobs_come_out_oldest_first_and_once(monkeypatch):
    seen = []
    monkeypatch.setattr(sync_job, "run_sync", lambda r, handle: seen.append(("sync", handle)))
    monkeypatch.setattr(run_job, "run_job",
                        lambda r, run_id, owner, handle, body, guest_id: seen.append(
                            ("run", run_id, owner, handle, body.kind, guest_id)))
    r = FakeRedis()
    body = RunIn(kind="plan", handle="TitanCoder1258", request="plan my week")
    worker.enqueue(r, "sync", handle="tourist")
    worker.enqueue(r, "run", run_id="r_1", owner="g:x", handle="TitanCoder1258",
                   body=body.model_dump(), guest_id="x")
    assert worker.run_one(r) == "sync" and worker.run_one(r) == "run"
    assert worker.run_one(r) is None
    assert seen == [("sync", "tourist"), ("run", "r_1", "g:x", "TitanCoder1258", "plan", "x")]


def test_a_job_is_plain_json_in_redis():
    r = FakeRedis()
    worker.enqueue(r, "sync", handle="tourist")
    job = json.loads(r.data[worker.QUEUE][0])
    assert job["kind"] == "sync" and job["args"] == {"handle": "tourist"} and job["queued_at"] > 0


def test_a_bad_job_doesnt_stop_the_worker(monkeypatch):
    seen = []
    monkeypatch.setattr(sync_job, "run_sync", lambda r, handle: seen.append(handle))
    r = FakeRedis()
    r.rpush(worker.QUEUE, "not json")
    worker.enqueue(r, "nonsense")
    worker.enqueue(r, "sync", handle="tourist")
    assert worker.run_one(r) == "failed"
    assert worker.run_one(r) == "nonsense"          # unknown kind: logged and dropped
    assert worker.run_one(r) == "sync" and seen == ["tourist"]


# ---------- the daily problemset refresh (slice 8b) ----------

from datetime import datetime, timezone   # noqa: E402

DAY = datetime(2026, 11, 28, 0, 30, tzinfo=timezone.utc)


class KvRedis(FakeRedis):
    """FakeRedis plus set/get, recording each key's expiry."""
    def __init__(self):
        super().__init__()
        self.ex = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key], self.ex[key] = value, ex
        return True

    def get(self, key):
        return self.data.get(key)


def test_the_refresh_is_due_once_per_utc_day_for_one_worker():
    r = KvRedis()
    assert worker.problemset_refresh_due(r, DAY) is True
    assert worker.problemset_refresh_due(r, DAY) is False          # a later loop, or worker 2
    assert worker.problemset_refresh_due(r, DAY.replace(day=29)) is True    # the next day


def test_a_refresh_job_runs_sync_problemset_and_marks_the_day_done(monkeypatch):
    from cf_coach.sync import sync
    monkeypatch.setattr(sync, "sync_problemset", lambda: 11474)
    r = KvRedis()
    worker.enqueue(r, "problemset")
    assert worker.run_one(r) == "problemset"
    key = worker.refresh_key(datetime.now(timezone.utc))
    assert r.get(key) == "done" and r.ex[key] == worker.REFRESH_DONE_S


def test_a_failed_refresh_is_retried_in_an_hour(monkeypatch):
    from cf_coach.sync import sync

    def down():
        raise RuntimeError("codeforces down")
    monkeypatch.setattr(sync, "sync_problemset", down)
    r = KvRedis()
    worker.enqueue(r, "problemset")
    assert worker.run_one(r) == "problemset"                        # the worker keeps going
    key = worker.refresh_key(datetime.now(timezone.utc))
    assert r.get(key) == "failed" and r.ex[key] == worker.REFRESH_RETRY_S


def showcase_worker(monkeypatch, make):
    """A worker whose showcase job runs `make`, with this week's key set as the loop does."""
    from cf_coach.api import showcase
    monkeypatch.setattr(showcase, "make_showcase", make)
    r = KvRedis()
    now = datetime.now(timezone.utc)
    assert worker.showcase_due(r, now) is True
    return r, worker.showcase_key(now)


def test_a_showcase_that_worked_keeps_the_week_done(monkeypatch):
    r, key = showcase_worker(monkeypatch, lambda r, handle: True)
    worker.enqueue(r, "showcase", handle="tourist")
    assert worker.run_one(r) == "showcase"
    assert r.get(key) == "queued" and r.ex[key] == worker.SHOWCASE_DONE_S


def test_a_failed_showcase_is_tried_again_tomorrow(monkeypatch):
    """The live site had no showcase for days: the week's key was set when the job was queued,
    the Groq key was broken that Monday, and nothing tried again until the next one (#119)."""
    def crash(r, handle):
        raise RuntimeError("codeforces down")
    for make in (crash, lambda r, handle: False):       # an exception, or a run that saved nothing
        r, key = showcase_worker(monkeypatch, make)
        worker.enqueue(r, "showcase", handle="tourist")
        assert worker.run_one(r) == "showcase"          # the worker keeps going
        assert r.get(key) == "failed" and r.ex[key] == worker.SHOWCASE_RETRY_S


def test_one_failed_showcase_is_not_hidden_by_the_next_one_working(monkeypatch):
    r, key = showcase_worker(monkeypatch, lambda r, handle: handle != "tourist")
    for handle in ("tourist", "rainboy"):
        worker.enqueue(r, "showcase", handle=handle)
        worker.run_one(r)
    assert r.get(key) == "failed"


def test_the_redis_socket_timeout_outlasts_every_blocking_wait():
    """redis-py 8 cuts a read off after 5 s by default, which killed an idle worker's
    BLPOP and the run stream's XREAD BLOCK (#71). The client's timeout must be longer."""
    from cf_coach.api.common import SOCKET_TIMEOUT_S
    assert SOCKET_TIMEOUT_S > worker.WAIT_S
    assert SOCKET_TIMEOUT_S > run_job.BLOCK_MS / 1000

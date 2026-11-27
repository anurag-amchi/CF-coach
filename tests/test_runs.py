"""POST /api/runs and the SSE event stream (slice 6), with the account, DB, Redis and the
agent faked. The real run (Groq + Postgres) is checked by hand, see run_job.py."""

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cf_coach.agent.tools import ToolError
from cf_coach.api import run_job
from cf_coach.api.app import app
from cf_coach.api.auth import SignedIn, optional_account
from cf_coach.api.common import get_redis, get_session
from cf_coach.api.contract import DoneEvent, RunIn, StepEvent
from cf_coach.api.firebase import Identity
from cf_coach.db.models import Account, User

WHEN = datetime(2026, 11, 22, 18, 0, tzinfo=timezone.utc)
DONE = DoneEvent(outcome="saved", steps=2, input_tokens=100, output_tokens=20, latency_ms=5)


class FakeRedis:
    """Strings and streams in dicts. Expiry is ignored; xread never blocks."""
    def __init__(self):
        self.data = {}
        self.streams = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)

    def expire(self, key, seconds):
        pass

    def xadd(self, key, fields):
        entries = self.streams.setdefault(key, [])
        entry_id = f"{len(entries) + 1}-0"
        entries.append((entry_id, fields))
        return entry_id

    def xread(self, streams, count=None, block=None):
        (key, last), = streams.items()
        after = int(last.split("-")[0])
        new = [e for e in self.streams.get(key, []) if int(e[0].split("-")[0]) > after]
        return [[key, new[:count]]] if new else []


def frames(text):
    """An SSE body -> [(id, type, data dict)], skipping keep-alive comments."""
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.split("\n") if not line.startswith(":"))
        if lines:
            out.append((lines.get("id"), lines["event"], json.loads(lines["data"])))
    return out


# ---------- step summaries ----------

@pytest.mark.parametrize("tool, args, content, expected", [
    ("get_tag_profile", "{}", '{"rating": 1400, "tags": [{}, {}]}', (True, "2 tags")),
    ("find_problems", '{"tag": "dp"}', '{"difficulty": "normal", "problems": [1, 2, 3]}',
     (True, "dp: 3 problems")),
    ("find_problems", "{}", '{"problems": []}', (True, "any tag: 0 problems")),
    ("validate_plan", "{}", '{"ok": false, "errors": ["a", "b"]}', (True, "2 rules broken")),
    ("validate_plan", "{}", '{"ok": true, "errors": []}', (True, "ok")),
    ("save_plan", "{}", '{"plan_id": 9, "items": 5}', (True, "saved plan 9 (5 problems)")),
    ("find_problems", "{}", '{"error": "unknown tag \'dpp\'"}', (False, "unknown tag 'dpp'")),
    ("get_upsolve_backlog", "{}", "not json", (False, "unreadable result")),
    ("save_plan", "{}", '{"unexpected": 1}', (True, "done")),
])
def test_step_summary(tool, args, content, expected):
    assert run_job.step_summary(tool, args, content) == expected


def test_step_tracker_names_each_result_by_its_call():
    seen = []
    tracker = run_job.StepTracker(seen.append)
    tracker.see({"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "find_problems",
                                                      "arguments": '{"tag": "dp"}'}},
        {"id": "b", "type": "function", "function": {"name": "get_tag_profile",
                                                      "arguments": "{}"}}]})
    tracker.see({"role": "tool", "tool_call_id": "b", "content": '{"tags": []}'})
    tracker.see({"role": "tool", "tool_call_id": "a", "content": '{"problems": [1]}'})
    tracker.see({"role": "user", "content": "a nudge"})           # not a step
    assert [(e.step, e.tool, e.summary) for e in seen] == [
        (1, "get_tag_profile", "0 tags"), (2, "find_problems", "dp: 1 problems")]


def test_done_outcome_marks_answered_questions():
    assert run_job.done_outcome("question", "no_plan", "dp is your weakest") == "answered"
    assert run_job.done_outcome("question", "no_plan", None) == "no_plan"
    assert run_job.done_outcome("plan", "no_plan", "can't plan that") == "no_plan"
    assert run_job.done_outcome("plan", "saved", "summary") == "saved"


# ---------- the event stream ----------

def test_frames_stop_at_the_closing_event_and_carry_ids():
    r = FakeRedis()
    run_job.push_event(r, "r1", StepEvent(step=1, tool="get_tag_profile", summary="2 tags", ok=True))
    run_job.push_event(r, "r1", DONE)
    run_job.push_event(r, "r1", StepEvent(step=9, tool="x", summary="after done", ok=True))
    got = frames("".join(run_job.event_frames(r, "r1")))
    assert [(i, t) for i, t, _ in got] == [("1-0", "step"), ("2-0", "done")]


def test_frames_resume_after_last_event_id():
    r = FakeRedis()
    run_job.push_event(r, "r1", StepEvent(step=1, tool="a", summary="", ok=True))
    run_job.push_event(r, "r1", DONE)
    got = frames("".join(run_job.event_frames(r, "r1", last_id="1-0")))
    assert [t for _, t, _ in got] == ["done"]


def test_a_stream_that_never_closes_ends_with_an_error():
    frames_out = list(run_job.event_frames(FakeRedis(), "r1", block_ms=1, max_wait_s=-1))
    _, kind, data = frames(frames_out[-1])[0]
    assert kind == "error" and data["error"]["code"] == "internal"


# ---------- the job ----------

BODY = RunIn(kind="plan", handle="TitanCoder1258", request="5 problems on dp")


@pytest.mark.parametrize("raised, code", [(ToolError("unknown tag 'dpp'"), "validation"),
                                          (RuntimeError("db down"), "internal")])
def test_a_failing_job_closes_with_an_error_and_frees_the_lock(monkeypatch, raised, code):
    def boom(handle, body, emit):
        raise raised
    monkeypatch.setattr(run_job, "run_steps", boom)
    r = FakeRedis()
    run_id = run_job.start_run(r, "u1", "TitanCoder1258", "plan")
    run_job.run_job(r, run_id, "u1", "TitanCoder1258", BODY)
    (_, kind, data), = frames("".join(run_job.event_frames(r, run_id)))
    assert kind == "error" and data["error"]["code"] == code
    assert "db down" not in data["error"]["message"]          # no internals to the browser
    assert r.get(run_job.lock_key("u1")) is None


def test_one_run_at_a_time_per_account():
    r = FakeRedis()
    assert run_job.start_run(r, "u1", "h", "plan") is not None
    assert run_job.start_run(r, "u1", "h", "plan") is None
    assert run_job.start_run(r, "u2", "h", "plan") is not None   # another account may


# ---------- routes ----------

def me(uid="u1", handle="TitanCoder1258"):
    who = Identity(uid=uid, email=f"{uid}@example.com", email_verified=True,
                   provider="password", auth_time=0)
    return SignedIn(who, Account(uid=uid, email=f"{uid}@example.com", handle=handle))


class OneUser:
    def scalar(self, stmt):
        return User(handle="TitanCoder1258", synced_at=WHEN)


@pytest.fixture
def api(monkeypatch):
    r = FakeRedis()
    who = {"me": me()}

    def fake_steps(handle, body, emit):
        emit(StepEvent(step=1, tool="get_tag_profile", summary=f"{handle} {body.kind}", ok=True))
        emit(DONE)
    monkeypatch.setattr(run_job, "run_steps", fake_steps)
    app.dependency_overrides[get_redis] = lambda: r
    app.dependency_overrides[get_session] = lambda: OneUser()
    app.dependency_overrides[optional_account] = lambda: who["me"]
    yield TestClient(app, raise_server_exceptions=False), r, who
    app.dependency_overrides.clear()


def post(client, **body):
    return client.post("/api/runs", json={"kind": "plan", "handle": "titancoder1258",
                                          "request": "plan my week", **body})


def test_post_then_stream_the_events(api):
    client, r, _ = api
    resp = post(client)
    assert resp.status_code == 202
    run_id = resp.json()["run_id"]
    assert resp.json()["events_url"] == f"/api/runs/{run_id}/events"
    stream = client.get(resp.json()["events_url"])
    assert stream.headers["content-type"].startswith("text/event-stream")
    got = frames(stream.text)
    assert [t for _, t, _ in got] == ["step", "done"]
    assert got[0][2]["summary"] == "TitanCoder1258 plan"     # CF's spelling, from the DB
    assert r.get(run_job.lock_key("u1")) is None             # the job freed the lock


def test_a_second_run_while_one_is_going_is_409(api):
    client, r, _ = api
    r.set(run_job.lock_key("u1"), "1")
    resp = post(client)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "run_in_progress"


@pytest.mark.parametrize("body, message", [
    ({"handle": "tourist"}, "you can only plan for your own handle (TitanCoder1258)"),
    ({"kind": "adjust", "plan_id": "9"}, "adjusting a plan isn't available yet"),
])
def test_rejected_runs_are_422(api, body, message):
    client, _, _ = api
    resp = post(client, **body)
    assert resp.status_code == 422 and resp.json()["error"]["message"] == message


def test_a_guest_must_sign_in(api):
    client, _, who = api
    who["me"] = None
    assert post(client).json()["error"]["code"] == "sign_in_required"


def test_another_accounts_run_is_not_found(api):
    client, _, who = api
    run_id = post(client).json()["run_id"]
    who["me"] = me(uid="u2")
    resp = client.get(f"/api/runs/{run_id}/events")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"

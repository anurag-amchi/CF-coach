"""POST /api/runs and the SSE event stream (slice 6), with the account, DB, Redis and the
agent faked. The real run (Groq + Postgres) is checked by hand, see run_job.py."""

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cf_coach.agent.tools import ToolError
from cf_coach import worker
from cf_coach.api import budget, guest, run_job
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
        self.ttl = getattr(self, "ttl", {})
        self.ttl[key] = seconds

    def rpush(self, key, value):
        self.data.setdefault(key, []).append(value)

    def blpop(self, keys, timeout=0):
        """Never waits: the oldest job, or None if the queue is empty."""
        for key in keys:
            if self.data.get(key):
                return key, self.data[key].pop(0)
        return None

    def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    def decr(self, key):
        self.data[key] = int(self.data.get(key, 0)) - 1
        return self.data[key]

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
    ("get_tag_profile", "{}", '{"rating": 1400, "tags": [{}, {}]}', (True, "Read your skill in 2 topics")),
    ("get_tag_profile", "{}", '{"tags": [{}]}', (True, "Read your skill in 1 topic")),
    ("find_problems", '{"tag": "dp"}', '{"difficulty": "normal", "problems": [1, 2, 3]}',
     (True, "Found 3 DP problems")),
    ("find_problems", '{"tag": "graphs"}', '{"problems": [1]}', (True, "Found 1 graphs problem")),
    ("find_problems", "{}", '{"problems": []}', (True, "Found no problems")),
    ("validate_plan", "{}", '{"ok": false, "errors": ["a", "b"]}', (True, "Checked the rules: 2 broken")),
    ("validate_plan", "{}", '{"ok": true, "errors": []}', (True, "Checked the rules: all met")),
    ("save_plan", "{}", '{"plan_id": 9, "items": 5}', (True, "Saved the week: 5 problems")),
    ("find_problems", "{}", '{"error": "unknown tag \'dpp\'"}', (False, "unknown tag 'dpp'")),
    ("get_upsolve_backlog", "{}", "not json", (False, "Couldn't read the result")),
    ("save_plan", "{}", '{"unexpected": 1}', (True, "Done")),
    ("get_upsolve_backlog", "{}", '{"total": 6, "problems": []}', (True, "Read your upsolve list: 6 problems")),
    ("get_progress_since", "{}", '{"solved_total": 12, "since": "2026-11-01"}',
     (True, "12 problems solved since 1 Nov 2026")),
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
        (1, "get_tag_profile", "Read your skill in 0 topics"), (2, "find_problems", "Found 1 DP problem")]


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
    def boom(r, handle, body, emit, guest_id=None, **web):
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

    def fake_steps(r, handle, body, emit, guest_id=None, **web):
        who = f"guest {guest_id}" if guest_id else "account"
        emit(StepEvent(step=1, tool="get_tag_profile", summary=f"{handle} {body.kind} {who}",
                       ok=True))
        emit(DONE)
    monkeypatch.setattr(run_job, "run_steps", fake_steps)
    # nothing spent today (the budget rules have their own tests in test_budget.py)
    monkeypatch.setattr(budget, "tokens_used_today", lambda session, now, **who: 0)
    # the real queue, with the worker taking each job at once (no second process in tests)
    real_enqueue = worker.enqueue

    def enqueue_and_work(r, kind, **args):
        real_enqueue(r, kind, **args)
        assert worker.run_one(r) == kind
    monkeypatch.setattr(worker, "enqueue", enqueue_and_work)
    app.dependency_overrides[get_redis] = lambda: r
    app.dependency_overrides[get_session] = lambda: OneUser()
    app.dependency_overrides[optional_account] = lambda: who["me"]
    # https: the client only sends a Secure cookie (the guest cookie) back over HTTPS
    yield TestClient(app, base_url="https://testserver", raise_server_exceptions=False), r, who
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
    # no-transform keeps proxies (Next's gzip) from holding frames back until the end (#80)
    assert "no-transform" in stream.headers["cache-control"]
    got = frames(stream.text)
    assert [t for _, t, _ in got] == ["step", "done"]
    assert got[0][2]["summary"] == "TitanCoder1258 plan account"   # CF's spelling, from the DB
    assert r.get(run_job.lock_key("u1")) is None             # the job freed the lock


def test_a_second_run_while_one_is_going_is_409(api):
    client, r, _ = api
    r.set(run_job.lock_key("u1"), "1")
    resp = post(client)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "run_in_progress"


@pytest.mark.parametrize("body, message", [
    ({"handle": "tourist"}, "you can only plan for your own handle (TitanCoder1258)"),
])
def test_rejected_runs_are_422(api, body, message):
    client, _, _ = api
    resp = post(client, **body)
    assert resp.status_code == 422 and resp.json()["error"]["message"] == message


def test_a_guest_must_sign_in_to_ask_a_question(api):
    client, r, who = api
    who["me"] = None
    resp = post(client, kind="question")
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "sign_in_required"
    assert guest.GUEST_COOKIE not in resp.cookies
    assert not any(k.startswith("guest:ip:") for k in r.data)    # no daily slot used


def test_another_accounts_run_is_not_found(api):
    client, _, who = api
    run_id = post(client).json()["run_id"]
    who["me"] = me(uid="u2")
    resp = client.get(f"/api/runs/{run_id}/events")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"


# ---------- guests (slice 4c-2) ----------

def test_a_guest_run_sets_the_cookie_and_streams_to_that_guest_only(api):
    client, r, who = api
    who["me"] = None
    resp = post(client)
    assert resp.status_code == 202
    gid = resp.cookies[guest.GUEST_COOKIE]
    assert guest.valid_guest_id(gid)
    header = resp.headers["set-cookie"].lower()
    assert "httponly" in header and "secure" in header and "samesite=lax" in header
    stream = client.get(resp.json()["events_url"])                # the cookie is sent back
    got = frames(stream.text)
    assert got[0][2]["summary"] == f"TitanCoder1258 plan guest {gid}"   # the guest's slot
    assert r.get(run_job.lock_key(guest.guest_owner(gid))) is None      # lock freed
    client.cookies.set(guest.GUEST_COOKIE, guest.new_guest_id())        # another guest
    assert client.get(resp.json()["events_url"]).status_code == 404
    client.cookies.clear()                                              # no cookie at all
    assert client.get(resp.json()["events_url"]).status_code == 404


def test_a_guest_keeps_a_valid_cookie_and_replaces_a_made_up_one(api):
    client, r, who = api
    who["me"] = None
    mine = guest.new_guest_id()
    client.cookies.set(guest.GUEST_COOKIE, mine)
    assert post(client).cookies[guest.GUEST_COOKIE] == mine            # refreshed, same id
    r.data.clear()                                                      # a new day
    client.cookies.set(guest.GUEST_COOKIE, "not-ours")
    assert post(client).cookies[guest.GUEST_COOKIE] != "not-ours"


def test_one_guest_plan_per_ip_per_day(api):
    client, r, who = api
    who["me"] = None
    assert post(client).status_code == 202
    client.cookies.clear()                       # a fresh cookie doesn't get around it
    resp = post(client)
    assert resp.status_code == 429
    err = resp.json()["error"]
    assert err["code"] == "guest_limit" and 0 < err["retry_after_s"] <= 86400
    assert resp.headers["retry-after"] == str(err["retry_after_s"])


def test_a_busy_guest_gets_409_and_keeps_the_days_plan(api):
    client, r, who = api
    who["me"] = None
    gid = guest.new_guest_id()
    client.cookies.set(guest.GUEST_COOKIE, gid)
    r.set(run_job.lock_key(guest.guest_owner(gid)), "1")              # a run is going
    assert post(client).status_code == 409
    r.delete(run_job.lock_key(guest.guest_owner(gid)))
    assert post(client).status_code == 202                             # the slot came back


def test_a_guest_can_plan_for_any_synced_handle_but_not_an_unsynced_one(api):
    client, r, who = api
    who["me"] = None
    app.dependency_overrides[get_session] = lambda: NoUser()
    resp = post(client, handle="never_synced")
    assert resp.status_code == 404
    assert not any(k.startswith("guest:ip:") for k in r.data)          # not counted


class NoUser:
    def scalar(self, stmt):
        return None


@pytest.mark.parametrize("peer, xff, hops, expected", [
    ("10.0.0.1", "6.6.6.6", 0, "10.0.0.1"),                   # no proxies: header ignored
    ("10.0.0.1", None, 2, "10.0.0.1"),
    ("10.0.0.1", "1.2.3.4", 1, "1.2.3.4"),
    ("10.0.0.1", "6.6.6.6, 1.2.3.4, 76.76.21.9", 2, "1.2.3.4"),   # 6.6.6.6 typed by the caller
    ("10.0.0.1", "1.2.3.4", 2, "1.2.3.4"),                     # fewer entries than hops
    (None, None, 0, "unknown"),
])
def test_client_ip_trusts_only_our_proxies(peer, xff, hops, expected):
    assert guest.client_ip(peer, xff, hops) == expected


SECRET = "s3cret-from-vercel"
VOUCHED = {guest.PROXY_SECRET_HEADER: SECRET, guest.CLIENT_IP_HEADER: "203.0.113.7"}


@pytest.mark.parametrize("headers, secret, expected", [
    (VOUCHED, SECRET, "203.0.113.7"),
    ({**VOUCHED, guest.CLIENT_IP_HEADER: " 2001:db8::1 "}, SECRET, "2001:db8::1"),
    (VOUCHED, None, None),                                          # server has no secret set
    ({**VOUCHED, guest.PROXY_SECRET_HEADER: "guess"}, SECRET, None),  # wrong secret
    ({guest.CLIENT_IP_HEADER: "203.0.113.7"}, SECRET, None),        # no secret sent
    ({**VOUCHED, guest.CLIENT_IP_HEADER: "x:1:2:3:4"}, SECRET, None),  # not an IP (a Redis key!)
    ({guest.PROXY_SECRET_HEADER: SECRET}, SECRET, None),            # no IP sent
])
def test_only_our_proxy_can_name_the_visitor_ip(headers, secret, expected):
    assert guest.vouched_ip(headers, secret) == expected


@pytest.mark.parametrize("secret, counted_ip", [
    (SECRET, "203.0.113.7"),       # from our Vercel proxy: the visitor's IP is counted
    (None, "6.6.6.6"),             # secret unset: the headers are ignored, Caddy's rule wins
])
def test_a_guest_run_counts_the_ip_our_proxy_vouches_for(api, monkeypatch, secret, counted_ip):
    client, r, who = api
    who["me"] = None
    if secret:
        monkeypatch.setenv("PROXY_SECRET", secret)
    else:
        monkeypatch.delenv("PROXY_SECRET", raising=False)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    resp = client.post("/api/runs", json={"kind": "plan", "handle": "titancoder1258",
                                          "request": "plan my week"},
                       headers={**VOUCHED, "x-forwarded-for": "6.6.6.6"})
    assert resp.status_code == 202
    assert [k for k in r.data if k.startswith("guest:ip:")] == [
        guest.ip_key(counted_ip, datetime.now(timezone.utc))]


def test_the_daily_counter_resets_at_utc_midnight():
    r = FakeRedis()
    late = datetime(2026, 11, 27, 23, 59, 30, tzinfo=timezone.utc)
    assert guest.take_guest_slot(r, "1.2.3.4", late) is None
    assert r.ttl[guest.ip_key("1.2.3.4", late)] == 30 + 60             # gone after midnight
    assert guest.take_guest_slot(r, "1.2.3.4", late) == 30
    assert guest.take_guest_slot(r, "5.6.7.8", late) is None           # another IP
    next_day = datetime(2026, 11, 28, 0, 0, 1, tzinfo=timezone.utc)
    assert guest.take_guest_slot(r, "1.2.3.4", next_day) is None       # a new key


# ---------- the trace (slice 9a) ----------

MESSAGES = [
    {"role": "system", "content": "..."},
    {"role": "user", "content": "3 dp problems"},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "find_problems",
                                                      "arguments": '{"tag": "dp"}'}}]},
    {"role": "tool", "tool_call_id": "a", "content": '{"problems": [1, 2, 3]}'},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "b", "type": "function", "function": {"name": "save_plan", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "b", "content": '{"plan_id": 12, "items": 3}'},
    {"role": "error", "content": "not a step"},
]


def test_trace_rebuilds_the_steps_the_page_saw():
    t = run_job.trace_out("r_1", "plan", WHEN, MESSAGES, "saved", 6000, 400, 4200, 2)
    assert [(s.step, s.tool, s.summary) for s in t.steps] == [
        (1, "find_problems", "Found 3 DP problems"), (2, "save_plan", "Saved the week: 3 problems")]
    assert (t.done.outcome, t.done.steps, t.done.input_tokens) == ("saved", 2, 6000)


def test_trace_steps_open_to_the_exact_call_and_result():
    # Spec §9: after a replay each step opens to the tool call + result. agent_runs.steps
    # stores every message, so the trace has them (#105 item 4).
    t = run_job.trace_out("r_1", "plan", WHEN, MESSAGES, "saved", 6000, 400, 4200, 2)
    first = t.steps[0]
    assert first.call == '{"tag": "dp"}'
    assert first.result == '{"problems": [1, 2, 3]}'


def test_a_long_tool_result_is_cut_in_the_trace():
    big = '{"problems": [' + ", ".join(['{"id": "1A"}'] * 500) + "]}"
    msgs = [MESSAGES[2], {"role": "tool", "tool_call_id": "a", "content": big}]
    step = run_job.trace_out("r_1", "plan", WHEN, msgs, "saved", 1, 1, 1, 1).steps[0]
    assert len(step.result) <= run_job.TRACE_RESULT_CHARS + 40
    assert step.result.endswith(f"({len(big)} characters in all)")


def test_a_question_trace_is_answered():
    msgs = MESSAGES[:4] + [{"role": "assistant", "content": "dp is your weakest"}]
    t = run_job.trace_out("r_2", "question", WHEN, msgs, "no_plan", 100, 10, 50, 2)
    assert t.done.outcome == "answered"


def test_guest_owner_is_a_hash_not_the_cookie():
    gid = guest.new_guest_id()
    owner = guest.guest_owner(gid)
    assert owner.startswith("g:") and gid not in owner and len(owner) == 34
    assert owner == guest.guest_owner(gid) != guest.guest_owner(guest.new_guest_id())


def test_save_run_stores_the_web_fields():
    from cf_coach.agent.loop import RunResult, save_run

    class Session:
        def add(self, run):
            self.run = run

        def commit(self):
            pass
    s = Session()
    save_run(s, "h", RunResult(outcome="saved", final_text=None, messages=[], steps=1),
             web_run_id="r_9", owner="u1", kind="plan")
    assert (s.run.web_run_id, s.run.owner, s.run.kind, s.run.llm_calls) == ("r_9", "u1", "plan", 1)


def trace_row(owner):
    from cf_coach.db.models import AgentRun
    return AgentRun(web_run_id="r_1", owner=owner, kind="plan", created_at=WHEN,
                    steps=MESSAGES, outcome="saved", input_tokens=6000, output_tokens=400,
                    latency_ms=4200, llm_calls=2)


def test_get_run_returns_the_owners_trace_only(api, monkeypatch):
    client, r, who = api
    rows = {"r_1": trace_row("u1")}
    from cf_coach.api import runs
    monkeypatch.setattr(runs, "load_trace_row", lambda session, run_id: rows.get(run_id))
    resp = client.get("/api/runs/r_1")
    assert resp.status_code == 200
    assert [s["tool"] for s in resp.json()["steps"]] == ["find_problems", "save_plan"]
    who["me"] = me(uid="u2")                                     # another account
    assert client.get("/api/runs/r_1").status_code == 404
    who["me"] = None                                             # a guest with no cookie
    assert client.get("/api/runs/r_1").status_code == 404
    assert client.get("/api/runs/r_nope").status_code == 404


def test_a_guest_reads_its_own_trace(api, monkeypatch):
    client, r, who = api
    who["me"] = None
    gid = guest.new_guest_id()
    from cf_coach.api import runs
    monkeypatch.setattr(runs, "load_trace_row",
                        lambda session, run_id: trace_row(guest.guest_owner(gid)))
    client.cookies.set(guest.GUEST_COOKIE, gid)
    assert client.get("/api/runs/r_1").status_code == 200
    client.cookies.set(guest.GUEST_COOKIE, guest.new_guest_id())
    assert client.get("/api/runs/r_1").status_code == 404


# ---------- adjust runs (slice 9b) ----------

def test_adjust_needs_the_current_plan_id(api, monkeypatch):
    client, r, who = api
    from cf_coach.api import runs
    from cf_coach.db.models import Plan
    monkeypatch.setattr(runs, "load_plans",
                        lambda session, handle, active_only, limit: [Plan(id=12)])
    stale = post(client, kind="adjust", plan_id="11", request="swap the dp one")
    assert stale.status_code == 404 and "current plan" in stale.json()["error"]["message"]
    resp = post(client, kind="adjust", plan_id="12", request="swap the dp one")
    assert resp.status_code == 202
    got = frames(client.get(resp.json()["events_url"]).text)
    assert got[0][2]["summary"] == "TitanCoder1258 adjust account"    # the job got kind adjust


def test_a_guest_cant_adjust(api):
    client, r, who = api
    who["me"] = None
    resp = post(client, kind="adjust", plan_id="g_x", request="swap one")
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "sign_in_required"


def test_a_showcase_trace_is_readable_by_anyone(api, monkeypatch):
    """The landing page replays a showcase run for visitors with no cookie at all (#90)."""
    client, r, who = api
    who["me"] = None
    from cf_coach.api import runs
    monkeypatch.setattr(runs, "load_trace_row", lambda session, run_id: trace_row("showcase"))
    assert client.get("/api/runs/r_1").status_code == 200
    monkeypatch.setattr(runs, "load_trace_row", lambda session, run_id: trace_row("u1"))
    assert client.get("/api/runs/r_1").status_code == 404            # others' stay private


def test_the_run_is_logged_before_done_is_sent(monkeypatch):
    """The page re-reads GET /api/budget when "done" arrives, and the budget is the sum of
    today's agent_runs rows. So run_steps must commit the run's row first, then emit "done";
    the other way round, the budget line would show one run behind (#91: reported in #82,
    not reproducible on this code; this pins the order so it stays that way)."""
    from types import SimpleNamespace

    from cf_coach.agent import llm, loop, request
    from cf_coach.agent.loop import RunResult
    from cf_coach.db import session as db_session

    order = []

    class NoSession:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(run_job, "Session", NoSession)
    monkeypatch.setattr(db_session, "get_engine", lambda: None)
    monkeypatch.setattr(llm, "GroqLLM", lambda: None)
    monkeypatch.setattr(request, "read_request", lambda *a: (
        request.EMPTY, SimpleNamespace(input_tokens=1000, output_tokens=50)))
    monkeypatch.setattr(loop, "run_agent", lambda *a, **kw: RunResult(
        outcome="no_plan", final_text="geometry", messages=[], steps=1,
        input_tokens=2000, output_tokens=100))
    monkeypatch.setattr(loop, "save_run", lambda session, handle, result, **web: order.append(
        ("save", result.input_tokens + result.output_tokens)))
    body = RunIn(kind="question", handle="TitanCoder1258", request="which tag is weakest?")
    run_job.run_steps(None, "TitanCoder1258", body, lambda e: order.append((e.type, None)))
    assert order == [("save", 3150), ("answer", None), ("done", None)]   # parse tokens counted

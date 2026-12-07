"""An agent run from the web: the background job, and its events in a Redis stream.

POST /api/runs        start_run() takes the account's run lock, stores who owns the run;
                      the worker process (cf_coach/worker.py) runs run_job()
GET  .../events       event_frames() reads the run's stream and turns each entry into an
                      SSE frame, until a "done" or "error" event

Why a Redis stream and not a Python queue: the events outlive the request that reads
them. The browser can connect late, or drop and reconnect, and still gets every event
from the start (or from its Last-Event-ID). A stream entry's id ("1732270000000-0") is
that SSE id. It also works when the job runs in another process (slice 8's worker).

Redis keys (all expire, so nothing is left behind):
  run:<id>          JSON {owner, handle, kind}: who may read the events
  run:<id>:events   the stream; one entry per event, field "data" = the event's JSON
  run:lock:<uid>    SET NX: one run at a time per account (or per guest, uid = "g:<guest
                    id>", see guest.guest_owner); deleted when the job ends

Every stream ends with exactly one closing event:
  done   the agent ran (its outcome may still be "error", "max_steps" or "no_plan")
  error  the run never got going (a bad avoid tag) or crashed outside the agent loop

Design reasons: docs/decisions.md #52 (the contract), #63 (this slice).
"""

import json
import logging
import secrets
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone

import redis
from sqlalchemy.orm import Session

from cf_coach.analytics.insights import tag_name   # "dp" -> "DP", as the cards write it
from cf_coach.api.contract import (
    RUN_EVENT, AnswerEvent, DoneEvent, ErrorBody, ErrorEvent, PlanEvent, RunIn, RunOut,
    StepEvent, TraceStepOut, sse,
)

log = logging.getLogger("cf_coach.api")

RUN_TTL_S = 3600            # how long a run's owner record and events are kept
LOCK_TTL_S = 5 * 60         # a run that holds the lock longer has died; a normal one ~10-30 s
BLOCK_MS = 15_000           # one XREAD waits this long for a new event, then a keep-alive
MAX_WAIT_S = LOCK_TTL_S     # a stream with no closing event by then is closed with an error
CLOSING = ("done", "error")

Event = StepEvent | PlanEvent | AnswerEvent | DoneEvent | ErrorEvent


def run_key(run_id: str) -> str:
    return f"run:{run_id}"


def events_key(run_id: str) -> str:
    return f"run:{run_id}:events"


def lock_key(uid: str) -> str:
    return f"run:lock:{uid}"


# ---------- starting a run, and who may read it ----------

def start_run(r: redis.Redis, uid: str, handle: str, kind: str) -> str | None:
    """Take the account's run lock and record the run. The new run id, or None if this
    account already has a run going."""
    if not r.set(lock_key(uid), "1", nx=True, ex=LOCK_TTL_S):
        return None
    run_id = "r_" + secrets.token_urlsafe(12)     # random: can't be guessed from another id
    r.set(run_key(run_id), json.dumps({"owner": uid, "handle": handle, "kind": kind}),
          ex=RUN_TTL_S)
    return run_id


def run_owner(r: redis.Redis, run_id: str) -> str | None:
    """The uid that started this run; None if there is no such run (or it expired)."""
    raw = r.get(run_key(run_id))
    return json.loads(raw)["owner"] if raw else None


# ---------- writing and reading events ----------

def push_event(r: redis.Redis, run_id: str, event: Event) -> None:
    key = events_key(run_id)
    r.xadd(key, {"data": event.model_dump_json()})
    r.expire(key, RUN_TTL_S)


def event_frames(r: redis.Redis, run_id: str, last_id: str = "0",
                 block_ms: int = BLOCK_MS, max_wait_s: float = MAX_WAIT_S) -> Iterator[str]:
    """SSE frames for every event after `last_id` ("0" = from the start), waiting for new
    ones, until a closing event. Every quiet `block_ms` it sends a comment line (": ...")
    so proxies don't close an idle connection; EventSource ignores comments."""
    key = events_key(run_id)
    started = time.monotonic()
    while True:
        got = r.xread({key: last_id}, count=100, block=block_ms)
        if not got:
            if time.monotonic() - started > max_wait_s:
                yield sse(ErrorEvent(error=ErrorBody(
                    code="internal", message="the run stopped answering")))
                return
            yield ": keep-alive\n\n"
            continue
        for entry_id, fields in got[0][1]:
            last_id = entry_id
            event = RUN_EVENT.validate_json(fields["data"])
            yield sse(event, entry_id)
            if event.type in CLOSING:
                return


# ---------- turning the loop's messages into step events ----------

def short(text: str, n: int = 120) -> str:
    return text if len(text) <= n else text[:n - 3] + "..."


TRACE_RESULT_CHARS = 1500      # a trace step's result; find_problems can return 10k+


def cut(text: str, n: int) -> str:
    """The first n characters, saying how long it really was (the trace's results)."""
    return text if len(text) <= n else f"{text[:n]} … ({len(text)} characters in all)"


def count(n: int, word: str) -> str:
    """count(1, "problem") -> "1 problem", count(3, "topic") -> "3 topics"."""
    return f"{n} {word}{'' if n == 1 else 's'}"


def step_summary(tool: str, arguments: str, content: str) -> tuple[bool, str]:
    """(ok, one line) for a tool result: a plain sentence for the terminal panel, which
    visitors read on the landing page and in replays (#104). ok=False only when the tool
    returned an error to the model; a validate_plan that found broken rules worked, so it
    is ok. Tool errors keep their own text (they are already sentences for the model)."""
    try:
        data = json.loads(content)
        args = json.loads(arguments or "{}")
    except ValueError:
        return False, "Couldn't read the result"
    if "error" in data:
        return False, short(str(data["error"]))
    try:
        match tool:
            case "get_tag_profile":
                return True, f"Read your skill in {count(len(data['tags']), 'topic')}"
            case "find_problems":
                n = len(data["problems"])
                if n == 0:
                    return True, "Found no problems"
                topic = f"{tag_name(args['tag'])} " if args.get("tag") else ""
                return True, f"Found {n} {topic}problem{'' if n == 1 else 's'}"
            case "get_upsolve_backlog":
                return True, f"Read your upsolve list: {count(data['total'], 'problem')}"
            case "get_progress_since":
                since = date.fromisoformat(data["since"]).strftime("%d %b %Y").lstrip("0")
                return True, f"{count(data['solved_total'], 'problem')} solved since {since}"
            case "validate_plan":
                if data["ok"]:
                    return True, "Checked the rules: all met"
                return True, f"Checked the rules: {len(data['errors'])} broken"
            case "save_plan":
                return True, f"Saved the week: {count(data['items'], 'problem')}"
    except (KeyError, TypeError, ValueError):
        pass
    return True, "Done"


class StepTracker:
    """An on_message callback for run_agent: one StepEvent per tool result.

    A tool message carries only the call's id; the name and arguments were in the
    assistant message before it, so they are remembered here by id."""

    def __init__(self, emit: Callable[[Event], None], detailed: bool = False):
        self.emit = emit
        self.detailed = detailed           # the trace: each step also carries call + result
        self.calls: dict[str, tuple[str, str]] = {}
        self.step = 0

    def see(self, msg: dict) -> None:
        if msg["role"] == "assistant":
            for c in msg.get("tool_calls", []):
                self.calls[c["id"]] = (c["function"]["name"], c["function"]["arguments"])
        elif msg["role"] == "tool":
            tool, arguments = self.calls.get(msg["tool_call_id"], ("unknown", "{}"))
            ok, summary = step_summary(tool, arguments, msg["content"])
            self.step += 1
            if self.detailed:
                self.emit(TraceStepOut(step=self.step, tool=tool, summary=summary, ok=ok,
                                       call=arguments or "{}",
                                       result=cut(msg["content"], TRACE_RESULT_CHARS)))
            else:
                self.emit(StepEvent(step=self.step, tool=tool, summary=summary, ok=ok))


def done_outcome(kind: str, outcome: str, final_text: str | None) -> str:
    """The loop's outcome -> DoneEvent's. A question that got a reply is "answered"."""
    if kind == "question" and outcome == "no_plan" and final_text:
        return "answered"
    return outcome


# ---------- the trace: a finished run, rebuilt from its agent_runs row ----------

def final_text(messages: list[dict]) -> str | None:
    """The model's last plain reply (no tool calls): a question's answer."""
    for m in reversed(messages):
        if m.get("role") == "assistant" and not m.get("tool_calls") and m.get("content"):
            return m["content"]
    return None


def trace_out(run_id: str, kind: str, created_at, messages: list[dict], outcome: str,
              input_tokens: int, output_tokens: int, latency_ms: int,
              llm_calls: int) -> RunOut:
    """The "how this plan was made" view, from the stored messages. The steps go through
    the same StepTracker as the live stream, so the trace says exactly what the page saw
    while it ran, also days later when Redis has long forgotten the run."""
    steps: list[TraceStepOut] = []
    tracker = StepTracker(steps.append, detailed=True)
    for m in messages:
        if m.get("role") in ("assistant", "tool"):
            tracker.see(m)
    done = DoneEvent(outcome=done_outcome(kind, outcome, final_text(messages)),
                     steps=llm_calls, input_tokens=input_tokens,
                     output_tokens=output_tokens, latency_ms=latency_ms)
    return RunOut(id=run_id, kind=kind, created_at=created_at, steps=steps, done=done)


# ---------- the job ----------

def run_steps(r: redis.Redis, handle: str, body: RunIn, emit: Callable[[Event], None],
              guest_id: str | None = None, run_id: str | None = None,
              owner: str | None = None) -> None:
    """The real work, the same steps as the CLI minus the sync (the web syncs separately,
    and that sync refreshes tag_skills): parse the request -> run the agent -> log it to
    agent_runs -> emit the plan or the answer, then "done".
    guest_id set = a guest's run: save_plan writes to their Redis slot, not Postgres.
    Tests replace this function, so they need neither Groq nor Postgres."""
    from cf_coach.agent.llm import GroqLLM
    from cf_coach.agent.loop import MAX_RUN_TOKENS, run_agent, save_run
    from cf_coach.agent.request import adjust_limits, plan_limits, read_request
    from cf_coach.agent.tools import ToolContext, ToolError
    from cf_coach.api.guest import RedisPlanStore, load_guest_plan
    from cf_coach.api.plans import guest_plan_out, plans_out, read_plan
    from cf_coach.db.models import Plan
    from cf_coach.db.session import get_engine

    with Session(get_engine()) as session:
        llm = GroqLLM()
        request, parsed = read_request(llm, session, body.request, body.hours,
                                       body.avoid_tags, body.difficulty)
        current = None
        if body.kind == "adjust":
            # the plan to change, read fresh: it must still be this user's active plan
            row = session.get(Plan, int(body.plan_id))
            saved = (read_plan(row.constraints, row.items)
                     if row and row.handle == handle and row.status == "active" else None)
            if saved is None:
                raise ToolError("that plan is no longer your current plan; reload the page")
            old_constraints, current = saved
            limits = adjust_limits(request, old_constraints)
        else:
            # the page's button says what the user wants; it wins over the parser's guess
            limits = plan_limits(request.model_copy(update={"intent": body.kind}))
        store = RedisPlanStore(r, guest_id) if guest_id else None   # None = Postgres
        ctx = ToolContext(handle, session, datetime.now(timezone.utc), plan_store=store,
                          **limits)
        result = run_agent(llm, ctx, body.request, on_message=StepTracker(emit).see,
                           current_plan=current, max_tokens=MAX_RUN_TOKENS)
        result.input_tokens += parsed.input_tokens      # the run's cost includes the parse
        result.output_tokens += parsed.output_tokens
        save_run(session, handle, result, web_run_id=run_id, owner=owner, kind=body.kind)
        if result.error:
            log.error("run for %s failed: %s", handle, result.error)
        if result.plan_id is not None and guest_id:
            emit(PlanEvent(plan=guest_plan_out(session, load_guest_plan(r, guest_id))))
        elif result.plan_id is not None:
            emit(PlanEvent(plan=plans_out(session, [session.get(Plan, result.plan_id)])[0]))
        elif result.final_text:
            emit(AnswerEvent(text=result.final_text))
        emit(DoneEvent(outcome=done_outcome(body.kind, result.outcome, result.final_text),
                       steps=result.steps, input_tokens=result.input_tokens,
                       output_tokens=result.output_tokens, latency_ms=result.latency_ms))


def run_job(r: redis.Redis, run_id: str, uid: str, handle: str, body: RunIn,
            guest_id: str | None = None) -> None:
    """The background job: run_steps, with every failure turned into a closing "error"
    event (so the browser never waits for nothing), and the lock always freed.
    `uid` is the owner: an account's uid, or guest_owner(guest_id) for a guest."""
    from cf_coach.agent.tools import ToolError

    def emit(event: Event) -> None:
        push_event(r, run_id, event)

    try:
        run_steps(r, handle, body, emit, guest_id, run_id=run_id, owner=uid)
    except ToolError as e:               # e.g. an avoid tag that doesn't exist
        emit(ErrorEvent(error=ErrorBody(code="validation", message=str(e))))
    except Exception:
        log.exception("run %s crashed", run_id)
        emit(ErrorEvent(error=ErrorBody(code="internal",
                                        message="something went wrong on our side")))
    finally:
        r.delete(lock_key(uid))

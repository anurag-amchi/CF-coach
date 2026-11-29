"""/api/runs routes (slices 6, 4c-2): start an agent run, then stream its events.

    POST /api/runs                  -> 202 {"run_id": "r_...", "events_url": ".../events"}
    GET  /api/runs/{run_id}/events  -> text/event-stream: step... then plan or answer, then done

The browser opens events_url with EventSource (a GET that keeps the connection open).
The job and the Redis stream behind it are in run_job.py; the worker process runs it
(cf_coach/worker.py, #68).

Who may start a run:
  account  for its own handle: "plan", "question", or "adjust" (with plan_id = its
           current plan; the run changes that plan and saves the result, #72)
  guest    any synced handle, kind "plan" only, one per IP per day; the plan goes to the
           guest's Redis slot (guest.py), and the guest cookie is set here if missing

Try it:  uv run python -m cf_coach.api.app, POST /api/runs, then open events_url
Design reasons: docs/decisions.md #63 (runs), #65 (guest runs).
"""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import StreamingResponse

from cf_coach import worker
from cf_coach.api import budget, guest, run_job
from cf_coach.api.auth import AUTH_ERRORS, OptionalAccount, SignedIn
from cf_coach.api.common import ApiError, DbSession, RedisConn, synced_user
from cf_coach.api.contract import ErrorOut, RunCreatedOut, RunIn, RunOut
from cf_coach.api.guest import GuestCookie
from cf_coach.api.plans import account_handle, load_plans

router = APIRouter(prefix="/api/runs", tags=["runs"])

RUN_ERRORS = {**AUTH_ERRORS, 409: {"model": ErrorOut}, 429: {"model": ErrorOut},
              503: {"model": ErrorOut}}
BUSY = "you already have a run going; wait for it to finish"


def created(run_id: str) -> RunCreatedOut:
    return RunCreatedOut(run_id=run_id, events_url=f"/api/runs/{run_id}/events")


def caller(me: SignedIn | None, guest_id: str | None) -> str | None:
    """Who is asking, as a run owner: the account's uid, the guest's owner name, or None."""
    if me is not None:
        return me.account.uid
    return guest.guest_owner(guest_id) if guest.valid_guest_id(guest_id) else None


@router.post("", status_code=202, responses=RUN_ERRORS)
def post_run(body: RunIn, me: OptionalAccount, session: DbSession, r: RedisConn,
             request: Request, response: Response,
             guest_id: GuestCookie = None) -> RunCreatedOut:
    if me is None:
        return post_guest_run(body, session, r, request, response, guest_id)
    own = account_handle(me)
    if body.handle.lower() != own.lower():
        raise ApiError(422, "validation", f"you can only plan for your own handle ({own})")
    budget.check_run_budget(session, me.account.uid, False, datetime.now(timezone.utc))
    if body.kind == "adjust":
        # only the plan on the page right now; a stale tab would change an old plan
        current = load_plans(session, own, active_only=True, limit=1)
        if not current or str(current[0].id) != body.plan_id:
            raise ApiError(404, "not_found", "that isn't your current plan; reload the page")
    handle = synced_user(session, own).handle          # 404 if never synced; CF's spelling
    run_id = run_job.start_run(r, me.account.uid, handle, body.kind)
    if run_id is None:
        raise ApiError(409, "run_in_progress", BUSY)
    worker.enqueue(r, "run", run_id=run_id, owner=me.account.uid, handle=handle,
                   body=body.model_dump())
    return created(run_id)


def post_guest_run(body: RunIn, session, r, request: Request, response: Response,
                   guest_id: str | None) -> RunCreatedOut:
    """A guest's run. The checks run cheapest first, and the daily slot is taken last,
    so a request that fails for another reason doesn't use up the guest's plan."""
    if body.kind != "plan":
        raise ApiError(401, "sign_in_required", "sign in to ask questions")
    handle = synced_user(session, body.handle).handle  # 404 if never synced
    if not guest.valid_guest_id(guest_id):
        guest_id = guest.new_guest_id()                # first visit (or a cookie we didn't make)
    owner = guest.guest_owner(guest_id)
    now = datetime.now(timezone.utc)
    budget.check_run_budget(session, owner, True, now)  # before the slot: a refusal costs none
    ip = guest.client_ip(request.client.host if request.client else None,
                         request.headers.get("x-forwarded-for"), guest.trusted_proxy_hops())
    retry_after = guest.take_guest_slot(r, ip, now)
    if retry_after is not None:
        raise ApiError(429, "guest_limit",
                       "guests can make one plan a day; sign in to make more",
                       retry_after_s=retry_after)
    run_id = run_job.start_run(r, owner, handle, body.kind)
    if run_id is None:
        guest.give_back_guest_slot(r, ip, now)         # nothing started: don't count it
        raise ApiError(409, "run_in_progress", BUSY)
    guest.set_guest_cookie(response, guest_id)         # set or refresh, before the run saves
    worker.enqueue(r, "run", run_id=run_id, owner=owner, handle=handle,
                   body=body.model_dump(), guest_id=guest_id)
    return created(run_id)


@router.get("/{run_id}/events", responses={**AUTH_ERRORS, 200: {
        "content": {"text/event-stream": {}},
        "description": "RunEvent frames: step..., then plan or answer, then done or error"}})
def get_run_events(run_id: str, me: OptionalAccount, r: RedisConn,
                   guest_id: GuestCookie = None,
                   last_event_id: Annotated[str | None, Header()] = None) -> StreamingResponse:
    # Someone else's run is a 404 too: don't confirm that the id exists. Same for a
    # caller with neither a session nor a guest cookie.
    who = caller(me, guest_id)
    if who is None or run_job.run_owner(r, run_id) != who:
        raise ApiError(404, "not_found", "no such run")
    return StreamingResponse(
        run_job.event_frames(r, run_id, last_id=last_event_id or "0"),
        media_type="text/event-stream",
        # no-cache: never store the stream. no-transform: proxies must not re-encode it;
        # Next's /api rewrite gzips responses, and gzip held every frame until the run
        # ended (#80). X-Accel-Buffering: tell nginx-style proxies to pass each frame on
        # at once instead of collecting the whole response.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


# ---------- the trace (slice 9a) ----------

def load_trace_row(session, run_id: str):
    """The agent_runs row of a web run, or None. (Tests replace it.)"""
    from sqlalchemy import select

    from cf_coach.db.models import AgentRun
    return session.scalar(select(AgentRun).where(AgentRun.web_run_id == run_id))


@router.get("/{run_id}", responses=AUTH_ERRORS)
def get_run(run_id: str, session: DbSession, me: OptionalAccount,
            guest_id: GuestCookie = None) -> RunOut:
    """"How this plan was made": each tool step and the run's cost, from Postgres, so it
    still works after the run's Redis keys have expired. Only the run's owner may read
    it; anyone else (or a run that is still going) gets 404. A showcase run (#90) is
    public: the landing page replays it for visitors with no cookie."""
    from cf_coach.api.showcase import SHOWCASE_OWNER
    who = caller(me, guest_id)
    row = load_trace_row(session, run_id)
    if row is None or (row.owner != SHOWCASE_OWNER and (who is None or row.owner != who)):
        raise ApiError(404, "not_found", "no such run (or it hasn't finished yet)")
    return run_job.trace_out(run_id, row.kind or "plan", row.created_at, row.steps,
                             row.outcome, row.input_tokens, row.output_tokens, row.latency_ms,
                             row.llm_calls or 0)

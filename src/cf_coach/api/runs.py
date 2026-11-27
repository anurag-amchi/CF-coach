"""/api/runs routes (slice 6): start an agent run, then stream its events.

    POST /api/runs                  -> 202 {"run_id": "r_...", "events_url": ".../events"}
    GET  /api/runs/{run_id}/events  -> text/event-stream: step... then plan or answer, then done

The browser opens events_url with EventSource (a GET that keeps the connection open).
The job and the Redis stream behind it are in run_job.py.

For now only a signed-in account can start a run, for its own handle, and only kind
"plan" or "question". Guests come in slice 4c (contract: guest_ok, plan only, 1 per IP
per day), "adjust" in slice 9 (it needs the saved plan fed back to the model).

Try it:  uv run python -m cf_coach.api.app, sign in, POST /api/runs, then open events_url
Design reasons: docs/decisions.md #63.
"""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header
from fastapi.responses import StreamingResponse

from cf_coach.api import run_job
from cf_coach.api.auth import AUTH_ERRORS, CurrentAccount
from cf_coach.api.common import ApiError, DbSession, RedisConn, synced_user
from cf_coach.api.contract import ErrorOut, RunCreatedOut, RunIn
from cf_coach.api.plans import account_handle

router = APIRouter(prefix="/api/runs", tags=["runs"])

RUN_ERRORS = {**AUTH_ERRORS, 409: {"model": ErrorOut}}


@router.post("", status_code=202, responses=RUN_ERRORS)
def post_run(body: RunIn, me: CurrentAccount, session: DbSession, r: RedisConn,
             background: BackgroundTasks) -> RunCreatedOut:
    if body.kind == "adjust":
        raise ApiError(422, "validation", "adjusting a plan isn't available yet")
    own = account_handle(me)
    if body.handle.lower() != own.lower():
        raise ApiError(422, "validation", f"you can only plan for your own handle ({own})")
    handle = synced_user(session, own).handle          # 404 if never synced; CF's spelling
    run_id = run_job.start_run(r, me.account.uid, handle, body.kind)
    if run_id is None:
        raise ApiError(409, "run_in_progress", "you already have a run going; wait for it to finish")
    background.add_task(run_job.run_job, r, run_id, me.account.uid, handle, body)
    return RunCreatedOut(run_id=run_id, events_url=f"/api/runs/{run_id}/events")


@router.get("/{run_id}/events", responses={**AUTH_ERRORS, 200: {
        "content": {"text/event-stream": {}},
        "description": "RunEvent frames: step..., then plan or answer, then done or error"}})
def get_run_events(run_id: str, me: CurrentAccount, r: RedisConn,
                   last_event_id: Annotated[str | None, Header()] = None) -> StreamingResponse:
    # Someone else's run is a 404 too: don't confirm that the id exists.
    if run_job.run_owner(r, run_id) != me.account.uid:
        raise ApiError(404, "not_found", "no such run")
    return StreamingResponse(
        run_job.event_frames(r, run_id, last_id=last_event_id or "0"),
        media_type="text/event-stream",
        # no-cache: never store the stream; X-Accel-Buffering: tell nginx-style proxies
        # to pass each frame on at once instead of collecting the whole response
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

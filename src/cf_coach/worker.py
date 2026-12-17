"""The job worker (slice 8a): runs syncs and agent runs outside the API process.

    API process                         worker process (this file)
    POST .../sync  -> enqueue("sync")   BLPOP jobs:queue -> run_sync(handle)
    POST /api/runs -> enqueue("run")    BLPOP jobs:queue -> run_job(run_id, ...)

The queue is a Redis list: RPUSH adds a job at the tail, BLPOP takes the oldest from
the head, waiting (blocking) until one arrives. Each job goes to exactly one worker, so
several workers can share the queue (run more of them to do more jobs at once).

Why a separate process: before this, jobs were FastAPI BackgroundTasks, which run inside
the API process. A deploy or crash of the API killed them halfway, and each running
agent run held one of the API's threads. Now the API only answers requests.

The job functions are the same as before (sync_job.run_sync, run_job.run_job), and they
already turn every failure into a status or a closing event and free their locks.

Once a day (UTC) a worker also refreshes the problemset (slice 8b): new contests'
problems, and ratings CF adds days after a contest. Without it, find_problems never sees
anything newer than the last refresh, and new problems stay unrated (never picked).

Run it:  uv run python -m cf_coach.worker     (next to: uv run python -m cf_coach.api.app)
Design reasons: docs/decisions.md #68 (the queue), #69 (the daily refresh),
#90 + #119 (the weekly showcase plans and their retry).
"""

import json
import logging
import time
from datetime import datetime, timezone

import redis

log = logging.getLogger("cf_coach.worker")

QUEUE = "jobs:queue"
WAIT_S = 5          # one BLPOP waits this long, then loops (so Ctrl+C is noticed)
REFRESH_DONE_S = 2 * 86400    # "today's refresh is queued": kept past the end of the day
REFRESH_RETRY_S = 3600        # after a failed refresh, try again in an hour


def refresh_key(now: datetime) -> str:
    return f"problemset:refreshed:{now.date().isoformat()}"


def problemset_refresh_due(r: redis.Redis, now: datetime) -> bool:
    """True once per UTC day, for one worker only: SET NX succeeds for the first caller
    of the day and fails for every other worker and every later loop."""
    return bool(r.set(refresh_key(now), "queued", nx=True, ex=REFRESH_DONE_S))


SHOWCASE_DONE_S = 8 * 86400    # "this week's showcase refresh is queued": kept past the week
SHOWCASE_RETRY_S = 86400       # after a failed one, try again tomorrow. Not in an hour like the
                               # problemset: a run that fails halfway has spent tokens (#119)


def showcase_key(now: datetime) -> str:
    year, week, _ = now.isocalendar()
    return f"showcase:refreshed:{year}-W{week:02d}"


def showcase_due(r: redis.Redis, now: datetime) -> bool:
    """True once per ISO week (Monday to Sunday, UTC), for one worker only: the same SET NX
    trick as the daily problemset refresh. ~7k tokens per showcase handle (#90)."""
    return bool(r.set(showcase_key(now), "queued", nx=True, ex=SHOWCASE_DONE_S))


def enqueue(r: redis.Redis, kind: str, **args) -> None:
    """Add a job at the tail of the queue. args must be JSON-ready (str, int, dict...)."""
    r.rpush(QUEUE, json.dumps({"kind": kind, "args": args, "queued_at": time.time()}))


def dispatch(r: redis.Redis, job: dict) -> None:
    """Run one job by its kind. Imports are inside, so the worker starts fast and the
    API (which imports enqueue) doesn't load the agent code."""
    kind, args = job["kind"], job["args"]
    if kind == "sync":
        from cf_coach.api.sync_job import run_sync
        run_sync(r, args["handle"])
    elif kind == "run":
        from cf_coach.api.contract import RunIn
        from cf_coach.api.run_job import run_job
        run_job(r, args["run_id"], args["owner"], args["handle"],
                RunIn.model_validate(args["body"]), args.get("guest_id"))
    elif kind == "problemset":
        refresh_problemset(r)
    elif kind == "showcase":
        refresh_showcase(r, args["handle"])
    else:
        log.error("unknown job kind %r: dropped", kind)


def refresh_problemset(r: redis.Redis) -> None:
    """The daily job. On failure (CF down) the day's key is shortened to an hour, so a
    worker queues it again then, instead of every 5 s or not until tomorrow."""
    from cf_coach.sync.sync import sync_problemset
    now = datetime.now(timezone.utc)
    started = time.monotonic()
    try:
        n = sync_problemset()
    except Exception:
        log.exception("problemset refresh failed; retrying in %d s", REFRESH_RETRY_S)
        r.set(refresh_key(now), "failed", ex=REFRESH_RETRY_S)
        return
    r.set(refresh_key(now), "done", ex=REFRESH_DONE_S)
    log.info("problemset refreshed: %d problems in %.1f s", n, time.monotonic() - started)


def refresh_showcase(r: redis.Redis, handle: str) -> None:
    """One handle's weekly job. If it ends without a current plan, the week's key is
    shortened to a day, so every handle is queued again tomorrow; the ones that worked are
    kept (showcase.is_recent) and cost nothing."""
    from cf_coach.api.showcase import make_showcase
    try:
        ok = make_showcase(r, handle)
    except Exception:
        log.exception("showcase %s failed", handle)
        ok = False
    if not ok:
        log.warning("showcase %s: not refreshed; trying again in %d h", handle,
                    SHOWCASE_RETRY_S // 3600)
        r.set(showcase_key(datetime.now(timezone.utc)), "failed", ex=SHOWCASE_RETRY_S)


def run_one(r: redis.Redis, wait_s: int = WAIT_S) -> str | None:
    """Wait up to wait_s for a job and run it. Returns its kind, or None if none came.
    (Real Redis: wait_s=0 would mean "wait forever", so the loop never passes 0.)"""
    got = r.blpop([QUEUE], timeout=wait_s)
    if got is None:
        return None
    _, raw = got
    try:
        job = json.loads(raw)
        waited = time.time() - job.get("queued_at", time.time())
        log.info("job %s %s (queued %.1f s ago)", job["kind"],
                 job["args"].get("handle", ""), waited)
        dispatch(r, job)
        return job["kind"]
    except Exception:
        # a bad job must not stop the worker; the job functions already catch their own
        # failures, so this is only a malformed job or a bug in dispatch
        log.exception("job failed: %s", str(raw)[:200])
        return "failed"


def main() -> None:
    from cf_coach.api.common import get_redis

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    r = get_redis()
    log.info("worker started, waiting on %s", QUEUE)
    try:
        while True:
            try:
                # checked between jobs (at least every WAIT_S); queued, so it waits its turn
                now = datetime.now(timezone.utc)
                if problemset_refresh_due(r, now):
                    enqueue(r, "problemset")
                if showcase_due(r, now):
                    from cf_coach.api.showcase import showcase_handles
                    for handle in showcase_handles():
                        enqueue(r, "showcase", handle=handle)
                run_one(r)
            except redis.RedisError as e:
                # Redis restarted or the network blinked: wait and try again instead of
                # dying (a dead worker means every job just sits in the queue)
                log.warning("redis unavailable (%s); retrying in %d s", e, WAIT_S)
                time.sleep(WAIT_S)
    except KeyboardInterrupt:
        log.info("worker stopped")


if __name__ == "__main__":
    main()

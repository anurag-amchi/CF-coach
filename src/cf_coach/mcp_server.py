"""MCP server: CF Coach's tools for any MCP client (Claude Desktop, Claude Code, an IDE).

    uv run python -m cf_coach.mcp_server          # stdio: the client starts it, one per client

The client's model does the planning; our code still enforces every rule, exactly as for the
built-in agent: problems only from what a tool offered, no running contests, no *special
rounds, the band, the count / focus / week rules, and save_plan saves only the plan that
validate_plan approved. Design reasons: docs/decisions.md #123.

- Every tool takes `handle` (any handle; start_plan syncs it from Codeforces).
- One ToolContext per handle, kept 30 minutes from its start_plan (or first use); after that
  the next call starts a fresh one. start_plan always starts a fresh one with its limits.
- Plans go to the same `plans` table as the CLI and the website, marked made_by = "mcp".
- stdout carries the MCP protocol, so anything our code prints goes to stderr instead.
"""

import contextlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from sqlalchemy.orm import Session

from cf_coach.agent.loop import pick_week, run_tool, user_message
from cf_coach.agent.request import EMPTY, PlanRequest, plan_limits
from cf_coach.agent.schemas import PlanConstraints, PlanItem
from cf_coach.agent.tools import (
    TOOL_FUNCTIONS,
    DbPlanStore,
    ToolContext,
    ToolError,
    all_tags,
    check_tags,
)

CONTEXT_TTL = timedelta(minutes=30)

INSTRUCTIONS = """CF Coach: practice plans for a Codeforces handle, from the user's own history.
To make a plan: call start_plan first (it syncs the handle and returns the rules and, for a
week with no focus tags, the problems to choose from), then find_problems / get_upsolve_backlog
if needed, then validate_plan with your items, fix any errors it lists, then save_plan.
A plan may only use problem ids a tool returned. For questions, use get_tag_profile,
get_upsolve_backlog, get_progress_since and find_problems; no start_plan needed."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Slot:
    ctx: ToolContext
    started: datetime


class Contexts:
    """One ToolContext per handle (lower-cased), each with its own database session.

    `open_session` and `clock` are parameters so tests can pass fakes."""

    def __init__(self, open_session: Callable[[], Session], clock: Callable[[], datetime] = utc_now,
                 ttl: timedelta = CONTEXT_TTL):
        self.open_session, self.clock, self.ttl = open_session, clock, ttl
        self.slots: dict[str, Slot] = {}

    def start(self, handle: str, limits: dict) -> ToolContext:
        """A fresh context with these limits (plan_limits(...)): replaces any old one."""
        self.drop(handle)
        session = self.open_session()
        now = self.clock()
        ctx = ToolContext(handle, session, now, plan_store=DbPlanStore(session), made_by="mcp",
                          **limits)
        self.slots[handle.lower()] = Slot(ctx, now)
        return ctx

    def get(self, handle: str) -> ToolContext:
        """The handle's context if it is younger than the TTL, else a fresh default one."""
        slot = self.slots.get(handle.lower())
        if slot is not None and self.clock() - slot.started < self.ttl:
            return slot.ctx
        return self.start(handle, plan_limits(EMPTY))

    def drop(self, handle: str) -> None:
        slot = self.slots.pop(handle.lower(), None)
        if slot is not None:
            slot.ctx.session.close()


def call_tool(ctx: ToolContext, name: str, args: dict) -> dict:
    """One of the agent's tools, through the agent's own run_tool: the same argument checks,
    the same {"error": ...} for mistakes the model can fix. Ends the session's transaction
    after every call, so nothing stays open between calls."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            return json.loads(run_tool(name, json.dumps(args, default=str), ctx, TOOL_FUNCTIONS))
    finally:
        ctx.session.close()


def sync_handle(handle: str, now: datetime) -> str:
    """Sync the handle from Codeforces and refresh its tag skills, as the CLI does.
    Returns CF's spelling of the handle."""
    from cf_coach.analytics.tag_profile import refresh_tag_skills
    from cf_coach.sync.sync import sync_user
    with contextlib.redirect_stdout(sys.stderr):
        handle = sync_user(handle)["handle"]
        refresh_tag_skills(handle, now)
    return handle


def start_plan(contexts: Contexts, handle: str, count: int | None = None,
               hours: int | None = None, focus_tags: list[str] | None = None,
               avoid_tags: list[str] | None = None,
               difficulty: Literal["easier", "normal", "harder"] | None = None,
               backlog: int | None = None,
               sync: Callable[[str, datetime], str] = sync_handle) -> dict:
    """Sync, fix the plan's limits, load the profile, and (no focus tags) pick the week."""
    handle = sync(handle, contexts.clock())
    focus, avoid = list(focus_tags or []), list(avoid_tags or [])
    request = PlanRequest(intent="plan", count=count, hours=hours, focus_tags=focus,
                          avoid_tags=avoid, difficulty=difficulty, running_contest=False,
                          backlog=backlog, new_count=None)     # count is the total here
    ctx = contexts.start(handle, plan_limits(request))
    try:
        with contextlib.redirect_stdout(sys.stderr):
            check_tags(focus + avoid, all_tags(ctx.problems()))    # a typo -> ToolError now
            profile_json = run_tool("get_tag_profile", "{}", ctx, TOOL_FUNCTIONS)
            week = []
            if not ctx.focus_tags and not ctx.backlog_count:
                _, found = pick_week(ctx, profile_json, TOOL_FUNCTIONS)
                week = [json.loads(f) for f in found]
            rules = user_message("", ctx.user_constraints, ctx.difficulty, ctx.count,
                                 ctx.focus_tags, "plan", ctx.tag_quota or None,
                                 ctx.tag_gaps or None, ctx.week_new, week_floor=ctx.week_floor,
                                 backlog=ctx.backlog_count)
    except ToolError as e:
        contexts.drop(handle)
        return {"error": str(e)}
    finally:
        ctx.session.close()
    return {"handle": handle, "rules": rules.strip(),
            # the same rules as data: tag -> how many problems, and the gap of each
            "week": {"count": ctx.tag_quota, "gaps": ctx.tag_gaps},
            "profile": json.loads(profile_json), "week_problems": week}


def build_server(contexts: Contexts) -> MCPServer:
    """The MCP server with start_plan + the agent's 6 tools, each taking `handle`.
    The parameters mirror the agent's Pydantic input models (a test keeps them in step)."""
    server = MCPServer(name="cf-coach", instructions=INSTRUCTIONS)

    def tool(fn: Callable[..., Any], description: str, read_only: bool = True) -> None:
        from mcp.types import ToolAnnotations
        server.add_tool(fn, name=fn.__name__, description=description,
                        annotations=ToolAnnotations(readOnlyHint=read_only))

    def start_plan_tool(handle: str, count: int | None = None, hours: int | None = None,
                        focus_tags: list[str] | None = None, avoid_tags: list[str] | None = None,
                        difficulty: Literal["easier", "normal", "harder"] | None = None,
                        backlog: int | None = None) -> dict:
        return start_plan(contexts, handle, count, hours, focus_tags, avoid_tags, difficulty,
                          backlog)
    start_plan_tool.__name__ = "start_plan"

    def get_tag_profile(handle: str) -> dict:
        return call_tool(contexts.get(handle), "get_tag_profile", {})

    def get_upsolve_backlog(handle: str, limit: int = 10) -> dict:
        return call_tool(contexts.get(handle), "get_upsolve_backlog", {"limit": limit})

    def find_problems(handle: str, tag: str | None = None,
                      strategy: Literal["weakness_first", "contest_prep"] = "weakness_first",
                      avoid_tags: list[str] | None = None, count: int = 10) -> dict:
        return call_tool(contexts.get(handle), "find_problems",
                         {"tag": tag, "strategy": strategy, "avoid_tags": avoid_tags or [],
                          "count": count})

    def get_progress_since(handle: str, since: date) -> dict:
        return call_tool(contexts.get(handle), "get_progress_since", {"since": since})

    def validate_plan(handle: str, items: list[PlanItem],
                      constraints: PlanConstraints | None = None) -> dict:
        return call_tool(contexts.get(handle), "validate_plan",
                         {"items": [i.model_dump() for i in items],
                          "constraints": (constraints or PlanConstraints()).model_dump()})

    def save_plan(handle: str) -> dict:
        return call_tool(contexts.get(handle), "save_plan", {})

    tool(start_plan_tool, "Start a plan for a Codeforces handle: syncs it, fixes the limits "
         "(count, hours, focus/avoid tags, difficulty, how many from the upsolve backlog), returns the rules, the tag profile and, "
         "when there are no focus tags, the week's problems. Call it before planning.",
         read_only=False)
    from cf_coach.agent.schemas import TOOLS
    for fn in (get_tag_profile, get_upsolve_backlog, find_problems, get_progress_since,
               validate_plan):
        tool(fn, TOOLS[fn.__name__][0])
    tool(save_plan, TOOLS["save_plan"][0], read_only=False)
    return server


def main() -> None:
    from cf_coach.db.session import get_engine
    build_server(Contexts(lambda: Session(get_engine()))).run("stdio")


if __name__ == "__main__":
    main()

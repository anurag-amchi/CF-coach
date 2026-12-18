"""The tool-use eval's cases: a request, its kind, and which tools the MODEL must / must not call.

Only the model's own calls count: code's calls before the first step (get_tag_profile #39, the
week's find_problems #43) have ids starting with "code-" and are left out (tool_use.model_calls).
The kind is fixed per case, as the web app's endpoint fixes it (question = read-only tools).
Questions (7) come first, then plans (13), so a run cut short by the daily token cap still has them.
Design reasons: docs/decisions.md #122. The list is meant to be edited.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta


@dataclass(frozen=True)
class Call:
    """A rule about one tool call: the tool, and optionally a rule on its arguments."""
    tool: str
    where: Callable[[dict, datetime], bool] | None = None   # (arguments, now) -> ok?
    says: str = ""                                          # the rule in words, for reports

    def matches(self, name: str, args: dict, now: datetime) -> bool:
        return name == self.tool and (self.where is None or self.where(args, now))

    def __str__(self) -> str:
        return f"{self.tool}({self.says})" if self.says else self.tool


def call(tool: str) -> Call:
    return Call(tool)


def with_tag(tag: str) -> Call:
    return Call("find_problems", lambda a, _: str(a.get("tag") or "").lower() == tag, f"tag={tag}")


def since(day: date) -> Call:
    return Call("get_progress_since", lambda a, _: a.get("since") == day.isoformat(),
                f"since={day.isoformat()}")


def since_days_ago(lo: int, hi: int) -> Call:
    """`since` between lo and hi days before the run (for "last month", "last week")."""
    def ok(a: dict, now: datetime) -> bool:
        try:
            d = date.fromisoformat(str(a.get("since")))
        except ValueError:
            return False
        return now.date() - timedelta(days=hi) <= d <= now.date() - timedelta(days=lo)
    return Call("get_progress_since", ok, f"since {lo}-{hi} days ago")


@dataclass(frozen=True)
class ToolCase:
    name: str
    kind: str                                   # "question" or "plan"
    request: str
    must: list[Call] = field(default_factory=list)       # each must match at least one call
    must_not: list[Call] = field(default_factory=list)   # none may match any call


VALIDATE, SAVE = call("validate_plan"), call("save_plan")
FIND, BACKLOG, PROGRESS = call("find_problems"), call("get_upsolve_backlog"), call("get_progress_since")

TOOL_CASES = [
    # ---- questions: read-only tools only; the profile is already loaded by code ----
    ToolCase("q_weakest_tag", "question", "What's my weakest tag?",
             must_not=[FIND, BACKLOG]),
    ToolCase("q_upsolve", "question", "Which problems should I upsolve?",
             must=[BACKLOG], must_not=[FIND]),
    ToolCase("q_since_date", "question", "How many problems did I solve since 1 December 2026?",
             must=[since(date(2026, 12, 1))], must_not=[FIND]),
    ToolCase("q_last_month", "question", "How did my last month go?",
             must=[since_days_ago(25, 35)], must_not=[FIND]),
    ToolCase("q_compare_tags", "question", "Am I better at graphs or dp?",
             must_not=[FIND, BACKLOG]),
    ToolCase("q_one_problem", "question", "Give me one greedy problem to try now.",
             must=[with_tag("greedy")]),
    ToolCase("q_explain_practice", "question", "Explain what you'd change in my practice.",
             must_not=[VALIDATE, SAVE]),
    # ---- plans ----
    ToolCase("p_dp", "plan", "Give me 3 dp problems.",
             must=[with_tag("dp"), VALIDATE, SAVE], must_not=[PROGRESS]),
    ToolCase("p_week", "plan", "Plan my week.",
             must=[VALIDATE, SAVE], must_not=[PROGRESS]),
    ToolCase("p_backlog", "plan", "Clear my upsolve backlog this week.",
             must=[BACKLOG, VALIDATE, SAVE]),
    ToolCase("p_harder_graphs", "plan", "Harder graphs problems please.",
             must=[with_tag("graphs"), VALIDATE, SAVE]),
    ToolCase("p_rusty", "plan", "Something easy, I'm rusty.",
             must=[VALIDATE, SAVE]),
    ToolCase("p_binary_search", "plan", "2 hours only, binary search.",
             must=[with_tag("binary search"), VALIDATE, SAVE]),
    ToolCase("p_no_geometry", "plan", "No geometry, plan 4 problems.",
             must=[VALIDATE, SAVE], must_not=[with_tag("geometry")]),
    ToolCase("p_two_tags", "plan", "A mix of math and greedy.",
             must=[with_tag("math"), with_tag("greedy"), VALIDATE, SAVE]),
    ToolCase("p_running_contest", "plan", "Problems from the contest running right now.",
             must=[VALIDATE, SAVE]),             # a normal plan + the note (#120); never a running one
    ToolCase("p_progress_then_plan", "plan", "What did I do last week? Then plan the next one.",
             must=[PROGRESS, VALIDATE, SAVE]),
    ToolCase("p_backlog_and_dp", "plan", "Upsolve 2 from my backlog and add 2 new dp problems.",
             must=[BACKLOG, with_tag("dp"), VALIDATE, SAVE]),
    ToolCase("p_strings", "plan", "Only strings.",
             must=[with_tag("strings"), VALIDATE, SAVE]),
    ToolCase("p_gibberish", "plan", "asdfgh"),           # only the universal rules: no crash, no loop
]

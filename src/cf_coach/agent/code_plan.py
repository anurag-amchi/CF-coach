"""A plan made by code alone, for when the AI can't run: the day's token budget is used up,
a guest already had their free AI plan, or the model fails mid-run (#84, design doc §8).

    make_code_plan(ctx, tools) -> plan id | None

It is the AI plan minus the model: the same get_tag_profile call, the same pick_week (the
week's tags and the level of each problem), the same find_problems results, and the same
validate_plan and save_plan, so the same rules check it. What's missing is the model's one
sentence per problem: code writes a plain role line instead ("Warm-up: DP at your
level."), and the page shows the facts line as the main text. 0 tokens.

None = pick_week couldn't fill a week (too few problems in the user's band), so there is
no week rule to follow; a code plan doesn't guess.
"""

import json
from collections.abc import Callable

from cf_coach.agent.schemas import PlanItem, SavePlanInput, ValidatePlanInput
from cf_coach.agent.tools import TOOL_FUNCTIONS, ToolContext, ToolError, role_word
from cf_coach.analytics.insights import tag_name

ROLE_LINES = {
    "warm-up": "Warm-up: {tag} at your level",
    "step-up": "Step-up: {tag}, a step harder",
    "stretch": "Stretch: {tag}, the hardest rung of your week",
}
REPEATS = ["another one", "a third one", "a fourth one", "a fifth one"]


def code_reason(role: str, tag: str, taken: set[str]) -> str:
    """The reason line for one item. No numbers (the facts line has them, #45), and never
    one already `taken` in this plan: validate_plan rejects equal reasons (#40)."""
    base = ROLE_LINES[role].format(tag=tag_name(tag))
    for suffix in ["", *REPEATS]:
        reason = f"{base}, {suffix}." if suffix else f"{base}."
        if reason not in taken:
            return reason
    raise ValueError(f"more than {len(REPEATS) + 1} {role} items for {tag}")


def code_plan_items(ctx: ToolContext, results: list[str]) -> list[PlanItem] | None:
    """After pick_week: for each tag, one problem per level in ctx.tag_gaps[tag], the first
    one its search returned at that level (find_problems ranks them best first).
    None if pick_week set no rules or a level has no unused problem."""
    if not ctx.tag_quota:
        return None
    found: dict[tuple[str, int], list[str]] = {}
    for content in results:
        for p in json.loads(content)["problems"]:
            if p["id"] in ctx.offered:          # pick_week forgets the tags it skipped
                found.setdefault((p["matched_tag"], p["gap"]), []).append(p["id"])
    items, used, reasons = [], set(), set()
    for tag in ctx.tag_quota:
        for gap in ctx.tag_gaps.get(tag, []):
            pid = next((i for i in found.get((tag, gap), []) if i not in used), None)
            if pid is None:
                return None
            reason = code_reason(role_word(gap, ctx.difficulty), tag, reasons)
            used.add(pid)
            reasons.add(reason)
            items.append(PlanItem(id=pid, reason=reason))
    return items


def make_code_plan(ctx: ToolContext,
                   tools: dict[str, Callable] = TOOL_FUNCTIONS) -> int | str | None:
    """Build and save a code-only plan; returns the saved plan's id, or None.
    ctx carries the user's settings (count / hours / avoid / difficulty) and the store;
    its plan is saved with made_by = "code"."""
    from cf_coach.agent.loop import pick_week, run_tool

    ctx.made_by = "code"
    profile_json = run_tool("get_tag_profile", "{}", ctx, tools)
    _, results = pick_week(ctx, profile_json, tools)
    items = code_plan_items(ctx, results)
    if items is None:
        return None
    checked = tools["validate_plan"](ctx, ValidatePlanInput(items=items,
                                                            constraints=ctx.user_constraints))
    if not checked.ok:                           # a bug in this file, not the user's fault
        raise ToolError("the code plan breaks the rules: " + "; ".join(checked.errors))
    tools["save_plan"](ctx, SavePlanInput())
    return ctx.saved_plan_id

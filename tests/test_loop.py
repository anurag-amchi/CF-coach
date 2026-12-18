import json
from datetime import datetime, timezone

from cf_coach.agent.llm import LLMReply, ScriptedLLM, ToolCall, ToolCallRejected, scripted_reply
from cf_coach.agent.loop import (
    PROFILE_CALL_ID, READ_ONLY_TOOLS, SAVE_NUDGE, SEARCH_CALL_ID, allowed_tools, run_agent,
    run_tool, user_message,
)
from cf_coach.agent.schemas import (
    FindProblemsOut, PlanConstraints, ProblemOut, SavePlanOut, TagProfileOut, TagSkillOut,
    TOOL_SCHEMAS, ValidationOut,
)
from cf_coach.agent.tools import (
    RUNNING_CONTEST_NOTE, SavedConstraints, SavedItem, ToolContext, ToolError, plan_summary,
)
from cf_coach.analytics.selection import ProblemRow, Profile, measured_floor

NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def fake_profile(ctx, args):
    return TagProfileOut(rating=1400, tags=[])


SAVED_ITEM = SavedItem(id="2000B", contest_id=2000, idx="B", tag="dp", rating=1500, gap=100,
                       facts="f", reason="r")


def fake_save(ctx, args):
    ctx.saved_plan_id = 42
    ctx.saved_plan = (SavedConstraints(), [SAVED_ITEM])
    return SavePlanOut(plan_id=42, items=1)


def fake_impossible(ctx, args):
    raise ToolError("unknown tag(s) ['DP']")


def fake_crash(ctx, args):
    raise ConnectionError("database is down")


FAKE_TOOLS = {"get_tag_profile": fake_profile, "save_plan": fake_save,
              "find_problems": fake_impossible, "get_upsolve_backlog": fake_crash}
PLAN = json.dumps({"items": [{"id": "2000B", "reason": "r"}]})


def call(name, args="{}", id="c1"):
    return ToolCall(id, name, args)


def run(replies, max_steps=10, start_with_profile=False, intent="plan"):
    """Most tests switch the code-side profile call off, so the messages are only the model's."""
    llm = ScriptedLLM(replies)
    ctx = ToolContext("me", session=None, now=NOW, intent=intent)
    return run_agent(llm, ctx, "plan my week", max_steps=max_steps, tools=FAKE_TOOLS,
                     start_with_profile=start_with_profile), llm


def test_tool_result_goes_back_paired_with_its_call():
    result, llm = run([scripted_reply(calls=[call("get_tag_profile")]), scripted_reply("done")])
    roles = [m["role"] for m in result.messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    tool_msg = result.messages[3]
    assert tool_msg["tool_call_id"] == "c1"
    assert json.loads(tool_msg["content"]) == {"rating": 1400, "tags": []}
    assert (result.outcome, result.final_text, result.steps) == ("no_plan", "done", 2)
    assert llm.seen[1][-1] == tool_msg            # the 2nd LLM call saw the result


def test_system_prompt_has_todays_date():
    result, _ = run([scripted_reply("hi")])
    assert "Today is 2026-10-25" in result.messages[0]["content"]


def test_saving_a_plan_ends_the_run_with_a_code_written_summary():
    result, llm = run([scripted_reply(calls=[call("save_plan")]), scripted_reply("| a table |")])
    assert (result.outcome, result.plan_id) == ("saved", 42)
    assert result.steps == 1 and len(llm.seen) == 1          # no LLM call after the save
    assert result.final_text == plan_summary(SavedConstraints(), [SAVED_ITEM])
    assert result.messages[-1]["role"] == "tool"              # the save result is the last message


def test_the_closing_text_says_why_a_running_contest_was_not_used():
    def save(ctx, args):
        ctx.saved_plan_id = 42
        ctx.saved_plan = (SavedConstraints(asked_running_contest=True), [SAVED_ITEM])
        return SavePlanOut(plan_id=42, items=1)
    llm = ScriptedLLM([scripted_reply(calls=[call("save_plan")])])
    result = run_agent(llm, ToolContext("me", session=None, now=NOW), "the running contest",
                       tools={**FAKE_TOOLS, "save_plan": save}, start_with_profile=False)
    assert result.final_text == f"{plan_summary(SavedConstraints(), [SAVED_ITEM])} {RUNNING_CONTEST_NOTE}"


def fake_validate_ok(ctx, args):
    ctx.validated_plan = args
    return ValidationOut(ok=True, errors=[])


def run_with_validate(replies):
    llm = ScriptedLLM(replies)
    ctx = ToolContext("me", session=None, now=NOW)
    tools = {**FAKE_TOOLS, "validate_plan": fake_validate_ok}
    return run_agent(llm, ctx, "plan my week", tools=tools, start_with_profile=False), llm


def test_save_written_as_text_after_an_ok_validation_gets_one_nudge():
    result, llm = run_with_validate([
        scripted_reply(calls=[call("validate_plan", PLAN)]),
        scripted_reply(PLAN),                                  # the slip: the save as text
        scripted_reply(calls=[call("save_plan", id="c2")]),
    ])
    assert (result.outcome, result.plan_id, result.nudges, result.steps) == ("saved", 42, 1, 3)
    assert {"role": "user", "content": SAVE_NUDGE} in result.messages
    assert llm.seen[2][-1] == {"role": "user", "content": SAVE_NUDGE}   # the 3rd call saw it


def test_the_nudge_is_sent_only_once():
    result, _ = run_with_validate([
        scripted_reply(calls=[call("validate_plan", PLAN)]),
        scripted_reply(PLAN),
        scripted_reply("I won't save it."),
    ])
    assert (result.outcome, result.nudges, result.final_text) == ("no_plan", 1, "I won't save it.")


def test_a_refusal_without_an_ok_validation_is_not_nudged():
    result, _ = run_with_validate([scripted_reply("No problems are rated that high for you.")])
    assert (result.outcome, result.nudges, result.steps) == ("no_plan", 0, 1)


# ---------- code picks the week's tags and searches them first (decision #43) ----------

def week_profile(ctx, args):
    rows = [("dfs and similar", 3), ("geometry", 7), ("strings", 32), ("trees", 5), ("dp", 26)]
    return TagProfileOut(rating=1400, tags=[
        TagSkillOut(tag=t, skill=1400, attempts=a, abandon_rate=0.0) for t, a in rows])


def search_returning(per_tag):
    """A fake find_problems that returns `per_tag` problems for any tag."""
    def search(ctx, args):
        return FindProblemsOut(difficulty="normal", problems=[
            ProblemOut(id=f"{n}{args.tag[0].upper()}", name="x", rating=1400 + 100 * n,
                       tags=[args.tag], matched_tag=args.tag, tag_skill=1400, gap=100 * n,
                       score=1.0)
            for n in range(min(per_tag, args.count))])
    return search


def week_ctx(count=4, focus=(), problems=()):
    """No database: the problemset (for untried tags, #56), solved set and profile are given."""
    ctx = ToolContext("me", session=None, now=NOW, count=count, focus_tags=list(focus))
    ctx._problems, ctx._solved, ctx._profile = list(problems), set(), Profile(1400, {})
    return ctx


def run_week(per_tag, count=4, focus=(), profile=week_profile, problems=()):
    llm = ScriptedLLM([scripted_reply("ok")])
    ctx = week_ctx(count, focus, problems)
    tools = {**FAKE_TOOLS, "get_tag_profile": profile, "find_problems": search_returning(per_tag)}
    return run_agent(llm, ctx, "plan my week", tools=tools), ctx, llm


def test_a_week_with_no_tags_gets_its_tags_and_searches_from_code():
    result, ctx, llm = run_week(per_tag=3, count=4)
    assert ctx.tag_quota == {"geometry": 2, "strings": 1, "trees": 1}   # dfs: only 3 attempts
    assert ctx.tag_gaps == {"geometry": [0, 200], "strings": [0], "trees": [100]}
    assert "this week's tags and levels (your weakest with 5+ attempts; their problems are " \
           "loaded; pick each by its gap field): geometry warm-up (gap +0) and stretch " \
           "(gap +200), strings warm-up (gap +0), trees step-up (gap +100)" \
           in result.messages[1]["content"]
    searches = result.messages[4]["tool_calls"]
    assert [(c["id"], json.loads(c["function"]["arguments"])) for c in searches] == [
        (f"{SEARCH_CALL_ID}-1", {"tag": "geometry", "count": 6}),   # 2 per level x 3 levels
        (f"{SEARCH_CALL_ID}-2", {"tag": "strings", "count": 6}),
        (f"{SEARCH_CALL_ID}-3", {"tag": "trees", "count": 6})]
    assert [m["role"] for m in result.messages[5:8]] == ["tool"] * 3
    assert result.steps == 1 and llm.seen[0][-1] == result.messages[7]   # no LLM step spent


def test_a_heavy_solvers_week_counts_a_tag_after_2_percent_of_their_tries():
    """1,000 problems tried -> a tag needs 20 tries, as on the profile's cards (#85, #86):
    geometry (7) and trees (5) barely moved from the start value, so they don't count."""
    llm = ScriptedLLM([scripted_reply("ok")])
    ctx = week_ctx(count=3)
    ctx._profile = Profile(1400, {}, attempted=1000)
    tools = {**FAKE_TOOLS, "get_tag_profile": week_profile, "find_problems": search_returning(3)}
    result = run_agent(llm, ctx, "plan my week", tools=tools)
    assert ctx.tag_quota == {"strings": 2, "dp": 1}
    assert ctx.week_floor == 20
    assert "your weakest with 20+ attempts" in result.messages[1]["content"]


def test_measured_floor_is_5_or_2_percent_of_tried_problems():
    assert [measured_floor(n) for n in (0, 288, 300, 5427)] == [5, 6, 6, 109]


def test_a_tag_that_cant_fill_the_band_is_skipped_for_the_next_weakest():
    """geometry has nothing at +200 (a rare tag the user mostly solved): dp joins instead (#49)."""
    def search(ctx, args):
        per_tag = 2 if args.tag == "geometry" else 3            # geometry: +0, +100 only
        ctx.offer(9000, args.tag[0].upper(), args.tag)          # as the real tool records it
        return search_returning(per_tag)(ctx, args)
    llm = ScriptedLLM([scripted_reply("ok")])
    ctx = week_ctx(count=4)
    tools = {**FAKE_TOOLS, "get_tag_profile": week_profile, "find_problems": search}
    result = run_agent(llm, ctx, "plan my week", tools=tools)
    assert ctx.week_skipped == ["geometry"]
    assert ctx.tag_quota == {"strings": 2, "trees": 1, "dp": 1}
    assert ctx.tag_gaps == {"strings": [0, 200], "trees": [0], "dp": [100]}
    assert "geometry" not in str(result.messages[4]["tool_calls"])   # its search isn't shown
    assert "9000G" not in ctx.offered and "9000S" in ctx.offered     # nor plannable


def test_too_few_tags_that_fill_the_band_means_no_week_rules():
    result, ctx, _ = run_week(per_tag=2, count=4)       # every tag: +0, +100 only
    assert ctx.tag_quota == {} and ctx.tag_gaps == {}
    assert ctx.week_skipped == ["geometry", "strings", "trees", "dp"]
    assert "this week's tags" not in result.messages[1]["content"]


# ---------- a starter week: too few measured tags -> new tags fill it (decision #56) ----------

UNTRIED = [ProblemRow(1, "A", "x", 1400, ("math", "implementation")),   # rating 1400: band
           ProblemRow(1, "B", "x", 1500, ("math",)),                     # 1400-1600
           ProblemRow(1, "C", "x", 1600, ("bitmasks", "dfs and similar"))]  # dfs: tried


def two_measured(ctx, args):
    rows = [("dfs and similar", 3), ("geometry", 7), ("trees", 5)]
    return TagProfileOut(rating=1400, tags=[
        TagSkillOut(tag=t, skill=1400, attempts=a, abandon_rate=0.0) for t, a in rows])


def test_too_few_measured_tags_are_topped_up_with_new_tags():
    result, ctx, _ = run_week(per_tag=3, count=5, profile=two_measured, problems=UNTRIED)
    assert ctx.week_new == ["math", "bitmasks", "implementation"]   # most problems first
    assert ctx.tag_quota == {"math": 1, "bitmasks": 1, "implementation": 1, "geometry": 1,
                             "trees": 1}                            # 1 each, new ones first
    assert ctx.tag_gaps == {"math": [0], "bitmasks": [0], "implementation": [100],
                            "geometry": [100], "trees": [200]}
    note = result.messages[1]["content"]
    assert "(new) = a tag you have never tried" in note
    assert "math (new) warm-up (gap +0)" in note and "trees stretch (gap +200)" in note
    assert "dfs" not in str(ctx.tag_quota)                          # 3 attempts: not new, not measured


def test_a_user_with_no_measured_tags_gets_a_week_of_new_tags():
    def nothing_measured(ctx, args):
        return TagProfileOut(rating=1400, tags=[
            TagSkillOut(tag="dfs and similar", skill=1400, attempts=2, abandon_rate=0.0)])
    result, ctx, _ = run_week(per_tag=3, count=3, profile=nothing_measured, problems=UNTRIED)
    assert "the others" not in result.messages[1]["content"]       # every tag is new
    assert ctx.tag_quota == {"math": 1, "bitmasks": 1, "implementation": 1}
    assert ctx.tag_gaps == {"math": [0], "bitmasks": [100], "implementation": [200]}


def test_not_enough_new_tags_either_means_no_week_rules():
    _, ctx, _ = run_week(per_tag=3, count=5, profile=two_measured, problems=UNTRIED[:1])
    assert ctx.tag_quota == {} and ctx.week_new == []      # math + implementation: 2 of 3


def test_focus_tags_or_questions_get_no_week_tags():
    _, ctx, _ = run_week(per_tag=3, focus=["dp"])
    assert ctx.tag_quota == {}


def test_a_failed_save_does_not_end_the_run():
    def refuse(ctx, args):
        raise ToolError("plan not saved, it breaks these rules: ...")
    llm = ScriptedLLM([scripted_reply(calls=[call("save_plan")]), scripted_reply("sorry")])
    ctx = ToolContext("me", session=None, now=NOW)
    result = run_agent(llm, ctx, "plan my week", tools={**FAKE_TOOLS, "save_plan": refuse},
                       start_with_profile=False)
    assert (result.outcome, result.steps, result.final_text) == ("no_plan", 2, "sorry")


def test_fixable_errors_go_back_to_the_model_and_the_run_continues():
    result, _ = run([
        scripted_reply(calls=[call("save_plan", '{"items": []}', id="a"),     # takes no args
                              call("find_problems", '{"tag": "DP"}', id="b"),  # ToolError
                              call("no_such_tool", id="c")]),                  # unknown
        scripted_reply("sorry"),
    ])
    errors = [json.loads(m["content"])["error"] for m in result.messages if m["role"] == "tool"]
    assert errors[0].startswith("bad arguments for save_plan: items:")
    assert errors[1] == "unknown tag(s) ['DP']"
    assert errors[2].startswith("unknown tool 'no_such_tool'")
    assert result.outcome == "no_plan"


def test_rejected_tool_call_is_reported_and_counts_as_a_step():
    result, llm = run([ToolCallRejected("missing properties: 'tag'"), scripted_reply("fixed")])
    note = result.messages[2]
    assert note["role"] == "user" and "missing properties: 'tag'" in note["content"]
    assert (result.outcome, result.steps) == ("no_plan", 2)
    assert llm.seen[1][-1] == note


def test_max_steps_stops_a_model_that_never_finishes():
    replies = [scripted_reply(calls=[call("get_tag_profile", id=f"c{i}")]) for i in range(5)]
    result, _ = run(replies, max_steps=3)
    assert (result.outcome, result.steps, result.final_text) == ("max_steps", 3, None)


def test_unexpected_tool_error_stops_the_run_without_raising():
    result, _ = run([scripted_reply(calls=[call("get_upsolve_backlog")])])
    assert result.outcome == "error"
    assert result.error == "ConnectionError: database is down"


def test_llm_failure_is_an_error_outcome():
    result, _ = run([RuntimeError("Groq is down")])
    assert (result.outcome, result.error, result.steps) == ("error", "RuntimeError: Groq is down", 0)


def test_tokens_are_summed_over_steps():
    first = scripted_reply(calls=[call("get_tag_profile")])
    replies = [LLMReply(None, first.tool_calls, 100, 10, first.message),
               LLMReply("done", [], 150, 20, {"role": "assistant", "content": "done"})]
    result, _ = run(replies)
    assert (result.input_tokens, result.output_tokens) == (250, 30)


def test_run_tool_on_real_schema_names():
    names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert set(FAKE_TOOLS) <= names
    ctx = ToolContext("me", session=None, now=NOW)
    assert json.loads(run_tool("get_tag_profile", "", ctx, FAKE_TOOLS))["rating"] == 1400


def test_no_fixed_constraints_leaves_the_request_alone():
    assert user_message("plan my week", PlanConstraints()) == "plan my week"
    assert user_message("plan my week", PlanConstraints(), "harder") == (
        "plan my week\n\nFixed constraints: difficulty: harder")
    assert user_message("5 dp", PlanConstraints(hours=3), count=5, focus_tags=["dp"]) == (
        "5 dp\n\nFixed constraints: problems: exactly 3; focus tags: dp; "
        "hours: 3 (at most 3 problems)")


def test_fixed_constraints_are_added_to_the_users_message():
    fixed = PlanConstraints(hours=4, avoid_tags=["geometry", "dfs and similar"])
    llm = ScriptedLLM([scripted_reply("ok")])
    ctx = ToolContext("me", session=None, now=NOW, user_constraints=fixed)
    result = run_agent(llm, ctx, "3 dp problems", tools=FAKE_TOOLS)
    assert result.messages[1]["content"] == (
        "3 dp problems\n\nFixed constraints: hours: 4 (at most 4 problems); "
        "avoid tags: geometry, dfs and similar")


# ---------- profile first in code, read-only tools for questions (decision #39) ----------

def test_code_loads_the_profile_before_the_first_step():
    result, llm = run([scripted_reply("done")], start_with_profile=True)
    roles = [m["role"] for m in result.messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    call = result.messages[2]["tool_calls"][0]
    assert call["function"]["name"] == "get_tag_profile" and call["id"] == PROFILE_CALL_ID
    assert result.messages[3]["tool_call_id"] == PROFILE_CALL_ID
    assert json.loads(result.messages[3]["content"]) == {"rating": 1400, "tags": []}
    assert result.steps == 1                       # no LLM step was spent on it
    assert llm.seen[0][-1] == result.messages[3]   # the model's first call already sees it


def test_a_question_gets_only_read_only_tools():
    result, llm = run([scripted_reply(calls=[call("save_plan")]), scripted_reply("ok")],
                      intent="question")
    assert "save_plan" not in llm.tool_names[0] and "get_tag_profile" in llm.tool_names[0]
    error = json.loads(result.messages[3]["content"])["error"]
    assert error.startswith("unknown tool 'save_plan'")       # and nothing was saved
    assert result.outcome == "no_plan" and result.plan_id is None
    assert "this is a question" in result.messages[1]["content"]


def test_allowed_tools():
    assert allowed_tools("plan", FAKE_TOOLS) == FAKE_TOOLS
    assert set(allowed_tools("question", FAKE_TOOLS)) == {
        "get_tag_profile", "find_problems", "get_upsolve_backlog"}
    assert set(READ_ONLY_TOOLS) < set(TOOL_SCHEMAS_NAMES)


TOOL_SCHEMAS_NAMES = [s["function"]["name"] for s in TOOL_SCHEMAS]



# ---------- adjust runs (#72) ----------

def test_an_adjust_run_offers_the_current_plan_and_picks_no_week():
    current = [SavedItem(id="2000B", contest_id=2000, idx="B", tag="dp", rating=1400, gap=0,
                         facts="...", reason="A warm-up on dp.")]
    ctx = week_ctx(count=4)                     # a week would be picked for a normal run
    tools = {**FAKE_TOOLS, "get_tag_profile": week_profile, "find_problems": search_returning(3)}
    result = run_agent(ScriptedLLM([scripted_reply("ok")]), ctx, "swap the dp one",
                       tools=tools, current_plan=current)
    assert ctx.offered["2000B"].tag == "dp"     # keepable without a search, under its tag
    assert ctx.tag_quota == {} and ctx.tag_gaps == {}                  # no week rules
    assert "changes the user's current plan: 2000B (dp, 1400, A warm-up on dp.)"         in result.messages[1]["content"]
    assert not any(c["id"].startswith(SEARCH_CALL_ID) for m in result.messages
                   for c in m.get("tool_calls") or [])                  # code searched nothing


# ---------- the per-run token ceiling (#74) ----------

def test_a_run_stops_before_the_call_that_would_pass_its_token_ceiling():
    from cf_coach.agent.llm import assistant_message

    def costly(text, calls=()):                 # LLMReply is frozen: build it with counts
        return LLMReply(text, list(calls), 9_000, 1_000, assistant_message(text, list(calls)))
    llm = ScriptedLLM([costly(None, [call("get_tag_profile")]),
                       costly(None, [call("get_tag_profile", id="c2")]),
                       costly("never sent")])
    ctx = ToolContext("me", session=None, now=NOW)
    result = run_agent(llm, ctx, "plan my week", tools=FAKE_TOOLS, start_with_profile=False,
                       max_tokens=20_000)
    assert result.outcome == "budget"
    assert result.steps == 2 and result.input_tokens + result.output_tokens == 20_000


# ---------- asked-for backlog problems: no week pick, the model is told (decision #124) ----------

def test_a_backlog_request_gets_no_week_tags_and_is_told_where_to_look():
    llm = ScriptedLLM([scripted_reply("ok")])
    ctx = week_ctx(count=5)
    ctx.backlog_count = 5
    tools = {**FAKE_TOOLS, "get_tag_profile": week_profile, "find_problems": search_returning(3)}
    result = run_agent(llm, ctx, "clear my backlog", tools=tools)
    assert ctx.tag_quota == {}                                  # no week: it would leave no room
    assert "5 of them from the user's upsolve backlog (call get_upsolve_backlog; any topic " \
           "and level)" in result.messages[1]["content"]


def test_backlog_with_focus_tags_says_the_rest_must_practise_them():
    from cf_coach.agent.loop import user_message
    from cf_coach.agent.schemas import PlanConstraints
    text = user_message("upsolve 2 + 2 dp", PlanConstraints(), count=4, focus_tags=["dp"],
                        backlog=2)
    assert "2 of them from the user's upsolve backlog (call get_upsolve_backlog; any topic and " \
           "level), the rest must practise the focus tags; focus tags: dp" in text

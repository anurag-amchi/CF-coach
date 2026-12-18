import json
from datetime import date, datetime, timezone

from cf_coach.agent.llm import ToolCall, assistant_message
from cf_coach.agent.loop import PROFILE_CALL_ID, READ_ONLY_TOOLS, SEARCH_CALL_ID
from cf_coach.agent.schemas import TOOLS
from cf_coach.evals.tool_cases import (
    TOOL_CASES,
    Call,
    ToolCase,
    call,
    since,
    since_days_ago,
    with_tag,
)
from cf_coach.evals.tool_use import failures, model_calls, summary

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def msgs(*calls: tuple[str, str, dict | str]) -> list[dict]:
    """One assistant message per (id, tool, args) plus a tool result, like a real run."""
    out = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    for cid, name, args in calls:
        raw = args if isinstance(args, str) else json.dumps(args)
        out.append(assistant_message(None, [ToolCall(cid, name, raw)]))
        out.append({"role": "tool", "tool_call_id": cid, "content": "{}"})
    return out


# ---------- model_calls ----------

def test_model_calls_leave_out_code_calls():
    m = msgs((PROFILE_CALL_ID, "get_tag_profile", {}),
             (SEARCH_CALL_ID + "-1", "find_problems", {"tag": "dp"}),
             ("call_1", "find_problems", {"tag": "math"}),
             ("call_2", "validate_plan", {"items": []}))
    assert model_calls(m) == [("find_problems", {"tag": "math"}), ("validate_plan", {"items": []})]


def test_model_calls_bad_json_counts_as_no_arguments():
    assert model_calls(msgs(("c", "find_problems", '{"tag": "dp"'))) == [("find_problems", {})]
    assert model_calls(msgs(("c", "find_problems", "[1, 2]"))) == [("find_problems", {})]


# ---------- rules ----------

def test_with_tag_matches_the_tag_case_insensitively():
    rule = with_tag("dp")
    assert rule.matches("find_problems", {"tag": "DP"}, NOW)
    assert not rule.matches("find_problems", {"tag": "math"}, NOW)
    assert not rule.matches("find_problems", {}, NOW)
    assert not rule.matches("get_upsolve_backlog", {"tag": "dp"}, NOW)
    assert str(rule) == "find_problems(tag=dp)"


def test_since_exact_date():
    assert since(date(2026, 12, 1)).matches("get_progress_since", {"since": "2026-12-01"}, NOW)
    assert not since(date(2026, 12, 1)).matches("get_progress_since", {"since": "2025-12-01"}, NOW)


def test_since_days_ago_window_and_bad_dates():
    rule = since_days_ago(25, 35)                    # 18 Dec -> 13 Nov .. 23 Nov
    assert rule.matches("get_progress_since", {"since": "2026-11-18"}, NOW)
    assert rule.matches("get_progress_since", {"since": "2026-11-13"}, NOW)
    assert not rule.matches("get_progress_since", {"since": "2026-12-01"}, NOW)
    assert not rule.matches("get_progress_since", {"since": "last month"}, NOW)
    assert not rule.matches("get_progress_since", {}, NOW)


# ---------- failures ----------

CASE = ToolCase("x", "plan", "r", must=[with_tag("dp"), call("validate_plan"), call("save_plan")],
                must_not=[call("get_progress_since")])
GOOD = [("find_problems", {"tag": "dp"}), ("validate_plan", {}), ("save_plan", {})]


def test_a_good_run_passes():
    assert failures(CASE, GOOD, "saved", 0, NOW) == []


def test_each_kind_of_failure_is_named():
    assert failures(CASE, GOOD[1:], "saved", 0, NOW) == ["missing find_problems(tag=dp)"]
    assert failures(CASE, GOOD + [("get_progress_since", {"since": "2026-12-01"})], "saved", 0,
                    NOW) == ["called get_progress_since"]
    assert failures(CASE, GOOD, "saved", 2, NOW) == ["2 rejected call(s)"]
    assert failures(CASE, GOOD, "max_steps", 0, NOW) == ["outcome max_steps"]


def test_a_rule_is_met_by_any_one_of_several_calls():
    calls = [("find_problems", {"tag": "math"})] + GOOD
    assert failures(CASE, calls, "saved", 0, NOW) == []


def test_must_not_with_an_argument_rule_only_catches_that_argument():
    case = ToolCase("x", "plan", "r", must_not=[with_tag("geometry")])
    assert failures(case, [("find_problems", {"tag": "dp"})], "saved", 0, NOW) == []
    assert failures(case, [("find_problems", {"tag": "geometry"})], "saved", 0, NOW) == \
        ["called find_problems(tag=geometry)"]


def test_a_question_with_no_calls_and_an_answer_passes():
    case = ToolCase("q", "question", "r", must_not=[call("find_problems")])
    assert failures(case, [], "no_plan", 0, NOW) == []


# ---------- the case list ----------

def test_the_case_list_matches_the_draft():
    assert len(TOOL_CASES) == 20
    assert [c.kind for c in TOOL_CASES] == ["question"] * 7 + ["plan"] * 13   # questions first
    assert len({c.name for c in TOOL_CASES}) == 20


def test_every_rule_names_a_real_tool():
    for c in TOOL_CASES:
        for rule in c.must + c.must_not:
            assert rule.tool in TOOLS, (c.name, rule.tool)


def test_questions_never_require_a_tool_they_are_not_given():
    for c in TOOL_CASES:
        if c.kind == "question":
            assert all(r.tool in READ_ONLY_TOOLS for r in c.must), c.name


def test_plans_must_validate_and_save_unless_only_universal():
    for c in TOOL_CASES:
        if c.kind == "plan" and c.must:
            assert {"validate_plan", "save_plan"} <= {r.tool for r in c.must}, c.name


# ---------- summary ----------

def test_summary_counts_cases_that_did_not_run_as_not_passed():
    results = [{"kind": "question", "passed": True, "model_calls": [{}], "rejected_calls": 0,
                "tokens": 100},
               {"kind": "plan", "passed": False, "model_calls": [{}, {}], "rejected_calls": 1,
                "tokens": 200}]
    s = summary(results, planned=4)
    assert s["accuracy"] == 0.25 and s["ran"] == 2 and s["passed"] == 1
    assert s["by_kind"] == {"question": {"passed": 1, "ran": 1}, "plan": {"passed": 0, "ran": 1}}
    assert (s["model_calls"], s["rejected_calls"], s["tokens"]) == (3, 1, 300)


def test_call_without_a_rule_matches_any_arguments():
    assert Call("save_plan").matches("save_plan", {"anything": 1}, NOW)

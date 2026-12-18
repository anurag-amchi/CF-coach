from datetime import datetime, timedelta

import pytest

from cf_coach.analytics.attempts import SubmissionRow
from cf_coach.analytics.elo import p_solve
from cf_coach.analytics.selection import ProblemRow
from cf_coach.evals.backtest import (
    ContestProblem,
    HandleResult,
    backtest_handle,
    contest_problems,
    contest_solves,
    flagged_mean,
    gap_table,
    p_value,
    random_draws,
    split,
    train,
    weakest,
)

DAY0 = datetime(2025, 1, 1)


def sub(contest, idx="A", day=0, verdict="OK", kind="CONTESTANT", rating=1400, tags=("dp",)):
    return SubmissionRow(contest, idx, verdict, DAY0 + timedelta(days=day), rating, tags, kind)


def contests(n, every=7):
    """n contests, one AC each, a week apart: contest i on day i*every."""
    return [sub(1000 + i, day=i * every) for i in range(n)]


# ---------- split ----------

def test_split_last_quarter_is_the_test():
    s = split(contests(8), test_share=0.25, min_test=2)
    assert s.test_contests == [1006, 1007]
    assert s.cut == DAY0 + timedelta(days=42)          # first submission of contest 1006
    assert {r.contest_id for r in s.train} == {1000, 1001, 1002, 1003, 1004, 1005}


def test_split_needs_enough_test_contests():
    assert split(contests(8), test_share=0.25, min_test=3) is None


def test_split_counts_only_rated_participation():
    rows = contests(4) + [sub(2000, day=100, kind="VIRTUAL"), sub(2001, day=101, kind="PRACTICE"),
                          sub(2002, day=102, kind="OUT_OF_COMPETITION")]
    s = split(rows, test_share=0.25, min_test=1)
    assert s.test_contests == [1003]                   # 4 contests, not 7


def test_split_keeps_practice_before_the_cut_for_training():
    rows = contests(4) + [sub(3000, day=1, kind="PRACTICE"), sub(3001, day=30, kind="PRACTICE")]
    s = split(rows, test_share=0.25, min_test=1)       # cut = day 21
    assert {r.contest_id for r in s.train} == {1000, 1001, 1002, 3000}


# ---------- train: nothing after the cut leaks in ----------

def test_nothing_after_the_cut_changes_the_trained_skills():
    problems = [ProblemRow(1000 + i, "A", "", 1400, ("dp",)) for i in range(8)]
    base = backtest_handle("x", contests(8), problems, test_share=0.25, min_test=2)
    # after the cut (day 42): practice fails on easy dp + a 3000 upsolve; must change nothing
    later = [sub(4000 + i, day=43 + i, verdict="WRONG_ANSWER", kind="PRACTICE", rating=800)
             for i in range(20)] + [sub(4100, day=60, kind="PRACTICE", rating=3000)]
    leaky = backtest_handle("x", contests(8) + later, problems, test_share=0.25, min_test=2)
    assert (leaky.overall, leaky.measured, leaky.weak_tags) == \
        (base.overall, base.measured, base.weak_tags)


def test_give_up_is_judged_at_the_cut_not_today():
    # one wrong submission 5 days before the cut: still "in progress" at the cut, so left out
    cut = DAY0 + timedelta(days=10)
    rows = [sub(1, day=0), sub(2, day=5, verdict="WRONG_ANSWER", rating=900)]
    t = train(rows, cut)
    assert t.overall == train([sub(1, day=0)], cut).overall


def test_overall_counts_every_attempt_as_one_tag():
    rows = [sub(i, day=i, tags=("dp", "math")) for i in range(6)]
    t = train(rows, DAY0 + timedelta(days=30))
    solo = train([sub(i, day=i, tags=("x",)) for i in range(6)], DAY0 + timedelta(days=30))
    assert t.overall == pytest.approx(solo.overall)    # tags don't change the overall skill
    assert set(t.measured) == {"dp", "math"}           # 6 attempts >= 5: measured


def test_unmeasured_and_ignored_tags_are_not_measured():
    rows = [sub(i, day=i, tags=("dp", "*special")) for i in range(5)] + [sub(9, day=9, tags=("math",))]
    t = train(rows, DAY0 + timedelta(days=30))
    assert set(t.measured) == {"dp"}                   # math: 1 try; *special: a marker


def test_train_none_without_rated_attempts():
    assert train([sub(1, day=0, rating=None)], DAY0 + timedelta(days=30)) is None


def test_weakest_lowest_first_ties_by_name():
    assert weakest({"dp": 1300, "math": 1500, "greedy": 1300, "graphs": 1200}, 3) == \
        ["graphs", "dp", "greedy"]


# ---------- test problems ----------

def test_contest_solves_ignore_practice_upsolves_and_other_contests():
    rows = [sub(5, "A"), sub(5, "B", kind="PRACTICE"), sub(5, "C", verdict="WRONG_ANSWER"),
            sub(6, "A")]
    assert contest_solves(rows, {5}) == {(5, "A")}


def test_test_problems_filters_and_residual():
    problems = [ProblemRow(5, "A", "", 1400, ("dp",)),
                ProblemRow(5, "B", "", 1500, ("math",)),
                ProblemRow(5, "C", "", 2000, ("dp",)),          # outside +-400
                ProblemRow(5, "D", "", None, ("dp",)),          # unrated
                ProblemRow(5, "E", "", 1400, ("*special",)),    # special round
                ProblemRow(6, "A", "", 1400, ("dp",))]          # not a test contest
    found = contest_problems(problems, {5}, {(5, "A")}, overall=1400, zone=400)
    assert [(p.idx, p.solved) for p in found] == [("A", True), ("B", False)]
    assert found[0].residual == pytest.approx(1 - 0.5)
    assert found[1].residual == pytest.approx(0 - p_solve(1400, 1500))


def test_backtest_handle_skips_with_a_reason():
    assert "fewer than 10" in backtest_handle("x", contests(8), [])


def test_backtest_handle_end_to_end():
    rows = contests(8)
    problems = [ProblemRow(1000 + i, "A", "", 1400, ("dp",)) for i in range(8)] + \
               [ProblemRow(1007, "B", "", 1450, ("math",))]
    r = backtest_handle("x", rows, problems, test_share=0.25, min_test=2)
    assert r.test_contests == 2 and r.contests == 8
    assert sorted((p.contest_id, p.idx, p.solved) for p in r.problems) == \
        [(1006, "A", True), (1007, "A", True), (1007, "B", False)]   # B never opened = not solved
    assert r.weak_tags == ["dp"]                       # the only measured tag (6 tries before the cut)


# ---------- the claim ----------

def result(handle, measured, problems):
    weak = weakest(measured)
    return HandleResult(handle, DAY0, 20, 5, 1500, measured, weak,
                        [ContestProblem(1, str(i), 1500, tags, res > 0, res)
                         for i, (tags, res) in enumerate(problems)])


MEASURED = {"dp": 1000, "math": 1100, "greedy": 1200, "graphs": 1600, "strings": 1700, "trees": 1800}


def test_flagged_mean_counts_a_problem_once_even_with_two_flagged_tags():
    r = result("x", MEASURED, [(("dp", "math"), -0.6), (("graphs",), 0.4)])
    assert flagged_mean([r], [{"dp", "math"}]) == (pytest.approx(-0.6), 1)


def test_weak_tags_that_really_miss_get_a_small_p_value():
    problems = [(("dp",), -0.5), (("math",), -0.5), (("greedy",), -0.5)] * 5 + \
               [(("graphs",), 0.3), (("strings",), 0.3), (("trees",), 0.3)] * 5
    results = [result("x", MEASURED, problems)]
    real, n = flagged_mean(results, [set(results[0].weak_tags)])
    draws = random_draws(results, rounds=500, seed=1)
    assert real == pytest.approx(-0.5) and n == 15
    assert p_value(real, draws) < 0.05                 # only 1 of 20 tag triples is as low


def test_no_signal_gives_a_large_p_value():
    problems = [((t,), -0.2) for t in MEASURED] * 5    # every tag misses the same amount
    results = [result("x", MEASURED, problems)]
    real, _ = flagged_mean(results, [set(results[0].weak_tags)])
    assert p_value(real, random_draws(results, rounds=200, seed=1)) > 0.5


def test_random_draws_are_repeatable():
    results = [result("x", MEASURED, [((t,), 0.1 * i) for i, t in enumerate(MEASURED)])]
    assert random_draws(results, rounds=50, seed=7) == random_draws(results, rounds=50, seed=7)


def test_p_value_is_never_zero():
    assert p_value(-1.0, [0.0] * 99) == pytest.approx(1 / 100)


def test_gap_table_buckets_by_100_below_and_above():
    r = HandleResult("x", DAY0, 20, 5, 1450, MEASURED, ["dp"], [
        ContestProblem(1, "A", 1400, ("dp",), True, 0.5),     # gap -50  -> bucket -100, weak
        ContestProblem(1, "B", 1500, ("math",), False, -0.5),  # gap +50  -> bucket 0, other
        ContestProblem(1, "C", 1550, ("math",), True, 0.6),    # gap +100 -> bucket 100, other
    ])
    assert gap_table([r]) == [
        {"gap": -100, "weak_solved": 1, "weak_total": 1, "others_solved": 0, "others_total": 0},
        {"gap": 0, "weak_solved": 0, "weak_total": 0, "others_solved": 0, "others_total": 1},
        {"gap": 100, "weak_solved": 0, "weak_total": 0, "others_solved": 1, "others_total": 1},
    ]

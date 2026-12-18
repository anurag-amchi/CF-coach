"""Backtest: do the weak tags flagged at a date T predict the contest problems missed after T?

    uv run python -m cf_coach.evals.backtest
    uv run python -m cf_coach.evals.backtest --handles tourist rainboy --rounds 500

For each synced handle (design reasons: docs/decisions.md #121):
1. Cut. Their contests (CONTESTANT submissions) in time order; the last 25% are the test.
   T = the first submission of the first test contest. Fewer than 10 test contests = skipped.
2. Train. Only submissions before T: build_attempts(now=T) -> per-tag Elo, start 1400 for
   everyone (the current CF rating would leak the future). Overall skill = the same Elo with
   every tag counted as one tag. Weak tags = the 3 lowest measured tags (measured_floor).
3. Test. Every rated, non-*special problem of the test contests, opened or not, whose rating is
   within +-400 of the overall skill. Solved = an OK submission during that contest.
   Residual = solved - p_solve(overall, rating): solved more (+) or less (-) than the problem's
   difficulty predicts.
4. Claim. The mean residual of problems that carry a weak tag is lower than chance:
   p = share of random draws (3 random measured tags per handle) that are at least as low.

0 tokens, read-only on the database. Writes evals/results/<date>-<label>.json.
"""

import argparse
import json
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from cf_coach.analytics.attempts import SubmissionRow, build_attempts, load_rows
from cf_coach.analytics.elo import Attempt, p_solve, tag_skills
from cf_coach.analytics.selection import (
    IGNORED_TAGS,
    ProblemRow,
    is_special,
    load_problems,
    measured_floor,
)
from cf_coach.db.models import Submission
from cf_coach.db.session import get_engine
from cf_coach.evals.run import RESULTS_DIR, git_commit

TEST_SHARE = 0.25          # the last quarter of each handle's contests is the test
MIN_TEST_CONTESTS = 10     # fewer = skipped: too little to say anything about one handle
ZONE = 400                 # test problems within +-400 of the overall skill at T
START_RATING = 1400        # the same start for everyone (no future rating)
WEAK_TAGS = 3              # how many weakest measured tags are flagged
ROUNDS = 2000              # random draws for the p-value
SEED = 0                   # fixed, so a report can be re-run to the same numbers
GAP_BUCKET = 100
CONTEST = "CONTESTANT"     # rated participation only: not virtual, not out of competition


@dataclass(frozen=True)
class Split:
    cut: datetime
    train: list[SubmissionRow]
    test_contests: list[int]           # in time order


@dataclass(frozen=True)
class Trained:
    overall: float                     # one Elo over every attempt
    measured: dict[str, float]         # tag -> skill, measured tags only


@dataclass(frozen=True)
class ContestProblem:
    contest_id: int
    idx: str
    rating: int
    tags: tuple[str, ...]
    solved: bool
    residual: float                    # solved - p_solve(overall, rating)


@dataclass(frozen=True)
class HandleResult:
    handle: str
    cut: datetime
    contests: int                      # all their contests
    test_contests: int
    overall: float
    measured: dict[str, float]
    weak_tags: list[str]
    problems: list[ContestProblem]


def split(rows: list[SubmissionRow], test_share: float = TEST_SHARE,
          min_test: int = MIN_TEST_CONTESTS) -> Split | None:
    """Cut at the first test contest. None if there are too few test contests."""
    first_sub: dict[int, datetime] = {}
    for r in rows:
        if r.participant_type == CONTEST:
            first_sub[r.contest_id] = min(r.created_at, first_sub.get(r.contest_id, r.created_at))
    starts = sorted((t, cid) for cid, t in first_sub.items())
    n_test = int(len(starts) * test_share)
    if n_test < min_test:
        return None
    cut = starts[-n_test][0]
    return Split(cut, [r for r in rows if r.created_at < cut], [cid for _, cid in starts[-n_test:]])


def train(rows: list[SubmissionRow], cut: datetime) -> Trained | None:
    """Skills as they were at the cut. None if nothing before the cut can be rated."""
    attempts = build_attempts(rows, now=cut)
    one_tag = [Attempt(a.rating, ("all",), a.solved, a.wrong_attempts, a.ended_at) for a in attempts]
    overall = tag_skills(one_tag, START_RATING).get("all")
    if overall is None:
        return None
    floor = measured_floor(len(attempts))
    measured = {tag: elo.skill for tag, elo in tag_skills(attempts, START_RATING).items()
                if elo.attempts >= floor and tag not in IGNORED_TAGS}
    return Trained(overall.skill, measured)


def weakest(measured: dict[str, float], n: int = WEAK_TAGS) -> list[str]:
    return sorted(measured, key=lambda t: (measured[t], t))[:n]


def contest_solves(rows: list[SubmissionRow], contests: set[int]) -> set[tuple[int, str]]:
    """Problems solved during the contest itself: a later practice AC does not count."""
    return {(r.contest_id, r.idx) for r in rows
            if r.participant_type == CONTEST and r.verdict == "OK" and r.contest_id in contests}


def contest_problems(problems: list[ProblemRow], contests: set[int], solved: set[tuple[int, str]],
                  overall: float, zone: int = ZONE) -> list[ContestProblem]:
    out = []
    for p in problems:
        if (p.contest_id not in contests or p.rating is None or is_special(p.tags)
                or abs(p.rating - overall) > zone):
            continue
        hit = (p.contest_id, p.idx) in solved
        out.append(ContestProblem(p.contest_id, p.idx, p.rating, p.tags, hit,
                               int(hit) - p_solve(overall, p.rating)))
    return out


def backtest_handle(handle: str, rows: list[SubmissionRow], problems: list[ProblemRow],
                    zone: int = ZONE, test_share: float = TEST_SHARE,
                    min_test: int = MIN_TEST_CONTESTS) -> HandleResult | str:
    """The handle's result, or the reason it was skipped."""
    s = split(rows, test_share, min_test)
    if s is None:
        n = len({r.contest_id for r in rows if r.participant_type == CONTEST})
        return f"{n} contests: fewer than {min_test} would be test contests"
    t = train(s.train, s.cut)
    if t is None:
        return "no rated attempts before the cut"
    contests = set(s.test_contests)
    found = contest_problems(problems, contests, contest_solves(rows, contests), t.overall, zone)
    if not found:
        return "no test problems within the zone"
    n_contests = len({r.contest_id for r in rows if r.participant_type == CONTEST})
    return HandleResult(handle, s.cut, n_contests, len(contests), t.overall, t.measured,
                        weakest(t.measured), found)


def flagged_mean(results: list[HandleResult], flagged: list[set[str]]) -> tuple[float, int]:
    """Mean residual over the test problems that carry a flagged tag of their handle."""
    vals = [p.residual for r, tags in zip(results, flagged) for p in r.problems if tags & set(p.tags)]
    return (sum(vals) / len(vals) if vals else 0.0), len(vals)


def random_draws(results: list[HandleResult], n: int = WEAK_TAGS, rounds: int = ROUNDS,
                 seed: int = SEED) -> list[float]:
    """The same statistic with n random measured tags per handle instead of the weakest."""
    rng = random.Random(seed)
    pools = [sorted(r.measured) for r in results]
    return [flagged_mean(results, [set(rng.sample(pool, min(n, len(pool)))) for pool in pools])[0]
            for _ in range(rounds)]


def p_value(real: float, draws: list[float]) -> float:
    """One-sided: how often chance is at least as low. +1 on both sides, so never exactly 0."""
    return (sum(d <= real for d in draws) + 1) / (len(draws) + 1)


def gap_table(results: list[HandleResult]) -> list[dict]:
    """Solve rate by gap (rating - overall skill, buckets of 100), weak-tag problems vs others."""
    cells = defaultdict(lambda: {"weak": [0, 0], "others": [0, 0]})
    for r in results:
        weak = set(r.weak_tags)
        for p in r.problems:
            gap = int((p.rating - r.overall) // GAP_BUCKET * GAP_BUCKET)
            cell = cells[gap]["weak" if weak & set(p.tags) else "others"]
            cell[0] += p.solved
            cell[1] += 1
    return [{"gap": g, "weak_solved": c["weak"][0], "weak_total": c["weak"][1],
             "others_solved": c["others"][0], "others_total": c["others"][1]}
            for g, c in sorted(cells.items())]


def summarise(results: list[HandleResult], rounds: int, seed: int) -> dict:
    real, n_weak = flagged_mean(results, [set(r.weak_tags) for r in results])
    strong, n_strong = flagged_mean(results, [set(sorted(r.measured, key=r.measured.get)[-WEAK_TAGS:])
                                              for r in results])
    every = [p.residual for r in results for p in r.problems]
    draws = sorted(random_draws(results, WEAK_TAGS, rounds, seed))
    return {
        "handles": len(results),
        "problems": len(every),
        "weak_mean_residual": round(real, 4), "weak_problems": n_weak,
        "strong_mean_residual": round(strong, 4), "strong_problems": n_strong,
        "all_mean_residual": round(sum(every) / len(every), 4),
        "random_mean_residual": round(sum(draws) / len(draws), 4),
        "random_5th_percentile": round(draws[len(draws) // 20], 4),
        "p_value": round(p_value(real, draws), 5),
        "rounds": rounds, "seed": seed,
    }


def handle_json(r: HandleResult) -> dict:
    return {"handle": r.handle, "cut": r.cut.isoformat(), "contests": r.contests,
            "test_contests": r.test_contests, "overall": round(r.overall),
            "measured_tags": len(r.measured), "weak_tags": r.weak_tags,
            "problems": len(r.problems), "solved": sum(p.solved for p in r.problems),
            "weak_problems": sum(bool(set(r.weak_tags) & set(p.tags)) for p in r.problems)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cf_coach.evals.backtest")
    parser.add_argument("--handles", nargs="+", help="default: every handle in the database")
    parser.add_argument("--zone", type=int, default=ZONE)
    parser.add_argument("--test-share", type=float, default=TEST_SHARE)
    parser.add_argument("--min-test-contests", type=int, default=MIN_TEST_CONTESTS)
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--label", default="backtest", help="goes in the report's file name")
    args = parser.parse_args(argv)

    now = datetime.now(timezone.utc)
    results, skipped = [], {}
    with Session(get_engine()) as session:
        problems = load_problems(session)
        handles = args.handles or sorted(session.scalars(select(Submission.handle).distinct()))
        for h in handles:
            r = backtest_handle(h, load_rows(session, h), problems, args.zone, args.test_share,
                                args.min_test_contests)
            if isinstance(r, str):
                skipped[h] = r
            else:
                results.append(r)

    print(f"{'handle':16} {'cut':10} {'skill':>5} {'tests':>5} {'probs':>5} {'weak':>4}  weak tags at the cut")
    for r in results:
        j = handle_json(r)
        print(f"{r.handle:16} {r.cut.date()!s:10} {j['overall']:5d} {r.test_contests:5d} "
              f"{j['problems']:5d} {j['weak_problems']:4d}  {', '.join(r.weak_tags)}")
    for h, why in skipped.items():
        print(f"{h:16} skipped: {why}")
    if not results:
        print("no handle qualified")
        return 1

    s = summarise(results, args.rounds, args.seed)
    table = gap_table(results)
    print("\nSolved minus predicted (overall skill), mean over the test problems:")
    print(f"  with a weak tag      {s['weak_mean_residual']:+.3f}  ({s['weak_problems']} problems)")
    print(f"  with a strong tag    {s['strong_mean_residual']:+.3f}  ({s['strong_problems']} problems)")
    print(f"  all                  {s['all_mean_residual']:+.3f}  ({s['problems']} problems)")
    print(f"  3 random tags        {s['random_mean_residual']:+.3f}  on average; 5th percentile "
          f"{s['random_5th_percentile']:+.3f}  ({s['rounds']} draws)")
    print(f"  p-value              {s['p_value']}  (chance of random tags doing as badly)")
    print(f"\n{'gap':>5}  {'others':>15}  {'with a weak tag':>15}")
    for row in table:
        cell = lambda a, b: f"{100 * a / b:5.1f}% of {b:4d}" if b else "-"
        print(f"{row['gap']:>5}  {cell(row['others_solved'], row['others_total']):>15}  "
              f"{cell(row['weak_solved'], row['weak_total']):>15}")

    report = {"label": args.label, "started": now.isoformat(), "commit": git_commit(),
              "settings": {"zone": args.zone, "test_share": args.test_share,
                           "min_test_contests": args.min_test_contests, "weak_tags": WEAK_TAGS,
                           "start_rating": START_RATING},
              "summary": s, "gap_table": table,
              "handles": [handle_json(r) for r in results], "skipped": skipped}
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{now.astimezone():%Y-%m-%d-%H%M}-{args.label}.json"   # local time
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nreport: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

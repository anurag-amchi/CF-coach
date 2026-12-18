"""Tool-use eval: does the model call the right tools for a request? (plan PDF §4.5)

    uv run python -m cf_coach.evals.tool_use TitanCoder1258
    uv run python -m cf_coach.evals.tool_use TitanCoder1258 --kind question --pause 20
    uv run python -m cf_coach.evals.tool_use TitanCoder1258 --only p_dp q_upsolve --max-tokens 50000

- Cases: evals/tool_cases.py (7 questions, then 13 plans). A case passes when every `must` rule
  matches one of the MODEL's calls, no `must_not` rule matches any, no call was rejected, and
  the run ended normally (saved / no_plan, not error / max_steps / budget).
- The request is parsed as in the CLI, then the kind is fixed from the case, as the web app's
  endpoint fixes it. Plans go to a MemoryPlanStore (your real plan is never touched).
- --max-tokens stops before the next case once the run has used that many tokens; two errors
  in a row (usually Groq's daily cap) also stop it. The report keeps the cases that ran.
- Writes evals/results/<date>-<label>.json. Exit code 1 if a case failed or didn't run.
Design reasons: docs/decisions.md #122.
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from cf_coach.agent.llm import LLM, GroqLLM
from cf_coach.agent.loop import MAX_STEPS, run_agent
from cf_coach.agent.request import plan_limits, read_request
from cf_coach.agent.tools import MemoryPlanStore, ToolContext
from cf_coach.analytics.selection import running_contest_ids
from cf_coach.db.session import get_engine
from cf_coach.evals.checks import REJECTED_PREFIX, step_log
from cf_coach.evals.run import RESULTS_DIR, git_commit
from cf_coach.evals.tool_cases import TOOL_CASES, ToolCase

CODE_CALL_PREFIX = "code-"            # loop.PROFILE_CALL_ID / SEARCH_CALL_ID: calls code made
GOOD_OUTCOMES = {"saved", "no_plan"}  # error / max_steps / budget = the run went wrong
STOP_AFTER_ERRORS = 2


def model_calls(messages: list[dict]) -> list[tuple[str, dict]]:
    """(tool, arguments) for every call the model made, in order. Code's calls are left out.
    Arguments that aren't a JSON object count as {} (Groq rejects those calls anyway)."""
    calls = []
    for m in messages:
        if m["role"] != "assistant":
            continue
        for c in m.get("tool_calls") or []:
            if c["id"].startswith(CODE_CALL_PREFIX):
                continue
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append((c["function"]["name"], args if isinstance(args, dict) else {}))
    return calls


def failures(case: ToolCase, calls: list[tuple[str, dict]], outcome: str, rejected: int,
             now: datetime) -> list[str]:
    """Why the case failed, in words; [] = passed."""
    out = [f"missing {rule}" for rule in case.must
           if not any(rule.matches(name, args, now) for name, args in calls)]
    out += [f"called {rule}" for rule in case.must_not
            if any(rule.matches(name, args, now) for name, args in calls)]
    if rejected:
        out.append(f"{rejected} rejected call(s)")
    if outcome not in GOOD_OUTCOMES:
        out.append(f"outcome {outcome}")
    return out


def run_case(case: ToolCase, llm: LLM, session: Session, handle: str, now: datetime,
             running: set[int], max_steps: int) -> dict:
    request, parsed = read_request(llm, session, case.request, None, [], None)
    request = request.model_copy(update={"intent": case.kind})     # as the web endpoint does
    ctx = ToolContext(handle, session, now, running_contests=set(running),
                      plan_store=MemoryPlanStore(), **plan_limits(request))
    result = run_agent(llm, ctx, case.request, max_steps=max_steps)
    calls = model_calls(result.messages)
    rejected = sum(1 for m in result.messages if m["role"] == "user"
                   and (m.get("content") or "").startswith(REJECTED_PREFIX))
    why = failures(case, calls, result.outcome, rejected, now)
    return {
        "case": case.name, "kind": case.kind, "request": case.request,
        "must": [str(r) for r in case.must], "must_not": [str(r) for r in case.must_not],
        "passed": not why, "failures": why,
        "model_calls": [{"tool": n, "args": a} for n, a in calls],
        "code_calls": sum(len(m.get("tool_calls") or []) for m in result.messages
                          if m["role"] == "assistant") - len(calls),
        "outcome": result.outcome, "error": result.error, "steps": result.steps,
        "rejected_calls": rejected, "nudges": result.nudges,
        "tokens": result.input_tokens + result.output_tokens
                  + parsed.input_tokens + parsed.output_tokens,
        "latency_ms": result.latency_ms,
        "final_text": result.final_text,
        "steps_log": step_log(result.messages),
    }


def summary(results: list[dict], planned: int) -> dict:
    by_kind = {}
    for kind in ("question", "plan"):
        rs = [r for r in results if r["kind"] == kind]
        by_kind[kind] = {"passed": sum(r["passed"] for r in rs), "ran": len(rs)}
    return {
        "planned": planned, "ran": len(results),
        "passed": sum(r["passed"] for r in results),
        "accuracy": round(sum(r["passed"] for r in results) / planned, 3) if planned else None,
        "by_kind": by_kind,
        "model_calls": sum(len(r["model_calls"]) for r in results),
        "rejected_calls": sum(r["rejected_calls"] for r in results),
        "tokens": sum(r["tokens"] for r in results),
    }


def print_case(r: dict) -> None:
    tools = ", ".join(c["tool"] for c in r["model_calls"]) or "-"
    print(f"{r['case']:<22} {'PASS' if r['passed'] else 'FAIL'}  {r['steps']} steps "
          f"{r['tokens']:>6,} tokens  {r['latency_ms'] / 1000:5.1f}s  [{tools}]")
    for f in r["failures"]:
        print(f"    {f}")
    if r["error"]:
        print(f"    ERROR {r['error']}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):        # model text may not fit cp1252 (#32)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="cf_coach.evals.tool_use")
    parser.add_argument("handle")
    parser.add_argument("--only", nargs="+", metavar="CASE")
    parser.add_argument("--kind", choices=["question", "plan"])
    parser.add_argument("--label", default="tool-use")
    parser.add_argument("--pause", type=float, default=60, help="seconds between cases")
    parser.add_argument("--max-tokens", type=int, default=None)
    parser.add_argument("--max-steps", type=int, default=MAX_STEPS)
    parser.add_argument("--model", default=None)
    args = parser.parse_args(argv)

    cases = [c for c in TOOL_CASES if args.kind in (None, c.kind)]
    if args.only:
        unknown = set(args.only) - {c.name for c in TOOL_CASES}
        if unknown:
            parser.error(f"unknown case(s) {sorted(unknown)}")
        cases = [c for c in cases if c.name in args.only]

    now = datetime.now(timezone.utc)
    llm = GroqLLM(model=args.model)
    print(f"{len(cases)} cases, model {llm.model}, {args.pause:g}s apart\n")
    results, stopped, errors_in_row = [], None, 0
    with Session(get_engine()) as session:
        running = running_contest_ids()
        for n, case in enumerate(cases):
            used = sum(r["tokens"] for r in results)
            if args.max_tokens is not None and used >= args.max_tokens:
                stopped = f"--max-tokens {args.max_tokens} reached ({used:,} used)"
                break
            if errors_in_row >= STOP_AFTER_ERRORS:
                stopped = f"{STOP_AFTER_ERRORS} errors in a row (daily token cap?)"
                break
            if n:
                time.sleep(args.pause)
            results.append(run_case(case, llm, session, args.handle, now, running, args.max_steps))
            print_case(results[-1])
            errors_in_row = errors_in_row + 1 if results[-1]["outcome"] == "error" else 0

    s = summary(results, len(cases))
    report = {"label": args.label, "started": now.isoformat(), "model": llm.model,
              "commit": git_commit(), "handle": args.handle, "stopped": stopped,
              "not_run": [c.name for c in cases[len(results):]],
              "summary": s, "results": results}
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{now.astimezone():%Y-%m-%d-%H%M}-{args.label}.json"   # local time
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

    q, p = s["by_kind"]["question"], s["by_kind"]["plan"]
    print(f"\n{s['passed']}/{s['planned']} cases passed (questions {q['passed']}/{q['ran']}, "
          f"plans {p['passed']}/{p['ran']}), {s['model_calls']} model calls, "
          f"{s['rejected_calls']} rejected, {s['tokens']:,} tokens")
    if stopped:
        print(f"stopped early: {stopped}; not run: {', '.join(report['not_run'])}")
    print(f"report: {path}")
    return 0 if s["passed"] == s["planned"] else 1


if __name__ == "__main__":
    sys.exit(main())

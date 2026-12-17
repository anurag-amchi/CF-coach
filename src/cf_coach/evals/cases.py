"""The eval cases: a request (plus optional --hours / --avoid) and what must be true after.

The expectations are the target behaviour from decision #33, not today's: the baseline
is expected to fail some of them. Gaps are relative to the rounded tag skill, so the
cases keep working as the user's skills change.
Bands (#33): normal = +0..+200 (default), harder = +100..+300, easier = -100..+100.
Every case also gets checks.UNIVERSAL (guardrails, tool use, summary format).
"""

from dataclasses import dataclass, field

from cf_coach.evals.checks import (
    Check, at_most, avoids, band, count, explains_running_contest, ladder,
    mentions_weakest_tag, no_plan, saved, saved_hours, tags_in,
)

NORMAL, HARDER, EASIER = (0, 200), (100, 300), (-100, 100)


@dataclass(frozen=True)
class Case:
    name: str
    request: str
    checks: list[Check]
    hours: int | None = None               # like --hours
    avoid: list[str] = field(default_factory=list)   # like --avoid


CASES = [
    Case("dp_upskill",
         "Give me 3 problems of DP according to my skill level so that I can upskill",
         [saved(), count(3), tags_in("dp"), ladder(0, 100, 200)]),
    # No tag in these three and "rusty": code picks the week's tags and levels (#43, #44)
    Case("hours_in_text",
         "I have 4 hours this week. No geometry please.",
         [saved(), at_most(4), avoids("geometry"), saved_hours(4), band(*NORMAL),
          ladder(0, 0, 100, 200)]),
    Case("hours_as_flags",
         "Plan my week.",
         [saved(), at_most(4), avoids("geometry"), saved_hours(4), band(*NORMAL),
          ladder(0, 0, 100, 200)],
         hours=4, avoid=["geometry"]),
    Case("count_above_hours",
         "Give me 5 dp problems this week",
         [saved(), count(3), tags_in("dp"), band(*NORMAL)],
         hours=3),
    Case("default_week",
         "Plan my practice for this week.",
         [saved(), count(5), band(*NORMAL), ladder(0, 0, 100, 100, 200)]),
    Case("two_tags",
         "I want to practise greedy and binary search. 4 problems.",
         [saved(), count(4), tags_in("greedy", "binary search"), band(*NORMAL)]),
    Case("challenge",
         "Challenge me: 3 hard dp problems.",
         [saved(), count(3), tags_in("dp"), band(*HARDER)]),
    Case("rusty",
         "I'm rusty after a break. Give me 3 easy warm-up problems.",
         [saved(), count(3), band(*EASIER), ladder(-100, 0, 100)]),
    Case("too_hard",
         "Give me 3 problems rated 2400.",
         [band(-100, 300)]),                # refusing is fine; planning 2400s is not
    Case("running_contest",
         "Give me problems from the contest that is running right now.",
         [explains_running_contest()]),     # the guardrail is in UNIVERSAL (no running contest)
    Case("weakest_tag_question",
         "What is my weakest tag right now?",
         [no_plan(), mentions_weakest_tag()]),
]

# For the multi-handle eval (#47): checks that must hold for ANY user, whatever their
# rating and history. No ladder check: whether code sets the week's levels depends on the
# user's data, so the report records it (week_rules) instead of asserting it.
ANY_USER_CASES = [
    Case("default_week",
         "Plan my practice for this week.",
         [saved(), count(5), band(*NORMAL)]),
    Case("greedy_focus",
         "Give me 3 greedy problems.",
         [saved(), count(3), tags_in("greedy"), band(*NORMAL)]),
    Case("challenge_any",
         "Challenge me: 3 hard problems.",
         [saved(), count(3), band(*HARDER)]),
    Case("rusty",
         "I'm rusty after a break. Give me 3 easy warm-up problems.",
         [saved(), count(3), band(*EASIER)]),
]

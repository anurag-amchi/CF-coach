"""The 0-token plan buttons (slice 7): swap / easier / harder on one plan item.

    POST /api/plans/current/items/{item_id}  {"action": "swap" | "easier" | "harder"}

Code picks the new problem, with no LLM call: the same tag as the item it replaces, rated
the same (swap), 100 lower (easier) or 100 higher (harder), passing the same filters
find_problems uses (unsolved, not from a running contest, not *special, no avoided tag,
not already in the plan), ranked by the same weakness-first score.

pick_replacement / apply_action are pure (unit-tested); the route in plans.py loads the
data and stores the result. Design reasons: docs/decisions.md #67.
"""

import json
from typing import Literal

import redis

from cf_coach.agent.tools import SavedConstraints, SavedItem, item_facts, problem_id, tag_skill
from cf_coach.analytics.selection import (
    MIN_PROBLEM_RATING, ProblemRow, Profile, WeaknessFirstStrategy, is_special,
    round_skill, running_contest_ids,
)

Action = Literal["swap", "easier", "harder"]
STEP = {"swap": 0, "easier": -100, "harder": 100}      # CF ratings are 100 apart
REASONS = {     # the model's reason was about the old problem, so code writes a new one
    "swap": "Swapped in by you: another {tag} problem at the same level.",
    "easier": "Made easier by you: a {tag} problem one level below the one it replaced.",
    "harder": "Made harder by you: a {tag} problem one level above the one it replaced.",
}
RUNNING_KEY = "cf:running_contests"
RUNNING_TTL_S = 300


class NoReplacement(Exception):
    """No problem fits; the message says why, for the page."""


def ranked_at(problems: list[ProblemRow], tag: str, rating: int, solved: set,
              running: set[int], avoid: set[str], profile: Profile) -> list[ProblemRow]:
    """Every problem a find_problems call could return for this tag at exactly this rating,
    best first (the weakness-first score, then newest contest, as select_candidates)."""
    score = WeaknessFirstStrategy().score
    fits = [p for p in problems
            if p.rating == rating and tag in p.tags
            and (p.contest_id, p.idx) not in solved and p.contest_id not in running
            and not is_special(p.tags) and not (avoid & set(p.tags))]
    return sorted(fits, key=lambda p: (-score(p, tag, profile), -p.contest_id, p.idx))


def pick_replacement(item: SavedItem, action: Action, plan_ids: set[str],
                     problems: list[ProblemRow], solved: set, running: set[int],
                     avoid: set[str], profile: Profile) -> ProblemRow:
    """The problem that takes `item`'s place. Raises NoReplacement.

    swap goes to the next problem after the current one in the ranked list (wrapping
    round), so pressing it again keeps moving forward instead of bouncing between two
    problems, and nothing has to be stored to remember what was shown.
    """
    rating = item.rating + STEP[action]
    if rating < MIN_PROBLEM_RATING:
        raise NoReplacement(f"{item.rating} is already the easiest Codeforces rating")
    ranked = ranked_at(problems, item.tag, rating, solved, running, avoid, profile)
    others = plan_ids - {item.id}                    # the plan's other problems stay out
    if action == "swap":
        ids = [problem_id(p.contest_id, p.idx) for p in ranked]
        start = ids.index(item.id) + 1 if item.id in ids else 0
        ranked = ranked[start:] + ranked[:start]     # rotate: the ones after it come first
    for p in ranked:
        pid = problem_id(p.contest_id, p.idx)
        if pid != item.id and pid not in others:
            return p
    what = "other " if action == "swap" else ""
    raise NoReplacement(f"no {what}unsolved {item.tag} problem rated {rating} to switch to")


def apply_action(items: list[SavedItem], item_id: str, action: Action,
                 problems: list[ProblemRow], solved: set, running: set[int],
                 constraints: SavedConstraints, profile: Profile) -> list[SavedItem]:
    """The plan's items with one replaced, still easiest first. Raises KeyError for an id
    that isn't in the plan, NoReplacement when nothing fits."""
    item = next((i for i in items if i.id == item_id), None)
    if item is None:
        raise KeyError(item_id)
    p = pick_replacement(item, action, {i.id for i in items}, problems, solved, running,
                         set(constraints.avoid_tags), profile)
    new = SavedItem(id=problem_id(p.contest_id, p.idx), contest_id=p.contest_id, idx=p.idx,
                    tag=item.tag, rating=p.rating,
                    gap=p.rating - round_skill(tag_skill(profile, item.tag)),
                    facts=item_facts(item.tag, p.rating, profile, from_backlog=False),
                    reason=REASONS[action].format(tag=item.tag))
    out = [new if i.id == item_id else i for i in items]
    return sorted(out, key=lambda s: s.gap)          # stable: same-level order is kept


def running_contests_cached(r: redis.Redis) -> set[int]:
    """Running contest ids, from Redis if fetched in the last 5 minutes. A button press
    shouldn't wait for CF (the rate limiter allows one call per 2 s, shared by everyone).
    Staleness is safe for the guardrail: the set holds every contest not FINISHED, also
    the upcoming ones (BEFORE), so a contest that starts inside those 5 minutes is
    already in it. A stale set can only keep a just-finished contest out a bit longer."""
    cached = r.get(RUNNING_KEY)
    if cached is not None:
        return set(json.loads(cached))
    ids = running_contest_ids()
    r.set(RUNNING_KEY, json.dumps(sorted(ids)), ex=RUNNING_TTL_S)
    return ids

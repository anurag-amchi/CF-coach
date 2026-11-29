"""The profile page's insight cards: short findings written by code, 0 AI tokens.

    build_insights(tags, rating, backlog, last_ac, never_tried, attempted, now) -> list[Insight]

Pure: it gets numbers the profile already computed (per-tag skill and signals, the upsolve
backlog, the last accepted submission, the never-tried tags with their problem counts, how
many problems the user tried) and turns them into at most one card per rule, in a fixed
order. A rule with nothing to say gives no card.

Topic cards only use topics with enough tries for *this* user: max(5, 2% of the problems
they tried). A heavy solver's rare topics (rainboy: schedules, 5 tries) barely move from the
start value, so with a flat 5 they always looked weakest. Tuned on 6 real handles (#85).

Each card has a plain sentence (`text`, for people who never used Codeforces' words) and a
`facts` line with the numbers behind it, like a plan item's facts line (#40): code writes
both, so the numbers are always right. The page shows the facts small and in monospace.

Thresholds start here and get tuned on real handles (design doc §5, decisions.md #84).
"""

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from cf_coach.analytics.selection import IGNORED_TAGS, MIN_ATTEMPTS
from cf_coach.analytics.signals import BacklogItem
from cf_coach.analytics.tag_profile import DEFAULT_START_RATING

MEASURED_SHARE = 0.02                # a topic card needs 2% of the user's tried problems (min 5)
GIVES_UP_RATE = 0.20                 # a measured topic given up this often gets a card
RUSTY_AFTER = timedelta(days=60)     # no accepted solution for this long = rusty
MAX_NEW_TAGS = 3                     # never-tried topics named on the card
NEW_TAG_MIN_PROBLEMS = 30            # a never-tried topic needs this many unsolved problems at
                                     # the user's level; fewer = a rare leftover (live: K_StA's
                                     # "expression parsing", 9), and "common" would be untrue
MAX_BACKLOG_TAGS = 3                 # topics listed on the upsolve card's facts line

# The order the cards appear in; not_enough_data takes weakest's place.
ORDER = ("not_enough_data", "weakest", "strongest", "gives_up", "upsolve", "rusty",
         "never_tried")
COUNT_WORDS = {1: "One", 2: "Two", 3: "Three"}
# CF writes every tag in lower case; sentences show these the way people write them.
# Facts lines keep CF's own spelling (they are data, like a plan item's facts).
TAG_NAMES = {"dp": "DP", "dsu": "DSU", "fft": "FFT", "2-sat": "2-SAT",
             "dfs and similar": "DFS and similar",
             "chinese remainder theorem": "Chinese remainder theorem"}


class TagLike(Protocol):
    """What a card needs from one tag: the profile's TagOut has these fields."""
    tag: str
    skill: int
    attempts: int
    abandon_rate: float


@dataclass(frozen=True)
class Insight:
    kind: str            # one of ORDER
    tag: str | None      # the topic the card is about, if it is about one
    text: str            # one plain sentence
    facts: str           # the numbers behind it


def build_insights(tags: list[TagLike], rating: int | None, backlog: list[BacklogItem],
                   last_ac: datetime | None, never_tried: dict[str, int], attempted: int,
                   now: datetime) -> list[Insight]:
    """The profile's cards, in ORDER. `tags` = every tag with its skill; `rating` = the CF
    rating (None = unrated: skills are measured from the 1400 start value); `never_tried` =
    tag -> unsolved problems at the user's level; `attempted` = problems the user tried."""
    floor = card_floor(attempted)
    measured = [t for t in tags if t.attempts >= floor and t.tag not in IGNORED_TAGS]
    cards = [
        *topic_cards(measured, rating, floor),
        upsolve_card(backlog),
        rusty_card(last_ac, now),
        never_tried_card(never_tried),
    ]
    found = [c for c in cards if c is not None]
    return sorted(found, key=lambda c: ORDER.index(c.kind))


def card_floor(attempted: int) -> int:
    """Tries a topic needs for a topic card: 5, or 2% of the tried problems if that's more.
    288 tried -> 6; 5,427 (rainboy) -> 109."""
    return max(MIN_ATTEMPTS, math.ceil(MEASURED_SHARE * attempted))


def topic_cards(measured: list[TagLike], rating: int | None, floor: int) -> list[Insight]:
    """Weakest, strongest and gives-up: only from topics with `floor`+ tries."""
    if not measured:
        return [Insight("not_enough_data", None,
                        "Not enough solves yet to measure your topics.",
                        f"a topic counts after {floor} tries")]
    base = rating if rating is not None else DEFAULT_START_RATING
    base_label = f"rating {base}" if rating is not None else f"start {base}"
    cards = []

    weakest = min(measured, key=lambda t: (t.skill, t.tag))
    behind = weakest.skill < base
    cards.append(Insight(
        "weakest", weakest.tag,
        f"{sentence_case(weakest.tag)} is where you're furthest behind your rating." if behind
        else f"{sentence_case(weakest.tag)} is your weakest topic.",
        f"skill {weakest.skill} · {base_label} · {weakest.attempts} tries"))

    if len(measured) >= 2:
        strongest = max(measured, key=lambda t: (t.skill, t.tag))
        tail = ", and you never give up on it." if strongest.abandon_rate == 0 else "."
        cards.append(Insight(
            "strongest", strongest.tag,
            f"{sentence_case(strongest.tag)} is your most solid topic{tail}",
            f"skill {strongest.skill} · {strongest.attempts} tries · "
            f"{percent(strongest.abandon_rate)} gave up"))

    quitter = max(measured, key=lambda t: (t.abandon_rate, t.tag))
    if quitter.abandon_rate >= GIVES_UP_RATE:
        cards.append(Insight(
            "gives_up", quitter.tag,
            f"You give up on {how_often(quitter.abandon_rate)} {tag_name(quitter.tag)} problems.",
            f"{percent(quitter.abandon_rate)} gave up · {quitter.attempts} tries"))
    return cards


def upsolve_card(backlog: list[BacklogItem]) -> Insight | None:
    if not backlog:
        return None
    counts = Counter(t for b in backlog for t in b.tags if t not in IGNORED_TAGS)
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    n = len(backlog)
    text = (f"{n} contest problem you tried and never solved." if n == 1
            else f"{n} contest problems you tried and never solved.")
    if top and n > 1:
        tag, k = top[0]
        name = tag_name(tag)
        text += f" All are {name}." if k == n else f" {k} are {name}." if k > 1 else ""
    elif top:
        text += f" It's a {tag_name(top[0][0])} problem."
    shown = " · ".join(f"{t} {k}" for t, k in top[:MAX_BACKLOG_TAGS])
    return Insight("upsolve", top[0][0] if top else None, text,
                   f"backlog {n}" + (f" · {shown}" if shown else ""))


def rusty_card(last_ac: datetime | None, now: datetime) -> Insight | None:
    if last_ac is None or now - last_ac <= RUSTY_AFTER:
        return None
    return Insight("rusty", None,
                   f"Your last solve was {time_ago(now - last_ac)} ago. "
                   "Expect the first few problems to feel slow.",
                   f"last AC {last_ac.day} {last_ac:%b %Y}")


def never_tried_card(never_tried: dict[str, int]) -> Insight | None:
    common = [(t, n) for t, n in never_tried.items() if n >= NEW_TAG_MIN_PROBLEMS]
    shown = sorted(common, key=lambda kv: (-kv[1], kv[0]))[:MAX_NEW_TAGS]
    if not shown:
        return None
    count = COUNT_WORDS[len(shown)]
    noun = "topic" if len(shown) == 1 else "topics"
    return Insight("never_tried", shown[0][0],
                   f"{count} common {noun} at your level you've never tried.",
                   " · ".join(f"{t} {n}" for t, n in shown) + " problems at your level")


# ---------- wording helpers ----------

def tag_name(tag: str) -> str:
    """How a sentence writes a CF tag: 'dp' -> 'DP'; most tags stay as CF writes them."""
    return TAG_NAMES.get(tag, tag)


def sentence_case(tag: str) -> str:
    """A tag starting a sentence: 'geometry' -> 'Geometry', 'dp' -> 'DP'."""
    name = tag_name(tag)
    return name[:1].upper() + name[1:]


def percent(rate: float) -> str:
    return f"{round(rate * 100)}%"


def how_often(rate: float) -> str:
    """0.29 -> 'about 1 in 3', 0.5 -> 'about half of your', 0.8 -> 'most of your'."""
    one_in = round(1 / rate)
    if one_in <= 1:
        return "most of your"
    if one_in == 2:
        return "about half of your"
    return f"about 1 in {one_in}"


def time_ago(gap: timedelta) -> str:
    days = gap.days
    if days >= 365:
        years = days // 365
        return "a year" if years == 1 else f"{years} years"
    months = days // 30
    return "a month" if months == 1 else f"{months} months"

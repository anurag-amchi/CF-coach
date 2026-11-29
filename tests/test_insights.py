"""The profile's insight cards (analytics/insights.py): code-written findings, 0 AI tokens.
Design: docs/superpowers/specs/2026-11-29-frontend-design.md §5, decisions.md #84."""

from datetime import datetime, timedelta, timezone

from cf_coach.analytics.insights import build_insights
from cf_coach.analytics.signals import BacklogItem
from cf_coach.api.contract import TagOut

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def tag(name, skill, attempts, abandon=0.0):
    return TagOut(tag=name, skill=skill, level=skill // 100 * 100, attempts=attempts,
                  solved=attempts, abandon_rate=abandon, avg_wrong_before_ac=None, backlog=0)


def backlog(*tag_lists):
    return [BacklogItem(2000 + i, "A", 1500, tuple(tags), NOW) for i, tags in enumerate(tag_lists)]


def insights(tags, rating=1400, items=(), last_ac=None, never_tried=None, attempted=0):
    """attempted=0 -> the card floor is the plain 5 tries (MIN_ATTEMPTS)."""
    return build_insights(tags, rating, list(items), last_ac, never_tried or {}, attempted, NOW)


def by_kind(result):
    return {i.kind: i for i in result}


def test_weakest_is_largest_gap_below_rating_among_measured():
    tags = [tag("dfs and similar", 1300, 3), tag("geometry", 1392, 7), tag("dp", 1415, 26)]
    weakest = by_kind(insights(tags))["weakest"]
    assert weakest.tag == "geometry"              # dfs has < 5 tries: not measured
    assert "1392" in weakest.facts and "7 tries" in weakest.facts
    assert not any(c.isdigit() for c in weakest.text)   # numbers live in facts


def test_strongest_needs_two_measured_topics():
    assert "strongest" not in by_kind(insights([tag("geometry", 1392, 7)]))
    two = by_kind(insights([tag("geometry", 1392, 7), tag("strings", 1398, 32)]))
    assert two["strongest"].tag == "strings"
    assert two["weakest"].tag == "geometry"


def test_gives_up_threshold():
    assert "gives_up" not in by_kind(insights([tag("geometry", 1392, 7, abandon=0.19)]))
    result = by_kind(insights([tag("geometry", 1392, 7, abandon=0.29),
                               tag("trees", 1450, 10, abandon=0.21)]))
    assert result["gives_up"].tag == "geometry"   # the highest rate wins
    assert "29%" in result["gives_up"].facts


def test_gives_up_ignores_unmeasured_topics():
    result = by_kind(insights([tag("geometry", 1392, 7), tag("flows", 1300, 2, abandon=1.0)]))
    assert "gives_up" not in result


def test_upsolve_counts_per_tag():
    items = backlog(["greedy"], ["greedy", "dp"], ["greedy"], ["dp"], ["math"], ["sortings"])
    up = by_kind(insights([tag("dp", 1415, 26)], items=items))["upsolve"]
    assert "6" in up.text and "greedy" in up.text
    assert up.facts.startswith("backlog 6 · greedy 3 · dp 2")
    assert "upsolve" not in by_kind(insights([tag("dp", 1415, 26)]))


def test_upsolve_skips_the_special_marker():
    up = by_kind(insights([], items=backlog(["*special", "math"])))["upsolve"]
    assert "*special" not in up.facts and "math" in up.text


def test_rusty_after_60_days():
    assert "rusty" not in by_kind(insights([], last_ac=NOW - timedelta(days=59)))
    assert "rusty" not in by_kind(insights([], last_ac=None))
    rusty = by_kind(insights([], last_ac=datetime(2025, 2, 1, tzinfo=timezone.utc)))["rusty"]
    assert rusty.facts == "last AC 1 Feb 2025"
    rusty = by_kind(insights([], last_ac=datetime(2025, 1, 21, tzinfo=timezone.utc)))["rusty"]
    assert rusty.facts == "last AC 21 Jan 2025"


def test_never_tried_max_three_most_problems_first():
    counts = {"bitmasks": 40, "two pointers": 90, "hashing": 35, "dsu": 31, "fft": 300}
    new = by_kind(insights([], never_tried=counts))["never_tried"]
    assert new.facts == "fft 300 · two pointers 90 · bitmasks 40 problems at your level"
    assert new.text.startswith("Three common topics")


def test_never_tried_needs_30_unsolved_problems():
    # an experienced user's leftovers are rare tags with few problems: no card (live: K_StA)
    assert "never_tried" not in by_kind(insights([], never_tried={"interactive": 24,
                                                                   "expression parsing": 9}))
    one = by_kind(insights([], never_tried={"geometry": 31, "dsu": 11}))["never_tried"]
    assert one.tag == "geometry" and one.text.startswith("One common topic")


def test_card_floor_scales_with_practice():
    # a heavy solver's rare topics barely move from the start value (live: rainboy's
    # "schedules", 5 tries): with 5,000 problems tried, a topic needs 2% = 100 tries
    tags = [tag("schedules", 1729, 5), tag("expression parsing", 1759, 16),
            tag("hashing", 2387, 148), tag("dp", 3501, 1415)]
    result = by_kind(insights(tags, rating=1702, attempted=5000))
    assert result["weakest"].tag == "hashing"
    assert result["strongest"].tag == "dp"


def test_not_enough_data_names_the_floor():
    assert by_kind(insights([tag("math", 820, 1)]))["not_enough_data"].facts         == "a topic counts after 5 tries"


def test_sentences_use_display_names():
    result = by_kind(insights([tag("dfs and similar", 1300, 9, abandon=0.5), tag("dp", 1500, 30)]))
    assert result["strongest"].text.startswith("DP is")
    assert "DFS and similar problems" in result["gives_up"].text
    assert result["weakest"].text.startswith("DFS and similar")


def test_no_measured_topics():
    result = insights([tag("implementation", 800, 3), tag("math", 820, 1)],
                      never_tried={"sortings": 215})
    assert [i.kind for i in result] == ["not_enough_data", "never_tried"]


def test_nothing_at_all_still_says_not_enough_data():
    assert [i.kind for i in insights([])] == ["not_enough_data"]


def test_order_is_fixed():
    tags = [tag("geometry", 1392, 7, abandon=0.29), tag("strings", 1398, 32)]
    result = insights(tags, items=backlog(["greedy"]), last_ac=NOW - timedelta(days=300),
                      never_tried={"bitmasks": 40})
    assert [i.kind for i in result] == [
        "weakest", "strongest", "gives_up", "upsolve", "rusty", "never_tried"]


def test_unrated_uses_1400():
    weakest = by_kind(insights([tag("geometry", 1392, 7), tag("dp", 1450, 9)], rating=None))
    assert weakest["weakest"].tag == "geometry"
    assert "start 1400" in weakest["weakest"].facts   # no CF rating: the start value

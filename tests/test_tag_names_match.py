"""frontend/src/lib/tags.ts keeps a copy of analytics/insights.py's TAG_NAMES (the page
writes "DP" in sentences the same way the cards do). This keeps the two equal (#105)."""
import re
from pathlib import Path

from cf_coach.analytics.insights import TAG_NAMES

TAGS_TS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib" / "tags.ts"


def ts_tag_names() -> dict[str, str]:
    block = re.search(r"TAG_NAMES[^=]*=\s*\{(.*?)\};", TAGS_TS.read_text(encoding="utf-8"), re.S)
    pairs = re.findall(r'"?([\w -]+?)"?\s*:\s*"([^"]+)"', block.group(1))
    return {k.strip(): v for k, v in pairs}


def test_the_frontend_copy_of_tag_names_matches_the_backend():
    assert ts_tag_names() == TAG_NAMES

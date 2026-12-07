"""The sync's page loop (sync/sync.py), without Codeforces: user.status is faked."""

from cf_coach.sync import sync


def pages_of(*sizes):
    """A fake user.status: newest first, ids counting down, `sizes` submissions per page."""
    total = sum(sizes)
    def fetch(handle, start, count):
        first = total - (start - 1)               # the id of the first one on this page
        return [{"id": first - i} for i in range(min(count, first))]
    return fetch


def test_on_page_gets_the_running_count(monkeypatch):
    monkeypatch.setattr(sync, "get_user_submissions", pages_of(500, 500, 37))
    seen = []
    new, pages = sync._fetch_new_submissions("rainboy", None, on_page=seen.append)
    assert (len(new), pages) == (1037, 3)
    assert seen == [500, 1000, 1037]               # what the waiting screen shows


def test_on_page_counts_only_new_submissions(monkeypatch):
    # an incremental sync stops at the cursor: 12 new ones, then old ids
    monkeypatch.setattr(sync, "get_user_submissions", pages_of(500))
    seen = []
    new, _ = sync._fetch_new_submissions("rainboy", 488, on_page=seen.append)
    assert len(new) == 12 and seen == [12]


def test_no_callback_still_works(monkeypatch):
    monkeypatch.setattr(sync, "get_user_submissions", pages_of(37))
    assert len(sync._fetch_new_submissions("x", None)[0]) == 37

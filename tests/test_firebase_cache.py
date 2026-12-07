"""The cached revocation check (decision #83): no network, Firebase calls replaced."""

import json

import pytest
import redis

from cf_coach.api import firebase
from cf_coach.api.firebase import (
    REVOCATION_CACHE_S, AuthFailed, FirebaseAuth, RevocationCache, UserState, is_revoked,
    revocation_key,
)


class FakeRedis:
    def __init__(self):
        self.data, self.ex = {}, {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key], self.ex[key] = value, ex

    def delete(self, key):
        self.data.pop(key, None)


class DownRedis:
    """Every call fails, like Redis being unreachable."""
    def get(self, key):
        raise redis.ConnectionError("down")

    def set(self, key, value, ex=None):
        raise redis.ConnectionError("down")

    delete = get


def counting_fetch(state):
    calls = []

    def fetch(uid):
        calls.append(uid)
        return state
    return fetch, calls


# ---------- the rule ----------

@pytest.mark.parametrize("issued_s, valid_after_ms, disabled, revoked", [
    (1000, 999_000, False, False),     # issued after the last revoke
    (1000, 1_000_000, False, False),   # same second: not before, so fine
    (1000, 1_000_001, False, True),    # issued before the last revoke
    (1000, 0, True, True),             # disabled user: always revoked
    (1000, 0, False, False),           # never revoked
])
def test_revoked_means_issued_before_the_last_revoke_or_disabled(issued_s, valid_after_ms,
                                                                 disabled, revoked):
    assert is_revoked(issued_s, UserState(valid_after_ms, disabled)) is revoked


# ---------- the cache ----------

def test_the_user_record_is_fetched_once_then_read_from_redis_for_60_s():
    r = FakeRedis()
    fetch, calls = counting_fetch(UserState(5000, False))
    cache = RevocationCache(r, fetch)
    assert cache.state("u1") == UserState(5000, False)
    assert cache.state("u1") == UserState(5000, False)
    assert calls == ["u1"]                                   # one Firebase call, not two
    assert r.ex[revocation_key("u1")] == REVOCATION_CACHE_S == 60
    assert json.loads(r.data[revocation_key("u1")]) == {"valid_after_ms": 5000, "disabled": False}


def test_forget_makes_the_next_check_ask_firebase_again():
    r = FakeRedis()
    fetch, calls = counting_fetch(UserState(0, False))
    cache = RevocationCache(r, fetch)
    cache.state("u1")
    cache.forget("u1")
    cache.state("u1")
    assert calls == ["u1", "u1"]


def test_with_redis_down_every_check_asks_firebase():
    fetch, calls = counting_fetch(UserState(0, False))
    cache = RevocationCache(DownRedis(), fetch)
    assert cache.state("u1") == UserState(0, False)
    cache.state("u1")
    cache.forget("u1")                                       # doesn't raise either
    assert calls == ["u1", "u1"]


# ---------- FirebaseAuth wired to the cache ----------

@pytest.fixture
def fb(monkeypatch):
    """A FirebaseAuth without initialize_app (no key file, no network): the SDK calls it
    makes are replaced on the `auth` module."""
    f = FirebaseAuth.__new__(FirebaseAuth)
    f.app = None
    f.users = {"u1": UserState(valid_after_ms=0, disabled=False)}
    f.fetches = []

    def fetch(uid):
        f.fetches.append(uid)
        return f.users[uid]
    f.revocations = RevocationCache(FakeRedis(), fetch)

    claims = {"uid": "u1", "email": "a@example.com", "email_verified": True,
              "auth_time": 1000, "iat": 1000, "firebase": {"sign_in_provider": "password"}}

    def verify(cookie, check_revoked, app, clock_skew_seconds):
        assert check_revoked is False                        # the slow path is never taken
        if cookie != "good":
            raise ValueError("bad cookie")
        return claims

    def revoke_refresh_tokens(uid, app):
        f.users[uid] = UserState(valid_after_ms=2_000_000, disabled=False)   # "now" > iat
    monkeypatch.setattr(firebase.auth, "verify_session_cookie", verify)
    monkeypatch.setattr(firebase.auth, "revoke_refresh_tokens", revoke_refresh_tokens)
    return f


def test_a_good_cookie_costs_one_firebase_lookup_per_cache_period(fb):
    for _ in range(5):
        assert fb.verify_session_cookie("good").uid == "u1"
    assert fb.fetches == ["u1"]


def test_a_bad_cookie_fails_without_a_lookup(fb):
    with pytest.raises(AuthFailed):
        fb.verify_session_cookie("forged")
    assert fb.fetches == []


def test_our_logout_ends_the_session_at_once_despite_the_cache(fb):
    fb.verify_session_cookie("good")                         # cached as "not revoked"
    fb.revoke("u1")
    with pytest.raises(AuthFailed):
        fb.verify_session_cookie("good")


def test_a_user_disabled_elsewhere_is_refused_once_the_cache_expires(fb):
    fb.verify_session_cookie("good")
    fb.users["u1"] = UserState(valid_after_ms=0, disabled=True)   # disabled in the console
    assert fb.verify_session_cookie("good").uid == "u1"           # still cached: allowed
    fb.revocations.r.data.clear()                                 # 60 s later
    with pytest.raises(AuthFailed):
        fb.verify_session_cookie("good")


def test_concurrent_first_calls_make_one_firebase_app(monkeypatch):
    # The profile page sends /api/me and /api/budget at once; on a fresh API both ran
    # get_firebase() in parallel threads, and the second initialize_app() raised -> 500.
    import threading
    import time
    from cf_coach.api import firebase

    made = []

    class Slow:
        def __init__(self):
            time.sleep(0.05)            # initialize_app + Redis: long enough to overlap
            made.append(self)

    monkeypatch.setattr(firebase, "FirebaseAuth", Slow)
    monkeypatch.setattr(firebase, "_firebase", None)
    got = []
    threads = [threading.Thread(target=lambda: got.append(firebase.get_firebase()))
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(made) == 1
    assert all(g is made[0] for g in got)

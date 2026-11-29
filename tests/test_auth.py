"""Sign-in, /me and logout through the real app, with Firebase and the DB faked."""

import time

import pytest
from fastapi.testclient import TestClient

from cf_coach.api import guest
from cf_coach.api.app import app
from cf_coach.api.auth import COOKIE
from cf_coach.api.common import get_redis, get_session
from cf_coach.db.models import Account
from cf_coach.api.firebase import AuthFailed, Identity, get_firebase


def who(uid="u1", provider="password", verified=True, signed_in_s_ago=10):
    return Identity(uid=uid, email=f"{uid}@example.com", email_verified=verified,
                    provider=provider, auth_time=int(time.time()) - signed_in_s_ago)


def token(name):
    return name.ljust(120, "x")      # the contract wants a JWT-sized string


class FakeFirebase:
    """Knows a fixed set of ID tokens; a cookie is "cookie-<uid>" until revoked."""
    def __init__(self, tokens):
        self.tokens = tokens                       # id token -> Identity
        self.sessions = {}                         # cookie -> Identity
        self.revoked = set()

    def verify_id_token(self, id_token):
        if id_token not in self.tokens:
            raise AuthFailed("bad token")
        return self.tokens[id_token]

    def create_session_cookie(self, id_token, expires_in):
        cookie = "cookie-" + self.tokens[id_token].uid
        self.sessions[cookie] = self.tokens[id_token]
        return cookie

    def verify_session_cookie(self, cookie):
        found = self.sessions.get(cookie)
        if found is None or found.uid in self.revoked:
            raise AuthFailed("bad cookie")
        return found

    def revoke(self, uid):
        self.revoked.add(uid)


class FakeDb:
    """The session calls the auth routes make: accounts in a dict, no synced CF users."""
    def __init__(self):
        self.accounts = {}

    def get(self, model, key):
        return self.accounts.get(key)

    def add(self, obj):
        self.accounts[obj.uid] = obj

    def commit(self):
        pass

    def scalar(self, stmt):                        # find_user: nobody synced
        return None


TOKENS = {
    token("ok"): who(),
    token("google"): who(uid="g1", provider="google.com"),
    token("unverified"): who(uid="u2", verified=False),
    token("old"): who(uid="u3", signed_in_s_ago=3600),
    token("anon"): who(uid="u4", provider="anonymous"),
}


class FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None, keepttl=False):
        self.data[key] = value

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)


class FakeStore:
    """Stands in for DbPlanStore: records what would be written to the plans table."""
    saved = []

    def __init__(self, session):
        pass

    def save(self, handle, constraints, items):
        FakeStore.saved.append((handle, constraints, items))
        return 41 + len(FakeStore.saved)


@pytest.fixture
def env(monkeypatch):
    fb, db = FakeFirebase(TOKENS), FakeDb()
    r = FakeRedis()
    FakeStore.saved = []
    monkeypatch.setattr(guest, "DbPlanStore", FakeStore)
    app.dependency_overrides[get_firebase] = lambda: fb
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[get_redis] = lambda: r
    db.redis = r
    # https: a Secure cookie is only stored and sent back over HTTPS
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    yield client, fb, db
    app.dependency_overrides.clear()


def sign_in(client, name="ok"):
    return client.post("/api/auth/session", json={"id_token": token(name)})


def test_sign_in_sets_a_locked_down_cookie_and_creates_the_account(env):
    client, fb, db = env
    r = sign_in(client)
    assert r.status_code == 200
    assert r.json() == {"email": "u1@example.com", "email_verified": True,
                        "sign_in_provider": "password", "handle": None}
    set_cookie = r.headers["set-cookie"]
    assert set_cookie.startswith(f"{COOKIE}=cookie-u1;")
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=432000"):
        assert flag in set_cookie                  # 432000 s = 5 days
    assert list(db.accounts) == ["u1"]


def test_signing_in_again_reuses_the_account(env):
    client, fb, db = env
    sign_in(client)
    sign_in(client)
    assert list(db.accounts) == ["u1"]


def test_me_and_linking_a_handle(env):
    client, fb, db = env
    sign_in(client, "google")
    assert client.get("/api/me").json()["sign_in_provider"] == "google.com"
    r = client.patch("/api/me", json={"handle": "TitanCoder1258"})
    assert r.status_code == 200 and r.json()["handle"] == "TitanCoder1258"
    assert client.get("/api/me").json()["handle"] == "TitanCoder1258"
    assert client.patch("/api/me", json={"handle": "no!"}).status_code == 422


@pytest.mark.parametrize("name, status, code", [
    ("unverified", 403, "email_not_verified"),
    ("old", 401, "unauthorized"),             # signed in an hour ago: sign in again
    ("anon", 401, "unauthorized"),            # a method we didn't turn on
    ("forged", 401, "unauthorized"),          # Firebase doesn't know this token
])
def test_a_refused_sign_in_gets_no_cookie_and_no_account(env, name, status, code):
    client, fb, db = env
    r = sign_in(client, name)
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)
    assert "set-cookie" not in r.headers
    assert db.accounts == {}


def test_me_without_a_cookie_is_sign_in_required(env):
    client, fb, db = env
    r = client.get("/api/me")
    assert (r.status_code, r.json()["error"]["code"]) == (401, "sign_in_required")


def test_logout_ends_the_session_even_for_a_copied_cookie(env):
    client, fb, db = env
    sign_in(client)
    stolen = client.cookies[COOKIE]
    r = client.post("/api/auth/logout")
    assert r.status_code == 204
    assert COOKIE not in client.cookies           # the browser drops it
    client.cookies.set(COOKIE, stolen)            # someone kept a copy
    r = client.get("/api/me")
    assert (r.status_code, r.json()["error"]["code"]) == (401, "unauthorized")


def test_logout_without_a_session_still_succeeds(env):
    client, fb, db = env
    assert client.post("/api/auth/logout").status_code == 204


# ---------- claiming a guest plan at sign-in (slice 4c-3) ----------

GID = "c" * 32
ITEM = {"id": "2000B", "contest_id": 2000, "idx": "B", "tag": "dp", "rating": 1400, "gap": 0,
        "facts": "dp skill 1415 (level 1400) · 1400 = level +0", "reason": "why"}


def guest_plan(db, handle="TitanCoder1258"):
    """Put a guest plan in the fake Redis, as a guest run would have, and send its cookie."""
    guest.RedisPlanStore(db.redis, GID).save(
        handle, guest.SavedConstraints(hours=None, avoid_tags=[]),
        [guest.SavedItem.model_validate(ITEM)])


@pytest.mark.parametrize("account, plan, expected", [
    (None, "TitanCoder1258", "TitanCoder1258"),            # no handle yet: take the plan's
    ("TitanCoder1258", "titancoder1258", "TitanCoder1258"),  # same handle, any case: keep ours
    ("tourist", "TitanCoder1258", None),                   # someone else's plan: don't claim
])
def test_claim_handle(account, plan, expected):
    assert guest.claim_handle(account, plan) == expected


def test_sign_in_claims_the_guest_plan_and_links_its_handle(env):
    client, fb, db = env
    guest_plan(db)
    client.cookies.set(guest.GUEST_COOKIE, GID)
    r = sign_in(client)
    assert r.status_code == 200 and r.json()["handle"] == "TitanCoder1258"
    (handle, constraints, items), = FakeStore.saved
    assert handle == "TitanCoder1258" and items[0].id == "2000B"
    assert db.redis.get(guest.guest_plan_key(GID)) is None        # moved, not copied
    # the reply tells the browser to drop the guest cookie (Max-Age=0); checked on the
    # header because the test jar files a hand-set cookie under another domain
    dropped = [h for h in r.headers.get_list("set-cookie") if h.startswith("cfc_guest=")]
    assert len(dropped) == 1 and "Max-Age=0" in dropped[0]
    assert db.accounts["u1"].handle == "TitanCoder1258"


def test_a_guest_plan_for_another_handle_is_left_alone(env):
    client, fb, db = env
    db.accounts["u1"] = Account(uid="u1", email="u1@example.com", handle="tourist")
    guest_plan(db, handle="TitanCoder1258")
    client.cookies.set(guest.GUEST_COOKIE, GID)
    r = sign_in(client)
    assert r.status_code == 200 and r.json()["handle"] == "tourist"
    assert FakeStore.saved == []                                  # tourist's plan untouched
    assert db.redis.get(guest.guest_plan_key(GID)) is not None
    assert not any(h.startswith("cfc_guest=") for h in r.headers.get_list("set-cookie"))


def test_a_showcase_copy_is_never_claimed(env):
    # A guest pressed Swap on tourist's showcase plan (a copy in their slot), then signed
    # up. The copy says nothing about who they are: no plan claimed, no handle linked, so
    # the page asks "Which Codeforces username is yours?" (#105 item 1).
    client, fb, db = env
    guest.RedisPlanStore(db.redis, GID, from_showcase=True).save(
        "tourist", guest.SavedConstraints(hours=None, avoid_tags=[]),
        [guest.SavedItem.model_validate(ITEM)])
    client.cookies.set(guest.GUEST_COOKIE, GID)
    r = sign_in(client)
    assert r.status_code == 200 and r.json()["handle"] is None
    assert FakeStore.saved == []
    assert db.accounts["u1"].handle is None


def test_a_showcase_copy_keeps_its_mark_after_a_button_press():
    r = FakeRedis()
    guest.RedisPlanStore(r, GID, from_showcase=True).save(
        "tourist", guest.SavedConstraints(hours=None, avoid_tags=[]),
        [guest.SavedItem.model_validate(ITEM)])
    assert guest.save_guest_items(r, GID, [guest.SavedItem.model_validate(ITEM)])
    assert guest.load_guest_plan(r, GID).from_showcase is True


def test_sign_in_with_a_guest_cookie_but_no_plan_claims_nothing(env):
    client, fb, db = env
    client.cookies.set(guest.GUEST_COOKIE, GID)
    assert sign_in(client).status_code == 200
    assert FakeStore.saved == []


def test_a_refused_sign_in_claims_nothing(env):
    client, fb, db = env
    guest_plan(db)
    client.cookies.set(guest.GUEST_COOKIE, GID)
    assert sign_in(client, "unverified").status_code == 403
    assert FakeStore.saved == [] and db.redis.get(guest.guest_plan_key(GID)) is not None

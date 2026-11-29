"""The only file that talks to Firebase (decision #53). Four calls:

  verify_id_token        the browser's sign-in proof (a JWT signed by Google, valid 1 h)
  create_session_cookie  swaps that proof for a longer session (we choose: 5 days)
  verify_session_cookie  checks the cookie on every signed-in request
  revoke                 ends every session of a user (logout)

Each failure Firebase can raise for a bad, expired or revoked token, or a disabled user,
becomes one AuthFailed, so the routes (and the fake in the tests) handle a single error.

Speed (decision #83): checking a cookie's signature is local (~1 ms, Google's public keys
are cached). Checking whether it was revoked needs the user's record from Firebase
(get_user, ~300 ms), so that record is cached in Redis for REVOCATION_CACHE_S. Our own
logout deletes the cached record, so it takes effect at once; a revocation made outside
this app (Firebase console, a password change) takes up to REVOCATION_CACHE_S.

Needs GOOGLE_APPLICATION_CREDENTIALS in .env: the path to the service-account key file,
kept outside the repo. The key lets this server create session cookies for the project.
"""

import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import timedelta

import firebase_admin
import redis
from dotenv import load_dotenv
from firebase_admin import auth

from cf_coach.api.common import get_redis

log = logging.getLogger("cf_coach.api")

# Allowed clock difference between this machine and Google's when checking a token's
# issued-at / expiry times. A laptop clock a few seconds off would otherwise fail
# fresh tokens with "used too early".
CLOCK_SKEW_S = 10
REVOCATION_CACHE_S = 60


class AuthFailed(Exception):
    """The token or cookie is bad, expired or revoked, or its user is disabled."""


@dataclass(frozen=True)
class UserState:
    """The two fields of a Firebase user record that decide revocation."""
    valid_after_ms: int    # sessions issued before this moment are revoked (Unix ms)
    disabled: bool


def is_revoked(issued_at_s: int, state: UserState) -> bool:
    """Firebase's own rule (what check_revoked=True does): a disabled user, or a cookie
    issued before the user's last revoke."""
    return state.disabled or issued_at_s * 1000 < state.valid_after_ms


def revocation_key(uid: str) -> str:
    return f"auth:user:{uid}"


class RevocationCache:
    """UserState per uid: from Redis if it's there, else from `fetch` (Firebase), then kept
    for REVOCATION_CACHE_S. If Redis is down it just calls `fetch` every time: slower,
    never less safe."""

    def __init__(self, r: redis.Redis, fetch: Callable[[str], UserState]):
        self.r, self.fetch = r, fetch

    def state(self, uid: str) -> UserState:
        try:
            raw = self.r.get(revocation_key(uid))
            if raw:
                return UserState(**json.loads(raw))
        except redis.RedisError:
            log.warning("redis down: checking revocation with Firebase directly")
        state = self.fetch(uid)
        try:
            self.r.set(revocation_key(uid), json.dumps(asdict(state)), ex=REVOCATION_CACHE_S)
        except redis.RedisError:
            pass
        return state

    def forget(self, uid: str) -> None:
        """After a revoke: the next request reads the new record from Firebase."""
        try:
            self.r.delete(revocation_key(uid))
        except redis.RedisError:
            log.warning("redis down: could not forget %s (expires in %d s)",
                        uid, REVOCATION_CACHE_S)


@dataclass(frozen=True)
class Identity:
    """Who a token or session cookie belongs to: the claims the routes use."""
    uid: str
    email: str
    email_verified: bool
    provider: str          # "password" or "google.com" (the two methods turned on)
    auth_time: int         # when the user actually signed in (Unix seconds)


def identity(claims: dict) -> Identity:
    """Pick the fields we use out of a decoded token or cookie (a dict of claims)."""
    return Identity(uid=claims["uid"], email=claims.get("email", ""),
                    email_verified=bool(claims.get("email_verified")),
                    provider=claims["firebase"]["sign_in_provider"],
                    auth_time=int(claims["auth_time"]))


class FirebaseAuth:
    def __init__(self):
        load_dotenv()
        if "GOOGLE_APPLICATION_CREDENTIALS" not in os.environ:
            raise KeyError("GOOGLE_APPLICATION_CREDENTIALS")   # fail early, by name
        # No arguments: the SDK reads the key file named by GOOGLE_APPLICATION_CREDENTIALS
        self.app = firebase_admin.initialize_app()
        self.revocations = RevocationCache(get_redis(), self.fetch_user_state)

    def fetch_user_state(self, uid: str) -> UserState:
        """The ~300 ms call: the user's record from Firebase."""
        try:
            user = auth.get_user(uid, app=self.app)
        except auth.UserNotFoundError as e:
            raise AuthFailed(str(e)) from e           # deleted user: no session survives
        return UserState(valid_after_ms=user.tokens_valid_after_timestamp or 0,
                         disabled=user.disabled)

    def verify_id_token(self, id_token: str) -> Identity:
        try:
            # check_revoked: also refuse a token issued before the user's last logout
            claims = auth.verify_id_token(id_token, app=self.app, check_revoked=True,
                                          clock_skew_seconds=CLOCK_SKEW_S)
        except (auth.InvalidIdTokenError, auth.UserDisabledError, ValueError) as e:
            raise AuthFailed(str(e)) from e
        return identity(claims)

    def create_session_cookie(self, id_token: str, expires_in: timedelta) -> str:
        try:
            return auth.create_session_cookie(id_token, expires_in, app=self.app)
        except (auth.InvalidIdTokenError, ValueError) as e:
            raise AuthFailed(str(e)) from e

    def verify_session_cookie(self, cookie: str) -> Identity:
        try:
            # Signature, expiry, project: checked here, no network (~1 ms).
            claims = auth.verify_session_cookie(cookie, check_revoked=False, app=self.app,
                                                clock_skew_seconds=CLOCK_SKEW_S)
        except (auth.InvalidSessionCookieError, ValueError) as e:
            raise AuthFailed(str(e)) from e
        # Revoked or disabled? The same rule as check_revoked=True, on a cached record.
        if is_revoked(int(claims["iat"]), self.revocations.state(claims["uid"])):
            raise AuthFailed("session revoked or user disabled")
        return identity(claims)

    def revoke(self, uid: str) -> None:
        """Firebase can't end one session; this ends all of them (every device)."""
        auth.revoke_refresh_tokens(uid, app=self.app)
        self.revocations.forget(uid)              # our logout counts at once, not in 60 s


_firebase = None
_firebase_lock = threading.Lock()


def get_firebase() -> FirebaseAuth:
    """Made on first use, like get_engine / get_redis: initialize_app may run only once.

    Plain `def` dependencies run in a thread pool, so two first requests can arrive here at
    the same moment (the profile sends /api/me and /api/budget together): the lock makes
    the second wait for the first's app instead of making its own and crashing (#96)."""
    global _firebase
    if _firebase is None:
        with _firebase_lock:
            if _firebase is None:           # another thread may have made it while we waited
                _firebase = FirebaseAuth()
    return _firebase

"""Dashboard access (section 8.5): one account, blocking, sessions.

- Single account: DASHBOARD_USERNAME + DASHBOARD_PASSWORD_HASH (scrypt).
- The name and the hash are compared in constant time; the password hash
  is always computed, even for a wrong name. One error message only.
- LOGIN_MAX_FAILURES failures within LOGIN_WINDOW_S from one address ->
  that address is blocked for LOGIN_BLOCK_S (attempts while blocked are
  logged "blocked" and do not extend the block).
- Session: logout after SESSION_IDLE_S without activity, SESSION_MAX_S at
  most after the login.
- Every attempt is written to access_log (success, failure, blocked).

Nothing here depends on NiceGUI: the pages only call these functions.
"""

from __future__ import annotations

import hmac
import logging
from enum import Enum
from typing import MutableMapping

from .. import config
from ..hash_password import verify_password
from ..storage import ACCESS_BLOCKED, ACCESS_FAILURE, ACCESS_SUCCESS, Storage

log = logging.getLogger(__name__)

# Keys of the session (NiceGUI app.storage.user, kept on the server).
SESSION_USER = "user"
SESSION_LOGIN_AT = "login_at"
SESSION_LAST_SEEN = "last_seen"


class LoginResult(Enum):
    SUCCESS = ACCESS_SUCCESS
    FAILURE = ACCESS_FAILURE
    BLOCKED = ACCESS_BLOCKED


class Authenticator:
    def __init__(self, storage: Storage, username: str, password_hash: str) -> None:
        self.storage = storage
        self._username = username.encode("utf-8")
        self._password_hash = password_hash

    def is_blocked(self, address: str, now: int) -> bool:
        window = config.LOGIN_WINDOW_S * 1000
        block = config.LOGIN_BLOCK_S * 1000
        count = config.LOGIN_MAX_FAILURES
        times = self.storage.failure_times(address, now - window - block)
        # Blocked if some failure completed a series of `count` failures in
        # the window, and happened less than `block` ago.
        for i in range(count - 1, len(times)):
            if times[i] - times[i - count + 1] <= window and now - times[i] < block:
                return True
        return False

    def login(self, username: str, password: str, address: str, now: int) -> LoginResult:
        """Check one login attempt (slow on purpose: scrypt)."""
        if self.is_blocked(address, now):
            result = LoginResult.BLOCKED
        else:
            name_ok = hmac.compare_digest(username.encode("utf-8"), self._username)
            password_ok = verify_password(password, self._password_hash)
            result = LoginResult.SUCCESS if name_ok and password_ok else LoginResult.FAILURE
        self.storage.log_access(address, result.value, now)
        # Never log the name typed, the password or the hash.
        log.info("dashboard login from %s: %s", address, result.value)
        return result


# --- sessions --------------------------------------------------------------
def open_session(session: MutableMapping, username: str, now: int) -> None:
    session.clear()
    session[SESSION_USER] = username
    session[SESSION_LOGIN_AT] = now
    session[SESSION_LAST_SEEN] = now


def close_session(session: MutableMapping) -> None:
    session.clear()


def session_user(session: MutableMapping, now: int) -> str | None:
    """Name of the logged-in user, or None if the session is not valid."""
    user = session.get(SESSION_USER)
    login_at = session.get(SESSION_LOGIN_AT)
    last_seen = session.get(SESSION_LAST_SEEN)
    if not user or not isinstance(login_at, int) or not isinstance(last_seen, int):
        return None
    if now - login_at >= config.SESSION_MAX_S * 1000:
        return None
    if now - last_seen >= config.SESSION_IDLE_S * 1000:
        return None
    return user


def touch_session(session: MutableMapping, now: int) -> None:
    """Record a user action (resets the inactivity delay)."""
    if session.get(SESSION_USER):
        session[SESSION_LAST_SEEN] = now

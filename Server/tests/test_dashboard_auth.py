"""Tests of smarthouse.dashboard.auth (section 8.5, acceptance section 12).

Run from Server/:  python -m unittest discover -s tests -v
"""

import tempfile
import unittest
from pathlib import Path

from smarthouse import config
from smarthouse.dashboard import auth
from smarthouse.dashboard.auth import Authenticator, LoginResult
from smarthouse.hash_password import hash_password
from smarthouse.storage import Storage

T0 = 1_795_000_000_000
MIN = 60_000
USER = "admin-example"          # placeholders only
PASSWORD = "password-example"
ADDRESS = "172.20.10.5"


class AuthenticatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = hash_password(PASSWORD)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Storage(Path(self.tmp.name) / "smarthouse.db")
        self.auth = Authenticator(self.db, USER, self.password_hash)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def results(self):
        return [r["result"] for r in self.db._rows("SELECT result FROM access_log ORDER BY id")]

    def fail(self, at, address=ADDRESS):
        return self.auth.login(USER, "wrong-example", address, at)

    def test_success_and_failures(self):
        self.assertIs(self.auth.login(USER, PASSWORD, ADDRESS, T0), LoginResult.SUCCESS)
        self.assertIs(self.auth.login(USER, "wrong-example", ADDRESS, T0), LoginResult.FAILURE)
        self.assertIs(self.auth.login("other-example", PASSWORD, ADDRESS, T0),
                      LoginResult.FAILURE)
        self.assertIs(self.auth.login("", "", ADDRESS, T0), LoginResult.FAILURE)
        self.assertEqual(self.results(), ["success", "failure", "failure", "failure"])

    def test_access_log_keeps_no_secret(self):
        self.auth.login(USER, PASSWORD, ADDRESS, T0)
        dump = "\n".join(str(tuple(r)) for r in self.db._rows("SELECT * FROM access_log"))
        self.assertNotIn(PASSWORD, dump)
        self.assertNotIn(USER, dump)

    def test_blocked_after_5_failures(self):
        for i in range(config.LOGIN_MAX_FAILURES):
            self.assertIs(self.fail(T0 + i * MIN), LoginResult.FAILURE)
        last = T0 + 4 * MIN
        # Even the right password is refused while blocked.
        self.assertIs(self.auth.login(USER, PASSWORD, ADDRESS, last + MIN), LoginResult.BLOCKED)
        self.assertEqual(self.results()[-1], "blocked")
        # Another address is not blocked.
        self.assertIs(self.auth.login(USER, PASSWORD, "172.20.10.6", last + MIN),
                      LoginResult.SUCCESS)
        # Blocked attempts do not extend the block: free 15 min after the 5th failure.
        self.assertIs(self.auth.login(USER, PASSWORD, ADDRESS, last + 14 * MIN),
                      LoginResult.BLOCKED)
        self.assertIs(self.auth.login(USER, PASSWORD, ADDRESS, last + 15 * MIN),
                      LoginResult.SUCCESS)

    def test_failures_spread_over_more_than_15_min_do_not_block(self):
        for i in range(config.LOGIN_MAX_FAILURES):
            self.fail(T0 + i * 4 * MIN)          # 5 failures over 16 min
        self.assertFalse(self.auth.is_blocked(ADDRESS, T0 + 16 * MIN + 1))

    def test_four_failures_do_not_block(self):
        for i in range(config.LOGIN_MAX_FAILURES - 1):
            self.fail(T0 + i)
        self.assertIs(self.auth.login(USER, PASSWORD, ADDRESS, T0 + 10), LoginResult.SUCCESS)


class SessionTest(unittest.TestCase):
    def test_valid_session(self):
        session = {}
        auth.open_session(session, USER, T0)
        self.assertEqual(auth.session_user(session, T0 + MIN), USER)

    def test_idle_timeout(self):
        session = {}
        auth.open_session(session, USER, T0)
        idle = config.SESSION_IDLE_S * 1000
        self.assertEqual(auth.session_user(session, T0 + idle - 1), USER)
        self.assertIsNone(auth.session_user(session, T0 + idle))
        auth.touch_session(session, T0 + idle - 1)       # activity resets the delay
        self.assertEqual(auth.session_user(session, T0 + idle), USER)

    def test_max_duration_even_with_activity(self):
        session = {}
        auth.open_session(session, USER, T0)
        maximum = config.SESSION_MAX_S * 1000
        for at in range(T0, T0 + maximum, 10 * MIN):
            auth.touch_session(session, at)
        auth.touch_session(session, T0 + maximum - 1)
        self.assertEqual(auth.session_user(session, T0 + maximum - 1), USER)
        self.assertIsNone(auth.session_user(session, T0 + maximum))

    def test_closed_or_invalid_sessions(self):
        session = {}
        auth.open_session(session, USER, T0)
        auth.close_session(session)
        self.assertIsNone(auth.session_user(session, T0))
        for bad in ({}, {"user": USER}, {"user": USER, "login_at": "x", "last_seen": T0},
                    {"user": "", "login_at": T0, "last_seen": T0}):
            with self.subTest(session=bad):
                self.assertIsNone(auth.session_user(bad, T0))

    def test_touch_without_session_does_nothing(self):
        session = {}
        auth.touch_session(session, T0)
        self.assertEqual(session, {})


if __name__ == "__main__":
    unittest.main()

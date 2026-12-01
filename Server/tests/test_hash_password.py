"""Tests of smarthouse.hash_password (section 8.5).

Run from Server/:  python -m unittest discover -s tests -v
"""

import base64
import contextlib
import io
import unittest
from unittest import mock

from smarthouse import hash_password as hp

PASSWORD = "password-example"   # placeholder only


class HashTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stored = hp.hash_password(PASSWORD)

    def test_format(self):
        scheme, n, r, p, salt, digest = self.stored.split("$")
        self.assertEqual((scheme, n, r, p), ("scrypt", "16384", "8", "1"))
        self.assertEqual(len(base64.b64decode(salt)), 16)
        self.assertEqual(len(base64.b64decode(digest)), 32)
        self.assertNotIn(PASSWORD, self.stored)

    def test_random_salt(self):
        self.assertNotEqual(hp.hash_password(PASSWORD), self.stored)

    def test_verify(self):
        self.assertTrue(hp.verify_password(PASSWORD, self.stored))
        self.assertFalse(hp.verify_password("wrong-example", self.stored))
        self.assertFalse(hp.verify_password("", self.stored))

    def test_empty_password_refused(self):
        with self.assertRaises(ValueError):
            hp.hash_password("")

    def test_malformed_hash_never_matches(self):
        scheme, n, r, p, salt, digest = self.stored.split("$")
        for stored in ("", "hash-example", "scrypt$1$2$3",
                       f"bcrypt${n}${r}${p}${salt}${digest}",
                       f"scrypt$1000${r}${p}${salt}${digest}",        # n not a power of 2
                       f"scrypt${2 ** 30}${r}${p}${salt}${digest}",   # n too large
                       f"scrypt${n}${r}${p}$!!!${digest}",            # bad base64
                       f"scrypt${n}${r}${p}${salt}$"):
            with self.subTest(stored=stored):
                self.assertFalse(hp.verify_password(PASSWORD, stored))


class ToolTest(unittest.TestCase):
    def run_tool(self, *answers):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("getpass.getpass", side_effect=list(answers)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hp.main()
        return code, out.getvalue(), err.getvalue()

    def test_prints_env_line(self):
        code, out, _ = self.run_tool(PASSWORD, PASSWORD)
        self.assertEqual(code, 0)
        name, value = out.strip().split("=", 1)
        self.assertEqual(name, "DASHBOARD_PASSWORD_HASH")
        self.assertTrue(hp.verify_password(PASSWORD, value))
        self.assertNotIn(PASSWORD, out)

    def test_mismatch_or_empty(self):
        for answers in ((PASSWORD, "other-example"), ("",)):
            with self.subTest(answers=answers):
                code, out, err = self.run_tool(*answers)
                self.assertEqual((code, out), (1, ""))
                self.assertNotIn(PASSWORD, err)


if __name__ == "__main__":
    unittest.main()

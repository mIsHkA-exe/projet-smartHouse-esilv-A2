"""Dashboard password hashing (scrypt, section 8.5).

Format stored in DASHBOARD_PASSWORD_HASH:
    scrypt$<n>$<r>$<p>$<salt base64>$<hash base64>
with n = 2^14, r = 8, p = 1 and a random 16-byte salt.

Tool (asks the password without showing it, prints the line for .env):
    python -m smarthouse.hash_password
"""

from __future__ import annotations

import base64
import binascii
import getpass
import hashlib
import hmac
import secrets
import sys

SCHEME = "scrypt"
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
HASH_BYTES = 32
# Limits when reading a stored hash (a tampered .env must not freeze the server).
_MAX_N = 2 ** 20
_MAX_R = 32
_MAX_P = 16


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, length: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          maxmem=256 * 1024 * 1024, dklen=length)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def hash_password(password: str) -> str:
    """Return the line to store in DASHBOARD_PASSWORD_HASH."""
    if not password:
        raise ValueError("empty password")
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, HASH_BYTES)
    return f"{SCHEME}${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against a stored hash, in constant time.

    A malformed stored hash never matches (and is never an exception).
    """
    try:
        scheme, n_text, r_text, p_text, salt_text, hash_text = stored.split("$")
        n, r, p = int(n_text), int(r_text), int(p_text)
        salt = base64.b64decode(salt_text, validate=True)
        expected = base64.b64decode(hash_text, validate=True)
    except (ValueError, binascii.Error):
        return False
    if (scheme != SCHEME or not 2 <= n <= _MAX_N or n & (n - 1)
            or not 1 <= r <= _MAX_R or not 1 <= p <= _MAX_P
            or not salt or not 16 <= len(expected) <= 64):
        return False
    digest = _scrypt(password, salt, n, r, p, len(expected))
    return hmac.compare_digest(digest, expected)


def main() -> int:
    password = getpass.getpass("Mot de passe du dashboard : ")
    if not password:
        print("Mot de passe vide : abandon.", file=sys.stderr)
        return 1
    if getpass.getpass("Confirmer le mot de passe : ") != password:
        print("Les deux saisies diffèrent : abandon.", file=sys.stderr)
        return 1
    print(f"DASHBOARD_PASSWORD_HASH={hash_password(password)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

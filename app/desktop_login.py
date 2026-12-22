"""
One-time codes that finish a Google or Microsoft sign-in for the desktop app.

The app makes up a secret and sends only its SHA-256 (the challenge) along when
it opens the browser. The code that comes back through the browser works once,
for a minute, and only together with that secret, so a code that leaks from the
browser's history or address bar is worth nothing. This is the PKCE idea from
RFC 7636. Kept in memory: PrintBridge runs as a single process.
"""

import hashlib
import hmac
import secrets
import threading
import time

LIFETIME = 60


class OneTimeCodes:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._codes: dict[str, tuple[int, str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, user_id: int, challenge: str) -> str:
        code = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._codes = {c: entry for c, entry in self._codes.items() if entry[2] > now}
            self._codes[code] = (user_id, challenge, now + LIFETIME)
        return code

    def redeem(self, code: str, verifier: str) -> int | None:
        """The user this code was made for, or None. A code is used up even if
        the secret is wrong."""
        with self._lock:
            entry = self._codes.pop(code, None)
        if not entry:
            return None
        user_id, challenge, expires = entry
        if expires <= self._clock():
            return None
        matches = hmac.compare_digest(hashlib.sha256(verifier.encode()).hexdigest(), challenge)
        return user_id if matches else None

"""
Limits on guessing passwords and quick codes.

Only failures count, so a whole office pairing with a valid code, or people
signing in normally, never runs into a limit. Counts are kept in memory:
PrintBridge runs as a single process, and a restart clearing them is fine.
"""

import ipaddress
import threading
import time


def client_key(host: str | None) -> str:
    """The address to count against. One IPv6 machine can normally use any
    address in its /64 network, so those are counted together."""
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return host or "unknown"
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


class FailureLimiter:
    """Allows `limit` failures per key in any `window` seconds."""

    def __init__(self, limit: int, window: float, clock=time.monotonic):
        self.limit = limit
        self.window = window
        self._clock = clock
        self._attempts: dict[object, list[float]] = {}
        self._lock = threading.Lock()
        self._next_cleanup = 0.0

    def start(self, key) -> int:
        """Call before checking a password or code. Returns 0 if the attempt
        may go ahead, otherwise the number of seconds to wait.

        The attempt counts as a failure until `succeeded` is called, so many
        requests sent at the same moment can't all slip in under the limit."""
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            recent = [t for t in self._attempts.get(key, []) if now - t < self.window]
            if len(recent) >= self.limit:
                self._attempts[key] = recent
                return max(1, int(self.window - (now - recent[0])) + 1)
            self._attempts[key] = recent + [now]
            return 0

    def succeeded(self, key, forget_failures: bool = False):
        """The attempt was good: stop counting it, or drop the key's earlier
        failures too."""
        with self._lock:
            attempts = self._attempts.get(key)
            if not attempts:
                return
            attempts.pop()
            if forget_failures or not attempts:
                del self._attempts[key]

    def _cleanup(self, now: float):
        if now < self._next_cleanup:
            return
        self._next_cleanup = now + self.window
        self._attempts = {k: v for k, v in self._attempts.items() if now - v[-1] < self.window}

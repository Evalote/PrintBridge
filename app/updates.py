"""
Finds out whether a newer PrintBridge has been released, by asking GitHub at
most once a day. The request says nothing about this server. Only admins see
the answer, and nothing is downloaded or installed.
"""

import json
import re
import threading
import time
import urllib.request

from . import __version__, settings

LATEST_RELEASE = "https://api.github.com/repos/Evalote/PrintBridge/releases/latest"
CHECK_SECONDS = 24 * 3600
RETRY_SECONDS = 3600

_lock = threading.Lock()
_latest: str | None = None
_next_check = 0.0


def fetch_latest() -> str:
    """The number of the newest release, such as 0.2.0. Drafts don't count."""
    request = urllib.request.Request(LATEST_RELEASE, headers={"User-Agent": "PrintBridge"})
    with urllib.request.urlopen(request, timeout=5) as response:
        tag = json.loads(response.read(1_000_000))["tag_name"]
    return re.fullmatch(r"v?(\d+\.\d+\.\d+)", tag).group(1)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def status() -> dict:
    """May wait for GitHub for a few seconds."""
    global _latest, _next_check
    if not settings.get("update_check"):
        return {"state": "off", "latest": None}
    with _lock:
        if time.time() >= _next_check:
            try:
                _latest = fetch_latest()
                _next_check = time.time() + CHECK_SECONDS
            except Exception:  # no internet access, or an answer nobody expected
                _latest = None
                _next_check = time.time() + RETRY_SECONDS
        latest = _latest
    if not latest:
        return {"state": "failed", "latest": None}
    return {"state": "available" if _numbers(latest) > _numbers(__version__) else "current", "latest": latest}

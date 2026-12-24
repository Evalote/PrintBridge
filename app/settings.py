"""
What admins set on the System settings page, stored in the `settings` table.

Every setting has a default here, so a server where nobody opened that page
works as before. Values are checked in main.py before they are saved. The mail
password is not one of these: see mailer.py.
"""

import base64
import functools
import hashlib
import json
import time
import zoneinfo
from datetime import datetime

from . import database as db

DEFAULTS = {
    "organization_name": "",
    # Links in emails start with this. PRINTBRIDGE_PUBLIC_URL goes first. While
    # it's empty, settings.js saves the address an admin has the console open on.
    "public_url": "",
    # {"host", "port", "security", "username", "sender"}, or None.
    "mail": None,
    "alerts_enabled": True,
    "alerts_to": "admins",  # or "addresses"
    "alerts_addresses": [],
    # Long enough for a restart or a short network problem to pass unnoticed.
    "alerts_minutes": 3,
    "password_min_length": 8,
    # Hours after signing in, one of SESSION_HOURS.
    "session_hours": 336,
    # Empty until an admin selects one: that of the browser, and in emails that of the server.
    "time_zone": "",
    "date_format": "ymd",
    "update_check": True,
    "logo_version": "",
    # Browsers are sent on to HTTPS on this port. None: they may use either. See https.py.
    "https_port": None,
    # Whether admins see the setup guide. A new server starts with it: see start_setup_guide.
    "setup_guide": False,
}

# For emails. formatDate in admin.html does the same in the browser.
DATE_FORMATS = {
    "ymd": ("%Y-%m-%d %H:%M", "2026-12-31 14:30 (ISO 8601 standard)"),
    "dmy": ("%d/%m/%Y %H:%M", "31/12/2026 14:30"),
    "mdy": ("%m/%d/%Y %I:%M %p", "12/31/2026 02:30 PM"),
    "dots": ("%d.%m.%Y %H:%M", "31.12.2026 14:30"),
}
NEVER = -1
SESSION_HOURS = {8: "8 hours after sign-in", 24: "1 day after sign-in", 168: "7 days after sign-in",
                 336: "14 days after sign-in", 720: "30 days after sign-in", NEVER: "Never"}


def load() -> dict:
    with db.get_db() as conn:
        rows = conn.execute("SELECT key, value FROM settings WHERE key != 'logo'").fetchall()
    stored = {r["key"]: json.loads(r["value"]) for r in rows}
    return {key: stored.get(key, default) for key, default in DEFAULTS.items()}


def get(key: str):
    with db.get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else DEFAULTS.get(key)


def save(changes: dict):
    with db.get_db() as conn:
        conn.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                         [(key, json.dumps(value)) for key, value in changes.items()])


def start_setup_guide():
    """Decide once whether to show the setup guide: not on a server that was
    already in use before the guide existed."""
    with db.get_db() as conn:
        in_use = conn.execute("SELECT EXISTS(SELECT 1 FROM printers) OR EXISTS(SELECT 1 FROM devices)").fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('setup_guide', ?)", (json.dumps(not in_use),))


# ---------- Logo ----------

def save_logo(png: bytes | None):
    save({"logo": base64.b64encode(png).decode() if png else None,
          "logo_version": hashlib.sha256(png).hexdigest()[:10] if png else ""})


def logo() -> bytes | None:
    """A PNG image, or None."""
    encoded = get("logo")
    return base64.b64decode(encoded) if encoded else None


# ---------- Dates ----------

@functools.cache
def time_zones() -> list[str]:
    old_names = ("Etc/", "SystemV/", "US/", "posix/", "right/")
    return ["UTC"] + sorted(z for z in zoneinfo.available_timezones() if "/" in z and not z.startswith(old_names))


def format_time(seconds: float) -> str:
    """A date and time for an email. It names the time zone, because the reader
    may be somewhere else."""
    zone, date_format = get("time_zone"), get("date_format")
    pattern = DATE_FORMATS[date_format][0] + " %Z"
    try:
        return datetime.fromtimestamp(seconds, zoneinfo.ZoneInfo(zone)).strftime(pattern) if zone \
            else time.strftime(pattern, time.localtime(seconds))
    except zoneinfo.ZoneInfoNotFoundError:
        return time.strftime(pattern, time.localtime(seconds))

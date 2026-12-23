"""Emails the admins, or other people they chose, when a printer that used to answer has gone offline."""

import logging
import time

from . import database as db
from . import mailer
from . import settings

logger = logging.getLogger("uvicorn.error")

# After a failure, wait this long before bothering the mail server again.
RETRY_SECONDS = 600

_no_retry_before = 0.0


def retry_now():
    """The mail settings changed, so an earlier failure says nothing any more."""
    global _no_retry_before
    _no_retry_before = 0.0


def one_line(text: str | None) -> str:
    # A line break isn't allowed in the subject of an email.
    return " ".join((text or "").split())


def compose(printers) -> tuple[str, str]:
    several = len(printers) > 1
    subject = f"{len(printers)} printers are offline" if several else f"Printer offline: {one_line(printers[0]['name'])[:100]}"
    lines = ["These printers have stopped answering:" if several else "This printer has stopped answering:", ""]
    for p in printers:
        place = f" ({one_line(p['location'])})" if one_line(p["location"]) else ""
        last = settings.format_time(p["last_online_at"])
        lines += [f"- {one_line(p['name'])}{place}", f"  Address: {p['printer_uri']}", f"  Last answered: {last}"]
    lines += ["", f"Check that {'they are' if several else 'it is'} switched on and connected to the network."]
    if mailer.public_url():
        lines += ["", f"All printers: {mailer.public_url()}/#printers"]
    return subject, "\n".join(lines) + "\n"


def send_due():
    """Send one email about all printers that nobody has been told about yet.
    Never raises because of a mail problem: that must not stop the checks."""
    global _no_retry_before
    now = time.time()
    if now < _no_retry_before or not mailer.is_configured():
        return
    chosen = settings.load()
    if not chosen["alerts_enabled"]:
        return
    with db.get_db() as conn:
        printers = conn.execute(
            """SELECT * FROM printers WHERE status = 'offline' AND last_online_at IS NOT NULL
               AND offline_since <= ? AND offline_alerted_at IS NULL ORDER BY name""",
            (now - chosen["alerts_minutes"] * 60,)).fetchall()
        recipients = chosen["alerts_addresses"] if chosen["alerts_to"] == "addresses" else [
            r["email"] for r in conn.execute(
                "SELECT email FROM users WHERE role = 'admin' AND email IS NOT NULL ORDER BY id")]
    if not printers or not recipients:
        return

    subject, body = compose(printers)
    sent = False
    for address in recipients:
        # One at a time, to know whether anyone got it.
        try:
            mailer.send([address], subject, body)
            sent = True
        except mailer.MailError as e:
            logger.warning("The email about an offline printer wasn't sent. %s", e)
    if not sent:
        _no_retry_before = now + RETRY_SECONDS
        return
    with db.get_db() as conn:
        conn.executemany("UPDATE printers SET offline_alerted_at = ? WHERE id = ?", [(now, p["id"]) for p in printers])

"""
Checks whether printers are online. The server opens a connection to each
printer's network port and closes it again without sending anything, so nothing
is printed.
"""

import errno
import logging
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from . import database as db
from . import printer_alerts

logger = logging.getLogger("uvicorn.error")

DEFAULT_SECONDS = 60
CONNECT_TIMEOUT = 2
NAME_NOT_FOUND = "The server can't find this name"
DEFAULT_PORTS = {"socket": 9100, "ipp": 631, "ipps": 631, "lpd": 515, "http": 80, "https": 443}
# Many printers take one job at a time on port 9100 and refuse other
# connections meanwhile. Their other ports still show that they are on.
USUAL_PORTS = (9100, 631, 80)


def seconds_between_checks() -> int:
    """0 means that printers are only checked when an admin asks for it."""
    value = os.environ.get("PRINTBRIDGE_CHECK_SECONDS", "").strip()
    if not value:
        return DEFAULT_SECONDS
    if not value.isdecimal():
        logger.warning("PRINTBRIDGE_CHECK_SECONDS must be a whole number, so printers are checked every %s seconds.",
                       DEFAULT_SECONDS)
        return DEFAULT_SECONDS
    return int(value) and max(10, int(value))


def places_to_try(address: str) -> tuple[str, list[int]] | None:
    """The host and the ports to try, or None if this isn't a network address."""
    if "://" not in address:
        address = f"//{address}"
    try:
        parts = urlsplit(address)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or re.search(r"\s", host) or (parts.scheme and parts.scheme not in DEFAULT_PORTS):
        return None
    if port and port not in USUAL_PORTS and port not in DEFAULT_PORTS.values():
        # Someone chose this port on purpose, and other ports on the same host
        # may belong to something else.
        return host, [port]
    first = port or DEFAULT_PORTS.get(parts.scheme, USUAL_PORTS[0])
    return host, list(dict.fromkeys([first, *USUAL_PORTS]))


def probe(address: str | None) -> tuple[str, str | None]:
    """The status of the printer at this address, and the reason if there is
    more to say than online or offline."""
    if not (address or "").strip():
        return "unknown", "No address"
    places = places_to_try(address.strip())
    if not places:
        return "unknown", "This address can't be checked"
    host, ports = places
    for port in ports:
        try:
            socket.create_connection((host, port), timeout=CONNECT_TIMEOUT).close()
            return "online", None
        except (socket.gaierror, UnicodeError):
            return "unknown", NAME_NOT_FOUND
        except OSError as e:
            if e.errno == errno.ENETUNREACH:
                return "unknown", "The server isn't connected to this network"
    return "offline", None


def check_printer(printer_id: int, address: str | None):
    status, detail = probe(address)
    now = time.time()
    with db.get_db() as conn:
        if detail == NAME_NOT_FOUND and conn.execute(
                "SELECT 1 FROM printers WHERE id = ? AND last_online_at IS NOT NULL", (printer_id,)).fetchone():
            # Names such as printer.local come from the printer itself, so they
            # disappear when it is switched off.
            status = "offline"
        # The address may have been changed during the check, and then this
        # result is about another printer.
        conn.execute(
            """UPDATE printers SET status = :status, status_detail = :detail, checked_at = :now,
                   last_online_at = CASE :status WHEN 'online' THEN :now ELSE last_online_at END,
                   offline_since = CASE :status WHEN 'offline' THEN COALESCE(offline_since, :now) END,
                   offline_alerted_at = CASE :status WHEN 'online' THEN NULL ELSE offline_alerted_at END
               WHERE id = :id AND printer_uri IS :address""",
            {"status": status, "detail": detail, "now": now, "id": printer_id, "address": address},
        )


_one_round_at_a_time = threading.Lock()


def check_all():
    with _one_round_at_a_time:
        with db.get_db() as conn:
            printers = conn.execute("SELECT id, printer_uri FROM printers").fetchall()
        with ThreadPoolExecutor(max_workers=32) as pool:
            # list() so that an error in a check is raised here.
            list(pool.map(lambda p: check_printer(p["id"], p["printer_uri"]), printers))


class Checker:
    """Checks every printer at a fixed interval, in a background thread, and
    sends the emails about printers that went offline."""

    def __init__(self):
        self.interval = seconds_between_checks()
        self._wake = threading.Event()
        self._stopping = False

    def start(self):
        with db.get_db() as conn:
            # Older versions wrote "online" without checking. With checks turned
            # off, an earlier result would never be corrected.
            conn.execute(
                "UPDATE printers SET status = 'unknown', status_detail = NULL, checked_at = NULL, offline_since = NULL"
                + ("" if self.interval == 0 else " WHERE checked_at IS NULL"))
        if self.interval:
            threading.Thread(target=self._run, name="printer-status", daemon=True).start()

    def check_soon(self):
        """Don't wait for the next round, for example because a printer was added."""
        self._wake.set()

    def stop(self):
        self._stopping = True
        self._wake.set()

    def _run(self):
        while not self._stopping:
            self._wake.clear()
            try:
                check_all()
                printer_alerts.send_due()
            except Exception:
                logger.exception("Checking the printers failed; trying again in %s seconds", self.interval)
            if not self._stopping:
                self._wake.wait(self.interval)

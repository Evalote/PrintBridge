import errno
import socket
import sqlite3
import time

import pytest

from test_admin_ui import browser_page  # noqa: F401 - a fixture


@pytest.fixture
def printer_port():
    """A stand-in printer: something that listens on a port of this computer."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server


def add(client, address, name="P"):
    return client.post("/api/printers", json={"name": name, "printer_uri": address}).json()["id"]


def check(client):
    assert client.post("/api/printers/check").status_code == 200
    return client.get("/api/printers").json()


def test_status_follows_the_printer(client, printer_port):
    """Regression: every printer was always shown as online."""
    port = printer_port.getsockname()[1]
    pid = add(client, f"socket://127.0.0.1:{port}")
    assert client.get("/api/printers").json()[0]["status"] == "unknown"

    [p] = check(client)
    assert p["status"] == "online" and p["last_online_at"] and p["offline_since"] is None
    connection, _ = printer_port.accept()
    with connection:
        assert connection.recv(10) == b""  # nothing was sent, so nothing prints

    printer_port.close()
    [p] = check(client)
    assert p["status"] == "offline" and p["last_online_at"] < p["offline_since"]
    since = p["offline_since"]
    assert check(client)[0]["offline_since"] == since

    client.patch(f"/api/printers/{pid}", json={"printer_uri": "socket://127.0.0.1:1"})
    [p] = client.get("/api/printers").json()
    assert (p["status"], p["last_online_at"], p["offline_since"]) == ("unknown", None, None)


def test_addresses(client):
    places = client.main.printer_status.places_to_try
    assert places("192.0.2.1") == ("192.0.2.1", [9100, 631, 80])
    assert places("ipp://192.0.2.1/ipp/print") == ("192.0.2.1", [631, 9100, 80])
    assert places("socket://printer.lan:9100") == ("printer.lan", [9100, 631, 80])
    assert places("lpd://192.0.2.1/queue") == ("192.0.2.1", [515, 9100, 631, 80])
    assert places("ipp://192.0.2.1:8631/ipp/print") == ("192.0.2.1", [8631])
    assert places("ipp://[2001:db8::1]:8631/") == ("2001:db8::1", [8631])
    for wrong in ("usb://Zebra/ZD420", "ipp://", "socket://x:notaport", "socket://x:99999", "ipp://[", "the printer"):
        assert places(wrong) is None, wrong


@pytest.mark.parametrize("error, status", [
    (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "offline"),
    (TimeoutError("timed out"), "offline"),
    (OSError(errno.EHOSTUNREACH, "no route to host"), "offline"),
    (OSError(errno.ENETUNREACH, "network is unreachable"), "unknown"),
    (socket.gaierror(socket.EAI_NONAME, "unknown name"), "unknown"),
])
def test_what_errors_mean(client, monkeypatch, error, status):
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(socket, "create_connection", fail)
    assert client.main.printer_status.probe("ipp://printer.lan")[0] == status
    assert client.main.printer_status.probe("")[0] == "unknown"


def test_busy_printer_is_online(client, monkeypatch):
    """It refuses a second connection to port 9100, but still answers on another port."""
    class Connection:
        def close(self):
            pass

    def connect(place, timeout):
        if place[1] == 9100:
            raise ConnectionRefusedError
        return Connection()
    monkeypatch.setattr(socket, "create_connection", connect)
    assert client.main.printer_status.probe("socket://192.0.2.1:9100") == ("online", None)


def test_result_for_an_old_address_is_ignored(client, printer_port):
    old = f"socket://127.0.0.1:{printer_port.getsockname()[1]}"
    pid = add(client, old)
    client.patch(f"/api/printers/{pid}", json={"printer_uri": "socket://127.0.0.1:1"})
    client.main.printer_status.check_printer(pid, old)
    assert client.get("/api/printers").json()[0]["status"] == "unknown"


def test_printers_are_checked_without_being_asked(make_client, printer_port):
    client = make_client({"PRINTBRIDGE_CHECK_SECONDS": "3600"})
    add(client, f"socket://127.0.0.1:{printer_port.getsockname()[1]}")
    deadline = time.time() + 10
    while client.get("/api/printers").json()[0]["status"] != "online":
        assert time.time() < deadline
        time.sleep(0.05)


def test_older_database_does_not_keep_claiming_online(tmp_path, make_client):
    old = sqlite3.connect(tmp_path / "printbridge.db")
    old.executescript("""
        CREATE TABLE printers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, location TEXT,
            driver TEXT, status TEXT DEFAULT 'online', quick_code TEXT UNIQUE, created_at REAL);
        INSERT INTO printers (name, quick_code) VALUES ('Legacy', 'ABC234');
    """)
    old.commit(); old.close()
    client = make_client()
    assert client.get("/api/printers").json()[0]["status"] == "unknown"
    [p] = check(client)
    assert (p["status"], p["status_detail"]) == ("unknown", "No address")


def test_only_admins_can_start_a_check(secured):
    admin, user_client = secured
    assert user_client().post("/api/printers/check").status_code == 403
    assert admin.post("/api/printers/check").status_code == 200


@pytest.mark.parametrize("value, seconds", [("", 60), ("0", 0), ("3", 10), ("300", 300), ("often", 60), ("-5", 60)])
def test_interval_setting(client, monkeypatch, value, seconds):
    monkeypatch.setenv("PRINTBRIDGE_CHECK_SECONDS", value)
    assert client.main.printer_status.seconds_between_checks() == seconds


def test_console_shows_the_real_status(client, live_url, browser_page, printer_port):  # noqa: F811
    add(client, f"socket://127.0.0.1:{printer_port.getsockname()[1]}", "Switched on")
    add(client, "socket://127.0.0.1:1", "Switched off")
    add(client, "", "No address")
    page = browser_page
    page.goto(f"{live_url}/#printers")
    row = lambda name: page.locator("#printers-table tbody tr", has=page.locator("strong", has_text=name))
    row("Switched on").get_by_text("Not checked yet").wait_for()

    page.click("#check-printers")
    row("Switched on").get_by_text("Online").wait_for()
    row("Switched off").get_by_text("Hasn't answered yet").wait_for()
    page.wait_for_selector("#check-printers:enabled")
    page.select_option("#printers-status", "offline")
    assert page.locator("#printers-table tbody tr").count() == 1
    page.click('[data-page="dashboard"]')
    assert page.inner_text("#stat-printers-sub") == "1 online, 1 offline, 1 unknown"

    printer_port.close()
    client.post("/api/printers/check")
    page.select_option("#printers-status", "", force=True)
    page.click('[data-page="printers"]')
    row("Switched on").get_by_text("Last answered").wait_for()

import socket
import time

import pytest


@pytest.fixture
def office(secured, monkeypatch):
    """A server with email set up, one admin, one user, and two printers that
    went offline ten minutes ago. Collects the emails instead of sending them."""
    client, _ = secured
    monkeypatch.setenv("PRINTBRIDGE_SMTP_HOST", "mail.example.com")
    monkeypatch.setenv("PRINTBRIDGE_SMTP_FROM", "printers@example.com")
    monkeypatch.setenv("PRINTBRIDGE_PUBLIC_URL", "http://printers.example.com")
    client.emails = []
    client.alerts = client.main.printer_status.printer_alerts
    monkeypatch.setattr(client.alerts.mailer, "send", lambda to, subject, email: client.emails.append((to, subject, email.plain())))
    for name in ("Front Desk", "Lab"):
        client.post("/api/printers", json={"name": name, "location": "Floor 2", "printer_uri": "socket://127.0.0.1:1"})
    went_offline(client, minutes=10)
    return client


def set_printers(client, **values):
    with client.main.db.get_db() as conn:
        conn.execute(f"UPDATE printers SET {', '.join(f'{k} = ?' for k in values)}", list(values.values()))


def went_offline(client, minutes):
    since = time.time() - minutes * 60
    set_printers(client, status="offline", offline_since=since, last_online_at=since - 60)


def test_one_email_to_admins_about_all_printers(office):
    office.alerts.send_due()
    [(to, subject, body)] = office.emails
    assert to == ["admin@example.com"]  # not bob, who is a regular user
    assert subject == "2 printers are offline"
    assert "- Front Desk: Offline\n  Location: Floor 2" in body and "- Lab: Offline" in body
    assert "http://printers.example.com/#printers" in body

    office.alerts.send_due()
    office.post("/api/printers/check")  # still offline
    office.alerts.send_due()
    assert len(office.emails) == 1


def test_the_email_says_where_the_printer_is(office):
    set_printers(office, building="Main building", floor="Floor 2", location="Room 204")
    office.alerts.send_due()
    assert "Location: Main building, Floor 2, Room 204" in office.emails[0][2]


def test_another_email_after_it_was_back(office):
    office.alerts.send_due()
    with socket.create_server(("127.0.0.1", 0)) as printer:
        address = f"socket://127.0.0.1:{printer.getsockname()[1]}"
        set_printers(office, printer_uri=address)
        office.post("/api/printers/check")
    office.alerts.send_due()
    assert len(office.emails) == 1
    went_offline(office, minutes=10)
    office.alerts.send_due()
    assert len(office.emails) == 2


@pytest.mark.parametrize("values", [
    {"offline_since": time.time() + 3600},  # only just went offline
    {"last_online_at": None},               # never worked, so nothing changed
    {"status": "unknown"},
])
def test_no_email(office, values):
    set_printers(office, **values)
    office.alerts.send_due()
    assert office.emails == []


def test_no_email_without_settings_or_addresses(office, monkeypatch):
    with office.main.db.get_db() as conn:
        conn.execute("UPDATE users SET email = NULL, username = 'admin' WHERE role = 'admin'")
    office.alerts.send_due()
    monkeypatch.delenv("PRINTBRIDGE_SMTP_HOST")
    office.alerts.send_due()
    assert office.emails == []


def test_chosen_people_and_waiting_time(office):
    office.patch("/api/settings", json={"alerts_to": "addresses", "alerts_addresses": "it@example.com; desk@example.com",
                                        "alerts_minutes": 15})
    office.alerts.send_due()
    assert office.emails == []  # silent for ten minutes
    went_offline(office, minutes=16)
    office.alerts.send_due()
    assert [to for to, _, _ in office.emails] == [["it@example.com"], ["desk@example.com"]]


def test_alerts_can_be_turned_off(office):
    office.patch("/api/settings", json={"alerts_enabled": False})
    office.alerts.send_due()
    assert office.emails == []


def test_failed_email_is_sent_later(office, monkeypatch):
    attempts = []

    def fail(to, subject, email):
        attempts.append(to)
        raise office.alerts.mailer.MailError("the mail server didn't answer")

    with monkeypatch.context() as m:
        m.setattr(office.alerts.mailer, "send", fail)
        office.alerts.send_due()
        office.alerts.send_due()
        assert len(attempts) == 1  # doesn't try again every minute
    office.alerts._no_retry_before = 0
    office.alerts.send_due()
    assert len(office.emails) == 1


def test_line_break_in_a_name_stays_out_of_the_subject(office):
    with office.main.db.get_db() as conn:
        conn.execute("DELETE FROM printers WHERE name = 'Lab'")
    set_printers(office, name="Front\r\nBcc: x@example.com")
    office.alerts.send_due()
    assert office.emails[0][1] == "Printer offline: Front Bcc: x@example.com"


def test_name_that_disappears_means_offline(office, monkeypatch):
    """A printer.local name comes from the printer, so it goes away with it."""
    def fail(*args, **kwargs):
        raise socket.gaierror(socket.EAI_NONAME, "unknown name")
    monkeypatch.setattr(socket, "create_connection", fail)
    set_printers(office, status="online", offline_since=None)
    office.post("/api/printers/check")
    assert {p["status"] for p in office.get("/api/printers").json()} == {"offline"}

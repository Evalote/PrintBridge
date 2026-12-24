"""The optional end date and maximum number of computers of a quick code."""
import re
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from test_admin_ui import browser_page  # noqa: F401 (a fixture)
from agent import desktop_client as desktop

DAY = 86400


def add_printer(client, name="Front Desk"):
    return client.post("/api/printers", json={"name": name, "printer_uri": "ipp://127.0.0.1/ipp/print"}).json()


def set_limits(client, printer, expires_at=None, max_uses=None):
    return client.put(f"/api/printers/{printer['id']}/code-limits", json={"expires_at": expires_at, "max_uses": max_uses})


def pair(client, printer, key=None):
    return client.post("/api/pair", json={"code": printer["quick_code"], "device_name": "pc"},
                       headers={"Authorization": f"Bearer {key}"} if key else {})


def expire(client, printer):
    with client.main.db.get_db() as conn:
        conn.execute("UPDATE printers SET code_expires_at = ? WHERE id = ?", (time.time() - 1, printer["id"]))


def listed(client):
    return client.get("/api/printers").json()[0]


def test_a_code_has_no_limits_until_an_admin_sets_them(client):
    printer = add_printer(client)
    assert all(pair(client, printer).status_code == 200 for _ in range(3))
    now = listed(client)
    assert (now["code_expires_at"], now["code_max_uses"], now["code_status"]) == (None, None, "active")


def test_an_expired_code_is_refused(client):
    printer = add_printer(client)
    assert set_limits(client, printer, time.time() + DAY).json()["code_status"] == "active"
    key = pair(client, printer).json()["device_key"]
    expire(client, printer)
    for again in (None, key):
        r = pair(client, printer, again)
        assert r.status_code == 410 and "has expired" in r.json()["detail"]
    assert listed(client)["code_status"] == "expired"
    assert len(client.get("/api/devices").json()) == 1
    # The computer that already has the printer keeps working.
    assert client.get("/api/agent/printers", headers={"Authorization": f"Bearer {key}"}).json()[0]["id"] == printer["id"]
    assert set_limits(client, printer).json()["code_status"] == "active"
    assert pair(client, printer).status_code == 200


def test_the_maximum_counts_computers_from_when_it_is_set(client):
    printer = add_printer(client)
    pair(client, printer)
    assert set_limits(client, printer, max_uses=2).json()["code_uses"] == 0
    first = pair(client, printer).json()["device_key"]
    # Trying again after a failed install is not another computer.
    assert pair(client, printer, first).status_code == 200
    assert listed(client)["code_uses"] == 1
    assert pair(client, printer).status_code == 200
    r = pair(client, printer)
    assert r.status_code == 410 and "maximum number of computers" in r.json()["detail"]
    assert pair(client, printer, first).status_code == 200
    assert listed(client)["code_status"] == "used_up" and len(client.get("/api/devices").json()) == 3
    # A higher maximum goes on counting.
    assert set_limits(client, printer, max_uses=3).json()["code_uses"] == 2
    assert [pair(client, printer).status_code for _ in range(2)] == [200, 410]


def test_two_computers_cannot_both_be_the_last_one(client):
    printer = add_printer(client)
    set_limits(client, printer, max_uses=3)
    start, answers = threading.Barrier(8), []

    def join():
        start.wait()
        answers.append(pair(client, printer).status_code)
    threads = [threading.Thread(target=join) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(answers) == [200] * 3 + [410] * 5


def test_a_new_code_keeps_the_limits_but_not_a_passed_end_date(client):
    printer = add_printer(client)
    end = time.time() + DAY
    set_limits(client, printer, end, 1)
    pair(client, printer)
    client.post(f"/api/printers/{printer['id']}/regenerate-code")
    new = listed(client)
    assert (new["code_expires_at"], new["code_max_uses"], new["code_uses"]) == (end, 1, 0)
    expire(client, printer)
    client.post(f"/api/printers/{printer['id']}/regenerate-code")
    new = listed(client)
    assert (new["code_expires_at"], new["code_max_uses"], new["code_status"]) == (None, 1, "active")
    assert pair(client, new).status_code == 200


def test_limits_are_checked(client):
    printer = add_printer(client)
    url = f"/api/printers/{printer['id']}/code-limits"
    for bad in ({}, {"max_uses": 5}, {"expires_at": None, "max_uses": 0}, {"expires_at": None, "max_uses": -1},
                {"expires_at": 1e300, "max_uses": None}, {"expires_at": time.time() - 5, "max_uses": None}):
        assert client.put(url, json=bad).status_code == 422, bad
    assert client.put(url, content='{"expires_at": NaN, "max_uses": null}').status_code == 422
    assert client.put("/api/printers/999/code-limits", json={"expires_at": None, "max_uses": 1}).status_code == 404
    # A date that has passed can stay while the maximum changes.
    expire(client, printer)
    assert set_limits(client, printer, listed(client)["code_expires_at"], 4).json()["code_max_uses"] == 4


def test_only_admins_set_limits(secured):
    admin, user_client = secured
    printer = add_printer(admin)
    assert set_limits(user_client(), printer, max_uses=1).status_code == 403
    assert listed(user_client())["code_status"] == "active"


def test_refused_codes_do_not_count_as_guesses(client):
    printer = add_printer(client)
    expire(client, printer)
    assert {pair(client, printer).status_code for _ in range(35)} == {410}
    assert pair(client, {"quick_code": "ZZZZZZ"}).status_code == 404


def test_the_app_refuses_an_expired_code_before_asking_for_permission(monkeypatch):
    monkeypatch.setattr(desktop, "added_printers", lambda known: [])
    known = [{"name": "A", "quick_code": "ABC123", "code_status": "expired"},
             {"name": "B", "quick_code": "ABC124", "code_status": "used_up"}]
    with pytest.raises(desktop.ClientError, match="has expired"):
        desktop.check_code("ABC123", known)
    assert desktop.check_code("ABC124", known)  # it may be used up by this very computer


def test_set_limits_in_the_console(client, live_url, browser_page):  # noqa: F811
    printer = add_printer(client)
    zone = ZoneInfo("America/New_York")
    client.main.settings.save({"time_zone": "America/New_York"})
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.click("text=/^(Set|Edit) limits$/")
    # The clocks change on this day, so it lasts 25 hours.
    year = datetime.now(zone).year + 1
    day = next(d for d in (datetime(year, 11, n) for n in range(1, 8)) if d.weekday() == 6)
    page.fill("#code-end", f"{day:%Y-%m-%d}")
    page.fill("#code-max", "2")
    page.wait_for_timeout(4500)  # the automatic refresh leaves the fields alone
    page.click(".code-limits button[type=submit]")
    page.wait_for_selector(".code-limits", state="detached")
    page.wait_for_selector(f"text=Valid through {day:%Y-%m-%d}")
    page.wait_for_selector("text=0 of 2 computers")
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), zone).timestamp()
    assert listed(client)["code_expires_at"] == end

    # Opening and saving again changes nothing, even in another time zone.
    client.main.settings.save({"time_zone": "Asia/Tokyo"})
    page.reload()
    page.click("text=/^(Set|Edit) limits$/")
    page.click(".code-limits button[type=submit]")
    page.wait_for_selector(".code-limits", state="detached")
    assert (listed(client)["code_expires_at"], listed(client)["code_max_uses"]) == (end, 2)

    pair(client, printer)
    pair(client, printer)
    page.wait_for_selector("text=Limit reached")
    expire(client, printer)
    page.wait_for_selector("text=Expired")
    questions = []
    page.on("dialog", lambda dialog: (questions.append(dialog.message), dialog.accept()))
    page.click('[title="Regenerate code"]')
    page.wait_for_selector("text=0 of 2 computers")
    assert "no end date" in questions[0] and "used by 2 computers" in questions[0]

    page.click("text=/^(Set|Edit) limits$/")
    page.fill("#code-max", "")
    page.click(".code-limits button[type=submit]")
    page.wait_for_selector("text=of 2 computers", state="detached")
    now = listed(client)
    assert (now["code_expires_at"], now["code_max_uses"]) == (None, None)
    assert re.fullmatch(r"\w{6}", now["quick_code"])

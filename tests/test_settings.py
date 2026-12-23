"""The System settings page: what each setting does."""
import time

import pytest
from fastapi.testclient import TestClient

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 50


def _login(client, password, email="admin@example.com"):
    return client.post("/auth/login/local", json={"username": email, "password": password}).status_code


def test_settings_wait_for_the_first_account(client):
    """An open server could otherwise be prepared to send reset links elsewhere."""
    for call in (client.patch("/api/settings", json={"public_url": "http://evil.example.com"}),
                 client.put("/api/settings/mail", json={"host": "evil.example.com", "sender": "a@example.com"}),
                 client.delete("/api/settings/mail"), client.delete("/api/settings/logo"),
                 client.put("/api/settings/logo", files={"file": PNG})):
        assert call.status_code == 409
    assert "Create an account" in client.get("/").text


def test_only_admins(secured):
    admin, user_client = secured
    bob = user_client()
    assert bob.get("/api/settings").status_code == bob.get("/api/updates").status_code == 403
    assert bob.patch("/api/settings", json={"organization_name": "x"}).status_code == 403
    assert bob.put("/api/settings/logo", files={"file": PNG}).status_code == 403
    assert "page-settings" not in bob.get("/").text and "page-settings" in admin.get("/").text
    assert TestClient(admin.main.app).get("/api/settings").status_code == 401


def test_only_the_settings_that_are_sent_change(secured):
    admin, _ = secured
    admin.patch("/api/settings", json={"organization_name": "  Example \n School "})
    saved = admin.patch("/api/settings", json={"alerts_minutes": 10}).json()
    assert saved["organization_name"] == "Example School" and saved["alerts_minutes"] == 10
    assert saved["password_min_length"] == 8


@pytest.mark.parametrize("change", [
    {"public_url": "print.lan"}, {"public_url": "javascript:alert(1)"}, {"public_url": "http://a.lan/x y"},
    {"alerts_to": "addresses"}, {"alerts_to": "addresses", "alerts_addresses": "a@example.com, nobody"},
    {"alerts_minutes": 0}, {"password_min_length": 4}, {"session_hours": 5}, {"time_zone": "../../etc/passwd"},
    {"date_format": "%s"}, {"date_format": ""}, {"session_hours": 0}, {"organization_name": "x" * 101}])
def test_wrong_values_are_refused(secured, change):
    before = secured[0].get("/api/settings").json()
    assert secured[0].patch("/api/settings", json=change).status_code == 422
    assert secured[0].get("/api/settings").json() == before


def test_shortest_password(secured):
    admin, _ = secured
    admin.patch("/api/settings", json={"password_min_length": 12})
    answer = admin.post("/api/users", json={"username": "carol", "password": "elevenchars"})
    assert answer.status_code == 422 and "at least 12" in answer.json()["detail"]
    assert admin.post("/api/users", json={"username": "carol", "password": "twelve-chars"}).status_code == 200
    assert _login(admin, "adminpass1") == 200  # an older, shorter password still works
    assert 'minlength="12"' in admin.get("/reset-password").text


def test_people_are_signed_out_after_the_chosen_time(secured, monkeypatch):
    admin, _ = secured
    now = time.time()
    monkeypatch.setattr(admin.main.auth.time, "time", lambda: now + 9 * 3600)
    assert admin.get("/api/users").status_code == 200
    admin.patch("/api/settings", json={"session_hours": 8})
    assert admin.get("/api/users").status_code == 401
    assert _login(admin, "adminpass1") == 200
    assert admin.get("/api/users").status_code == 200


@pytest.mark.parametrize("hours, last_day", [(None, 14), (720, 30), (-1, 399)])
def test_the_time_counts_from_signing_in(secured, monkeypatch, hours, last_day):
    admin, _ = secured
    if hours:
        admin.patch("/api/settings", json={"session_hours": hours})
    now = time.time()
    clock = [now]
    monkeypatch.setattr(admin.main.auth.time, "time", lambda: clock[0])
    clock[0] = now + (last_day - 0.1) * 86400
    # Opening the console sends the cookie again, but doesn't start the time over.
    assert "Max-Age=34560000" in admin.get("/", follow_redirects=False).headers["set-cookie"]
    assert admin.get("/api/users").status_code == 200
    clock[0] = now + (last_day + 0.1) * 86400
    assert admin.get("/api/users").status_code == (200 if hours == -1 else 401)


def test_choices_that_no_longer_exist_become_the_default(client):
    settings = client.main.settings
    settings.save({"session_hours": 0, "date_format": "", "time_zone": "UTC"})
    client.main.db.init_db()
    assert (settings.get("session_hours"), settings.get("date_format"), settings.get("time_zone")) == (336, "ymd", "UTC")
    settings.save({"session_hours": -1, "date_format": "dots"})
    client.main.db.init_db()
    assert (settings.get("session_hours"), settings.get("date_format")) == (-1, "dots")


def test_sessions_from_before_this_version_end_when_a_time_is_chosen(secured):
    admin, _ = secured
    get = admin.main.auth.get_session_user
    with admin.main.db.get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE role = 'admin'").fetchone()
    session = {"id": user["id"], "stamp": user["session_stamp"]}
    admin.patch("/api/settings", json={"session_hours": -1})
    assert get(session)
    admin.patch("/api/settings", json={"session_hours": 8})
    assert get(session) is None


def test_organization_on_the_sign_in_page(secured):
    admin, _ = secured
    anyone = TestClient(admin.main.app, base_url="http://testserver")
    assert anyone.get("/branding/logo.png").status_code == 404
    admin.patch("/api/settings", json={"organization_name": "<b>School</b>"})
    assert admin.put("/api/settings/logo", files={"file": PNG}).status_code == 200
    page = anyone.get("/login").text
    assert "&lt;b&gt;School" in page and "<b>School" not in page and "/branding/logo.png?v=" in page
    logo = anyone.get("/branding/logo.png")
    assert logo.content == PNG and logo.headers["content-type"] == "image/png"
    assert logo.headers["x-content-type-options"] == "nosniff"
    admin.delete("/api/settings/logo")
    assert "/branding/" not in anyone.get("/login").text


@pytest.mark.parametrize("data, status", [(b"<svg onload=alert(1)>", 422), (PNG + b"x" * 1_000_000, 413)],
                         ids=["svg", "too large"])  # otherwise the whole file becomes the test's name
def test_other_files_are_not_a_logo(secured, data, status):
    assert secured[0].put("/api/settings/logo", files={"file": data}).status_code == status


def test_dates_in_emails(client):
    settings = client.main.settings
    settings.save({"time_zone": "Asia/Tokyo"})
    assert settings.format_time(0) == "1970-01-01 09:00 JST"
    settings.save({"date_format": "mdy", "time_zone": "UTC"})
    assert settings.format_time(15 * 3600) == "01/01/1970 03:00 PM UTC"
    settings.save({"time_zone": "Gone/Away"})
    assert settings.format_time(0)
    assert "Europe/Amsterdam" in settings.time_zones()


@pytest.mark.parametrize("latest, state", [("99.0.0", "available"), ("0.0.1", "current")])
def test_new_version_notice(secured, monkeypatch, latest, state):
    admin, _ = secured
    asked = []
    monkeypatch.setattr(admin.main.updates, "fetch_latest", lambda: asked.append(1) or latest)
    assert admin.get("/api/updates").json() == {"state": state, "latest": latest}
    admin.get("/api/updates")
    assert len(asked) == 1  # at most once a day


def test_version_check_can_fail_or_be_turned_off(secured, monkeypatch):
    admin, _ = secured
    assert admin.get("/api/updates").json()["state"] == "failed"
    admin.patch("/api/settings", json={"update_check": False})
    monkeypatch.setattr(admin.main.updates, "_next_check", 0)
    monkeypatch.setattr(admin.main.updates, "fetch_latest", lambda: pytest.fail("must not ask GitHub"))
    assert admin.get("/api/updates").json()["state"] == "off"

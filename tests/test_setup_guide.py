"""The guide that leads the first admin of a new server through the setup."""
import re

import pytest
from test_admin_ui import HTML_BREAKOUT, browser_page  # noqa: F401 (a fixture)

GUIDE = 'id="page-setup"'


def test_only_admins_of_a_new_server_get_the_guide(secured):
    admin, user_client = secured
    assert GUIDE in admin.get("/").text
    assert GUIDE not in user_client().get("/").text
    assert user_client().patch("/api/settings", json={"setup_guide": False}).status_code == 403
    admin.patch("/api/settings", json={"setup_guide": False})
    assert GUIDE not in admin.get("/").text
    admin.main.settings.start_setup_guide()  # as after a restart
    assert GUIDE not in admin.get("/").text


def test_nobody_can_close_it_before_the_first_account(client):
    assert client.patch("/api/settings", json={"setup_guide": False}).status_code == 409
    assert GUIDE in client.get("/").text


@pytest.mark.parametrize("in_use", [True, False])
def test_a_server_from_before_the_guide_only_gets_it_if_unused(client, in_use):
    if in_use:
        client.post("/api/printers", json={"name": "P"})
    with client.main.db.get_db() as conn:
        conn.execute("DELETE FROM settings WHERE key = 'setup_guide'")
    client.main.settings.start_setup_guide()
    assert (GUIDE in client.get("/").text) is not in_use


def test_a_half_finished_guide_survives_a_restart(client):
    client.post("/api/printers", json={"name": "P"})
    client.main.settings.start_setup_guide()
    assert GUIDE in client.get("/").text


def test_a_container_does_not_suggest_its_internal_address(client, monkeypatch):
    monkeypatch.setattr(client.main.os.path, "exists", lambda path: path == "/.dockerenv")
    assert client.main.network_address() == ""


def test_follow_the_guide(client, live_url, browser_page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(client.main, "network_address", lambda: "192.168.1.10")
    page = browser_page
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(live_url)
    page.wait_for_selector("#setup-progress >> text=Step 1 of 3")
    assert not page.is_visible("#setup-name") and page.locator("#setup-close").count() == 0

    page.fill("#setup-username", "Billy")
    page.fill("#setup-password", "password1")
    page.fill("#setup-password-again", "password2")
    page.click("text=Create account >> visible=true")
    page.wait_for_selector("text=The passwords do not match.")
    page.fill("#setup-username", "b")
    page.fill("#setup-password-again", "password1")
    page.click("text=Create account >> visible=true")
    page.wait_for_selector("text=A username has 2 to 50 letters")
    page.fill("#setup-username", "Billy")
    page.click("text=Create account >> visible=true")

    # Signed in without typing the password again.
    page.wait_for_selector("#setup-progress >> text=Step 2 of 3")
    assert client.get("/api/printers").status_code == 401
    page.fill("#setup-name", HTML_BREAKOUT)
    page.fill("#setup-uri", "USB001")
    page.click("#setup-printer button[type=submit]")
    page.wait_for_selector("text=PrintBridge only manages network printers")
    page.fill("#setup-uri", "192.168.1.50")
    page.click("#setup-printer button[type=submit]")

    page.wait_for_selector("#setup-progress >> text=Step 3 of 3")
    port = live_url.rsplit(":", 1)[1]
    assert page.inner_text("#setup-computer .server-address") == f"http://192.168.1.10:{port}"
    assert page.is_visible("#setup-address-note")
    code = re.search(r"\w{6}", page.inner_text("#setup-code")).group()
    page.click("text=Set up a Linux or Mac computer instead")
    assert f"--server http://192.168.1.10:{port} --code {code}" in page.inner_text("#setup-command")

    with page.expect_response("**/api/settings"):
        assert client.post("/api/pair", json={"code": code, "device_name": HTML_BREAKOUT}).status_code == 200
        page.wait_for_selector("#setup-complete", timeout=10000)
    assert HTML_BREAKOUT in page.inner_text("#setup-computer")
    page.click("text=Open the dashboard")
    page.wait_for_selector("#page-dashboard.active")
    assert page.locator("#page-setup").count() == 0
    assert page.evaluate("window.pwned") is None
    assert errors == []


@pytest.mark.parametrize("width", [1280, 390])
def test_close_the_guide(client, live_url, browser_page, width):  # noqa: F811
    client.main.auth.create_local_user(None, "Admin", "adminpass1", username="admin")
    client.post("/auth/login/local", json={"username": "admin", "password": "adminpass1"})
    page = browser_page
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(f"{live_url}/login")
    page.fill("#login-username", "admin")
    page.fill("#login-password", "adminpass1")
    page.click("button[type=submit]")
    page.wait_for_selector("#setup-progress >> text=Step 2 of 3")
    client.post("/api/printers", json={"name": "A printer with quite a long name", "printer_uri": "ipp://printer.example.com/ipp/print"})
    page.wait_for_selector("#setup-progress >> text=Step 3 of 3", timeout=10000)
    page.click("text=Set up a Linux or Mac computer instead")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.click("#setup-close")
    page.wait_for_selector("#page-dashboard.active")
    assert client.main.settings.get("setup_guide") is False

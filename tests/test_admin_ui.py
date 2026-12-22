"""Names shown in the console come from outside (an SSO display name, an
uploaded file's name), so they must never run as script in an admin's browser.

The first test needs no browser and always runs. The others click through the
real page in Chromium and are skipped unless Playwright is installed:
    pip install playwright && playwright install chromium
"""
import os
import re
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates"

# Closes a JS string in an inline handler. Browsers decode &#39; back to a
# quote before running the handler, so HTML-escaping alone does not stop it.
JS_BREAKOUT = "x');window.pwned=1;//"
HTML_BREAKOUT = "<img src=x onerror=window.pwned=1>"


def test_inline_handlers_only_receive_ids_and_codes():
    """An on...="" handler may be given an id, a quick code or an element
    value, but never free text such as a name."""
    allowed = re.compile(r"\$\{(\w+\.id|p\.quick_code)\}")
    for template in TEMPLATES.glob("*.html"):
        for handler in re.findall(r'\son\w+="([^"]*)"', template.read_text(encoding="utf-8")):
            assert "${" not in allowed.sub("", handler), f"{template.name}: {handler}"


@pytest.fixture
def browser_page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        except sync_api.Error as e:
            pytest.skip(f"Chromium not available: {e}")
        page = browser.new_page()
        # Keep the test offline: the icon font is the only outside request.
        page.route("**/*", lambda r: r.continue_() if "127.0.0.1" in r.request.url else r.abort())
        yield page
        browser.close()


@pytest.mark.parametrize("name", [JS_BREAKOUT, HTML_BREAKOUT])
def test_crafted_user_name_does_not_run_on_delete_or_role_change(client, live_url, browser_page, name):
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    # The same path a Google/Microsoft sign-in takes: the name is whatever
    # that person has set in their own profile.
    client.main.auth.upsert_user_from_claims("google", {"sub": "1", "email": "eve@example.com", "name": name})

    page = browser_page
    prompts = []
    page.on("dialog", lambda d: (prompts.append(d.message), d.dismiss()))
    page.goto(f"{live_url}/login")
    page.fill("#login-email", "admin@example.com")
    page.fill("#login-password", "adminpass1")
    page.click("button[type=submit]")
    page.click('[data-page="local-users"]')
    row = page.locator("#all-users-table tbody tr", has_text="eve@example.com")

    row.locator("button[title=Delete]").click()
    assert page.evaluate("window.pwned") is None
    assert len(prompts) == 1 and name in prompts[0]  # still asks, with the real name

    with page.expect_response("**/role"):
        row.locator("select").select_option("admin")
    assert page.evaluate("window.pwned") is None


@pytest.mark.parametrize("name", [JS_BREAKOUT, HTML_BREAKOUT, "</option></select>" + HTML_BREAKOUT])
def test_crafted_printer_and_driver_names_do_not_run(client, live_url, browser_page, name):
    client.post("/api/printers", json={"name": name, "location": name})
    with client.main.db.get_db() as conn:
        conn.execute("INSERT INTO drivers (name, vendor, version) VALUES (?, ?, ?)", (name, name, name))
    code = client.get("/api/printers").json()[0]["quick_code"]

    page = browser_page
    prompts = []
    page.on("dialog", lambda d: (prompts.append(d.message), d.dismiss()))
    page.goto(live_url)
    page.click('[data-page="printers"]')
    page.click("#printers-table button[title=Delete]")
    assert page.evaluate("window.pwned") is None
    assert len(prompts) == 1 and name in prompts[0]

    page.goto(f"{live_url}/device")
    page.fill("#code", code)
    page.click("text=Pair device")
    page.wait_for_selector("#msg .success")
    page.wait_for_timeout(200)  # an <img onerror> fires a moment later
    assert page.evaluate("window.pwned") is None


def test_revoke_button(client, live_url, browser_page):
    code = client.post("/api/printers", json={"name": "P"}).json()["quick_code"]
    client.post("/api/pair", json={"code": code, "device_name": JS_BREAKOUT})
    page = browser_page
    prompts = []
    page.on("dialog", lambda d: (prompts.append(d.message), d.accept()))
    page.goto(live_url)
    page.click('[data-page="devices"]')
    page.click("text=Revoke")
    page.wait_for_selector("#devices-table >> text=Revoked")
    assert page.locator("#devices-table button").count() == 0
    assert JS_BREAKOUT in prompts[0] and page.evaluate("window.pwned") is None

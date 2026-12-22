"""Names shown in the console come from outside (an SSO display name, an
uploaded file's name), so they must never run as script in an admin's browser.

The first test needs no browser and always runs. The others click through the
real page in Chromium and are skipped unless Playwright is installed:
    pip install playwright && playwright install chromium

The last tests check that the page stays usable: dropdowns stay open and wide
tables stay inside their card.
"""
import io
import os
import re
import zipfile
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


def printer_with_several_drivers(client):
    printer = client.post("/api/printers", json={
        "name": "Upstairs Printer", "location": "Main Bedroom",
        "printer_uri": "ipp://192.168.100.178:8631/ipp/print"}).json()
    inf = ("[Version]\nClass=Printer\nDriverVer=06/11/2026,2.3.0.0\n[Manufacturer]\nBrother=Models,NTamd64\n"
           "[Models.NTamd64]\n\"Brother MFC-L2900DW Printer\"=A\n\"Brother MFC-L2900DWXL Printer\"=A\n")
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as z:
        z.writestr("a.inf", inf)
    driver_id = client.post("/api/drivers", data={"vendor": "Brother"},
                            files={"file": ("gdi.zip", package.getvalue())}).json()["id"]
    client.post(f"/api/printers/{printer['id']}/driver", json={"driver_id": driver_id})


def test_automatic_refresh_leaves_an_open_dropdown_alone(client, live_url, browser_page):
    printer_with_several_drivers(client)
    page = browser_page
    page.goto(live_url)
    page.click('[data-page="printers"]')
    page.locator("#printers-table select").nth(1).focus()
    page.evaluate("window.dropdown = document.activeElement")
    page.evaluate("refreshAll({ auto: true })")
    assert page.evaluate("window.dropdown.isConnected")

    # Choosing something still redraws the table, and so does the timer afterwards.
    with page.expect_response("**/driver"):
        page.locator("#printers-table select").nth(1).select_option("Brother MFC-L2900DWXL Printer")
    page.wait_for_function("!window.dropdown.isConnected")
    assert page.locator("#printers-table select").nth(1).input_value() == "Brother MFC-L2900DWXL Printer"
    client.post("/api/printers", json={"name": "Added elsewhere"})
    page.evaluate("refreshAll({ auto: true })")
    assert page.locator("#printers-table tbody tr").count() == 2


@pytest.mark.parametrize("width", [1627, 1440, 1280, 1024, 768, 390])
def test_printers_table_stays_inside_its_card(client, live_url, browser_page, width):
    printer_with_several_drivers(client)
    page = browser_page
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(live_url)
    page.click('[data-page="printers"]')
    page.wait_for_selector("#printers-table select >> nth=1")
    # The icon font is blocked here, so give the icons the room they normally take.
    page.add_style_tag(content=".ti { display: inline-block; width: 14px; height: 14px }")
    size = page.evaluate("""() => {
        const table = document.getElementById('printers-table'), box = table.parentElement;
        const card = box.parentElement.getBoundingClientRect(), edge = box.getBoundingClientRect();
        const middle = e => { const r = e.getBoundingClientRect(); return r.top + r.height / 2; };
        return {
            page: document.documentElement.scrollWidth, table: table.scrollWidth, box: box.clientWidth,
            inside: edge.right <= card.right, scrolls: getComputedStyle(box).overflowX,
            offCentre: Math.abs(middle(table.querySelector('.row-actions')) - middle(table.querySelector('tbody tr'))),
        };
    }""")
    assert size["page"] <= width and size["inside"] and size["scrolls"] == "auto"
    assert size["offCentre"] < 2
    if width >= 1280 or width == 1024:  # room for everything without scrolling
        assert size["table"] <= size["box"]

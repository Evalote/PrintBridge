"""Names shown in the console come from outside (a sign-in add-on, an
uploaded file's name), so they must never run as script in an admin's browser.

The first test needs no browser and always runs. The others click through the
real page in Chromium and are skipped unless Playwright is installed:
    pip install playwright && playwright install chromium

The last tests check that the page stays usable: dropdowns stay open, wide
tables stay inside their card, and the filters, chart and colors work.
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
            browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"),
                                        args=["--host-resolver-rules=MAP print.test 127.0.0.1", "--no-proxy-server"])
        except sync_api.Error as e:
            pytest.skip(f"Chromium not available: {e}")
        page = browser.new_page()
        outside = []

        def only_this_server(route):
            if "127.0.0.1" in route.request.url or "//print.test:" in route.request.url:
                return route.continue_()
            outside.append(route.request.url)
            route.abort()

        page.route("**/*", only_this_server)
        yield page
        assert not outside, "the console must work on networks without internet access"
        browser.close()


@pytest.mark.parametrize("name", [JS_BREAKOUT, HTML_BREAKOUT])
def test_crafted_user_name_does_not_run_on_delete_or_role_change(client, live_url, browser_page, name):
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    # With a sign-in add-on, the name is whatever that person has set elsewhere.
    client.main.auth.create_local_user("eve@example.com", name, "evepass12")

    page = browser_page
    prompts = []
    page.on("dialog", lambda d: (prompts.append(d.message), d.dismiss()))
    page.goto(f"{live_url}/login")
    page.fill("#login-username", "admin@example.com")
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
    page.click("#devices-table button")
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


def test_every_icon_used_is_in_the_icon_file():
    source = "".join(t.read_text(encoding="utf-8") for t in TEMPLATES.glob("*.html"))
    available = set(re.findall(r'<symbol id="([\w-]+)"', (TEMPLATES.parent / "static" / "icons.svg").read_text(encoding="utf-8")))
    used = set(re.findall(r"""icon\(['"]([\w-]+)['"]\)""", source))
    assert used and used <= available


def test_printer_filters_survive_the_automatic_refresh(client, live_url, browser_page):
    printer_with_several_drivers(client)
    client.post("/api/printers", json={"name": "Front desk", "location": "Lobby"})
    page = browser_page
    page.goto(f"{live_url}/#printers")
    rows = page.locator("#printers-table tbody tr")
    page.wait_for_selector("#printers-table select")
    page.fill("#printers-search", "lobby")
    page.evaluate("refreshAll({ auto: true })")
    assert rows.count() == 1 and "Front desk" in rows.inner_text()
    page.fill("#printers-search", "")
    page.select_option("#printers-driver", label="Brother printer driver (2 models)")
    assert rows.count() == 1 and "Upstairs Printer" in rows.inner_text()
    page.reload()
    assert page.locator("#page-printers").is_visible()


def test_export_does_not_let_names_run_as_formulas(client, live_url, browser_page):
    client.post("/api/printers", json={"name": '=HYPERLINK("http://x")'})
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.wait_for_selector("#printers-table select")
    with page.expect_download() as download:
        page.click("text=Export")
    text = Path(download.value.path()).read_text(encoding="utf-8-sig")
    assert '"\'=HYPERLINK(""http://x"")"' in text


def test_label_printer_type_in_the_console(client, live_url, browser_page):
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.fill("#p-name", "Zebra")
    page.fill("#p-uri", "192.168.1.50")
    page.select_option("#p-kind", "zpl")
    page.click("text=Add printer >> nth=-1")
    row = page.locator("#printers-table tbody tr", has_text="Zebra")
    row.wait_for()
    assert "Label printer: ZPL" in row.inner_text() and "until its maker's driver is assigned" in row.inner_text()
    row.locator("[title=Edit]").click()
    page.select_option("[id^=edit-kind-]", "office")
    page.click("text=Save >> visible=true")
    page.wait_for_function("printersCache[0].kind === 'office' && editingPrinterId === null")
    page.wait_for_selector("#printers-table .note.warn", state="detached")


def test_dashboard_chart_and_lost_connection(client, live_url, browser_page):
    printer = client.post("/api/printers", json={"name": "P"}).json()
    key = client.post("/api/pair", json={"code": printer["quick_code"], "device_name": "PC"}).json()["device_key"]
    for number in ("1", "2"):
        client.post("/api/print-jobs", headers={"Authorization": f"Bearer {key}"},
                    json={"printer_id": printer["id"], "external_job_id": number, "job_name": HTML_BREAKOUT})
    page = browser_page
    page.goto(f"{live_url}/#dashboard")
    page.wait_for_selector("#jobs-chart .bar")
    for period in ("day", "week", "month"):
        page.click(f"[data-range={period}]")
        assert page.locator("#jobs-chart .bar").count() == 1
        assert page.inner_text("#chart-total").startswith("2 print jobs in the last")
    assert page.locator("#recent-jobs-table tbody tr").count() == 2
    assert page.evaluate("window.pwned") is None

    page.route("**/api/printers", lambda r: r.abort())
    page.evaluate("refreshAll({ auto: true })")
    assert "Can't reach" in page.inner_text("#server-status")
    assert page.locator("#recent-jobs-table tbody tr").count() == 2  # keeps what it had


def test_chosen_colors_are_remembered(client, live_url, browser_page):
    page = browser_page
    page.goto(live_url)
    before = page.evaluate("document.documentElement.dataset.theme")
    page.click("#theme-button")
    page.reload()
    assert {before, page.evaluate("document.documentElement.dataset.theme")} == {"light", "dark"}


def test_delete_driver_button(client, live_url, browser_page):
    printer_with_several_drivers(client)
    client.post("/api/drivers", data={"vendor": "Brother"}, files={"file": ("mac.ppd", b"x")})
    page = browser_page
    prompts = []
    page.on("dialog", lambda d: (prompts.append(d.message), d.accept()))
    page.goto(f"{live_url}/#drivers")
    rows = page.locator("#drivers-table tbody tr")
    page.wait_for_selector("#drivers-table button")
    assert page.evaluate("(t => t.scrollWidth <= t.parentElement.clientWidth)(document.getElementById('drivers-table'))")
    for filename, warning in (("mac.ppd", "No printer uses it"), ("gdi.zip", "Upstairs Printer")):
        with page.expect_response("**/api/drivers/*"):
            rows.filter(has_text=filename).locator("button[title=Delete]").click()
        page.wait_for_function("name => !document.getElementById('drivers-table').innerText.includes(name)", arg=filename)
        assert warning in prompts[-1]
    assert client.get("/api/printers").json()[0]["driver_id"] is None


def test_upload_a_folder_then_rename_the_driver(client, live_url, browser_page, tmp_path):
    folder = tmp_path / "Office laser"
    (folder / "amd64").mkdir(parents=True)
    source = Path(__file__).resolve().parent / "windows_driver"
    (folder / "pbtest.inf").write_bytes((source / "pbtest.inf").read_bytes())
    (folder / "amd64" / "pbtest.gpd").write_bytes((source / "pbtest.gpd").read_bytes())
    page = browser_page
    page.goto(f"{live_url}/#drivers")

    page.click("#d-submit")
    assert "Choose a file or folder first" in page.inner_text("#d-error")
    page.set_input_files("#d-file", folder / "pbtest.inf")
    page.click("#d-submit")
    page.wait_for_selector("#d-error >> text=Drop the whole folder")

    page.set_input_files("#d-folder", folder)
    assert (page.inner_text("#d-file-name"), page.inner_text("#d-file-hint")[:7]) == ("Office laser", "2 files")
    with page.expect_response("**/api/drivers") as response:
        page.click("#d-submit")
    assert response.value.status == 200, response.value.text()
    row = page.locator("#drivers-table tbody tr")
    page.wait_for_selector("#drivers-table >> text=PrintBridge Test Driver")
    assert "Office laser.zip" in row.inner_text()
    with zipfile.ZipFile(client.main.UPLOAD_DIR / "Office laser.zip") as z:
        assert sorted(z.namelist()) == ["Office laser/amd64/pbtest.gpd", "Office laser/pbtest.inf"]

    page.click("#drivers-table button[title=Edit]")
    page.fill("#edit-driver-name", HTML_BREAKOUT)
    page.evaluate("refreshAll({ auto: true })")
    with page.expect_response("**/api/drivers/*"):
        page.click("#drivers-table >> text=Save")
    page.wait_for_selector("#drivers-table button[title=Edit]")
    assert HTML_BREAKOUT in row.inner_text() and page.evaluate("window.pwned") is None


def test_drop_a_file(client, live_url, browser_page):
    page = browser_page
    page.goto(f"{live_url}/#drivers")
    page.evaluate("""() => {
        const dataTransfer = new DataTransfer();
        dataTransfer.items.add(new File(['x'], 'mac.ppd'));
        document.getElementById('d-file').dispatchEvent(new DragEvent('drop', { dataTransfer, bubbles: true, cancelable: true }));
    }""")
    page.wait_for_function("document.getElementById('d-file-name').innerText === 'mac.ppd'")
    page.click("#d-submit")
    page.wait_for_selector("#drivers-table >> text=mac.ppd")


def test_create_edit_and_reset_an_account(client, live_url, browser_page, monkeypatch):
    for name, value in {"SMTP_HOST": "mail.example.com", "SMTP_FROM": "p@example.com", "PUBLIC_URL": live_url}.items():
        monkeypatch.setenv(f"PRINTBRIDGE_{name}", value)
    sent = []
    monkeypatch.setattr(client.main.mailer, "send", lambda to, subject, email: sent.append((to, email.plain())))
    page = browser_page

    def sign_in(username, password):
        page.fill("#login-username", username)
        page.fill("#login-password", password)
        page.click("button[type=submit]")

    page.goto(f"{live_url}/#local-users")
    page.fill("#lu-username", "Billy")
    page.fill("#lu-password", "password1")
    page.click("#page-local-users >> text=Create account")
    page.wait_for_selector("#login-username")  # the first account turns on sign-in
    sign_in("billy", "password1")

    page.click('[data-page="local-users"]')
    page.click("#all-users-table button[title=Edit]")
    page.fill("#edit-user-email", "billy@example.com")
    page.locator("#all-users-table button", has_text="Save").focus()
    page.wait_for_timeout(4500)  # the automatic refresh doesn't throw the edit away
    assert page.input_value("#edit-user-email") == "billy@example.com"
    page.click("#all-users-table >> text=Save")
    page.wait_for_selector("#all-users-table >> text=billy@example.com")
    page.click('[data-page="settings"]')
    page.fill("#email-test-to", "billy@example.com")
    page.click("#email-test-button")
    page.wait_for_selector("#email-test-result.success")
    assert sent.pop()[0] == ["billy@example.com"]

    page.click("text=Sign out")
    page.click("text=Forgot your password?")
    page.fill("#forgot-username", "billy")
    page.click("text=Email me a link")
    page.wait_for_selector("#forgot-done")
    page.goto(re.search(r"http\S+", sent[0][1]).group())
    page.fill("#reset-password", "password2")
    page.fill("#reset-again", "password3")
    page.click("text=Save password")
    page.wait_for_selector("text=The passwords aren't the same.")
    page.fill("#reset-again", "password2")
    page.click("text=Save password")
    page.wait_for_selector("#reset-done")
    page.click("text=Go to sign in")
    sign_in("billy", "password2")
    page.wait_for_selector("#page-setup.active")  # nothing is set up yet


def test_a_regular_user_changes_their_own_password(client, live_url, browser_page):
    client.main.auth.create_local_user(None, "Admin", "adminpass1", username="admin")
    client.main.auth.create_local_user(None, HTML_BREAKOUT, "bobpass123", username="bob")
    page = browser_page
    page.goto(f"{live_url}/login")
    page.fill("#login-username", "bob")
    page.fill("#login-password", "bobpass123")
    page.click("button[type=submit]")
    page.click('[data-page="account"]')
    assert page.inner_text("#crumb") == "My account"

    def change(current, new, again, answer):
        for field, value in (("current", current), ("new", new), ("again", again)):
            page.fill(f"#own-{field}", value)
        page.click("#password-form button")
        page.wait_for_selector(f"#own-result >> text={answer}")

    change("bobpass123", "brandnew12", "brandnew13", "The new passwords do not match.")
    change("wrong", "brandnew12", "brandnew12", "The current password is incorrect")
    change("bobpass123", "brandnew12", "brandnew12", "Password changed")
    assert page.input_value("#own-current") == ""
    page.reload()
    page.wait_for_selector("#page-account.active")  # still signed in, on the same page
    assert client.main.auth.verify_local_login("bob", "brandnew12")
    assert page.evaluate("window.pwned") is None


def test_system_settings(client, live_url, browser_page, monkeypatch):
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    monkeypatch.setattr(client.main.updates, "fetch_latest", lambda: "99.0.0")
    page = browser_page
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    page.goto(f"{live_url}/login")
    page.fill("#login-username", "admin@example.com")
    page.fill("#login-password", "adminpass1")
    page.click("button[type=submit]")
    page.wait_for_selector("#update-badge >> text=Version 99.0.0 is available")
    page.click('[data-page="settings"]')

    form = page.locator("#mail-form")
    assert not page.is_visible("#mail-test")
    form.locator("[name=host]").fill("smtp.example.com")
    form.locator("[name=security]").select_option("ssl")
    form.locator("[name=username]").fill("printers@example.com")
    form.locator("[name=password]").fill("secret")
    form.locator("button[type=submit]").click()
    form.locator(".result.success").wait_for()
    assert form.locator("[name=port]").input_value() == "465" and form.locator("[name=password]").input_value() == ""
    assert page.is_visible("#mail-test") and page.inner_text("#mail-badge") == "Configured"
    form.locator("[name=host]").fill("other.example.com")
    form.locator("button[type=submit]").click()
    form.locator("text=Enter the password again").wait_for()
    form.locator("text=Disable email").click()
    page.wait_for_selector("#mail-badge >> text=Not configured")

    organization = page.locator("form", has=page.locator("[name=organization_name]"))
    organization.locator("[name=organization_name]").fill(HTML_BREAKOUT)
    # 127.0.0.1 is no use in an email that is read on another computer.
    assert page.is_visible("#local-address") and client.main.mailer.public_url() is None
    organization.locator("[name=public_url]").fill("http://print.lan")
    organization.locator("button[type=submit]").click()
    organization.locator(".result.success").wait_for()
    assert client.main.mailer.public_url() == "http://print.lan" and not page.is_visible("#local-address")
    page.set_input_files("#logo-file", TEMPLATES.parent / "static" / "logo.svg")
    page.wait_for_selector("#logo-preview")
    assert client.main.settings.logo().startswith(b"\x89PNG")

    dates = page.locator("form", has=page.locator("[name=time_zone]"))
    assert dates.locator("[name=time_zone] option:checked").inner_text() == "Select your time zone"
    assert re.fullmatch(r"1970-01-01 \d\d:00|1969-12-31 \d\d:00", page.evaluate("formatDate(0)"))
    dates.locator("button[type=submit]").click()  # nothing has to be selected
    dates.locator(".result.success").wait_for()
    assert client.main.settings.get("time_zone") == ""
    dates.locator("[name=time_zone]").select_option("Asia/Tokyo")
    dates.locator("[name=date_format]").select_option("dots")
    dates.locator("button[type=submit]").click()
    dates.locator(".result.success").wait_for()
    assert page.evaluate("[formatDate(0), formatDate(0, { time: false })]") == ["01.01.1970 09:00", "01.01.1970"]

    # The chart counts a job on its own day in the chosen time zone.
    for zone, day in ("Pacific/Kiritimati", "2"), ("Pacific/Pago_Pago", "1"):
        page.evaluate("zone => { SETTINGS.time_zone = zone; chartRange = 'week'; }", zone)
        assert page.evaluate("clockParts(new Date(Date.UTC(2026, 0, 1, 12))).day") == f"0{day}"
        for period in "day", "week", "month":
            assert page.evaluate("""period => {
                chartRange = period;
                jobHistory = [{ start: Math.floor(Date.now() / 900000) * 900, jobs: 3 }];
                const all = chartPeriods();
                return [all.at(-1).jobs, all.reduce((sum, p) => sum + p.jobs, 0)];
            }""", period) == [3, 3]

    page.goto(f"{live_url}/auth/logout")
    page.wait_for_selector(".organization >> text=<img src=x")
    assert page.evaluate("window.pwned") is None
    assert errors == []


def test_the_server_address_starts_as_the_one_in_use(client, live_url, browser_page):
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    page = browser_page
    address = live_url.replace("127.0.0.1", "print.test")
    page.goto(f"{address}/login")
    page.fill("#login-username", "admin@example.com")
    page.fill("#login-password", "adminpass1")
    page.click("button[type=submit]")
    page.click('[data-page="settings"]')
    field = page.locator("#public-url")
    page.wait_for_function("document.getElementById('public-url').value")
    assert field.input_value() == address == client.main.mailer.public_url()
    save = page.locator("form", has=field).locator("button[type=submit]")
    result = page.locator("form", has=field).locator(".result.success")
    for typed, saved in ("https://printers.example.com", "https://printers.example.com"), ("", address):
        field.fill(typed)
        save.click()
        result.wait_for()
        assert field.input_value() == saved == client.main.mailer.public_url()
    client.main.settings.save({"public_url": "https://printers.example.com"})
    page.reload()
    page.wait_for_selector("#page-settings")
    assert field.input_value() == client.main.mailer.public_url() == "https://printers.example.com"


def test_turning_on_https(client, live_url, browser_page):
    """From the button to a console that always opens with HTTPS."""
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    address = live_url.replace("127.0.0.1", "print.test")
    # Like a browser where someone went on past the warning.
    page = browser_page.context.browser.new_context(ignore_https_errors=True).new_page()

    def sign_in():
        page.fill("#login-username", "admin@example.com")
        page.fill("#login-password", "adminpass1")
        page.click("button[type=submit]")
        page.wait_for_url("**/")
        page.click('[data-page="settings"]')

    page.goto(f"{address}/login")
    sign_in()
    card = page.locator("#https-card")
    assert card.locator("[name=addresses]").input_value() == "print.test"
    card.locator("#https-button").click()
    card.locator("#https-link").wait_for()
    assert card.locator("#https-badge").inner_text() == "On"
    assert card.locator("[name=required]").is_disabled()
    with page.expect_download() as download:
        card.locator("text=Download certificate").click()
    assert "BEGIN CERTIFICATE" in Path(download.value.path()).read_text()

    questions = []
    page.once("dialog", lambda d: (questions.append(d.message), d.accept()))
    card.locator("[name=addresses]").fill("print.test, print.example.com")
    card.locator("#https-button").click()
    card.locator("#https-form .result.success").wait_for()
    assert "trust that one again" in questions[0]

    card.locator("#https-link").click()
    page.wait_for_url("https://print.test:*/login")
    sign_in()
    card.locator("[name=required]").check()
    card.locator("#https-on form button").click()
    card.locator("#https-on .result.success").wait_for()
    assert page.locator("#public-url").input_value() == address.replace("http", "https")

    page.goto(address)
    assert page.url == address.replace("http", "https") + "/"
    page.context.close()

"""Buildings, floors and rooms of printers."""
import csv
import io
from pathlib import Path

from test_admin_ui import HTML_BREAKOUT, browser_page  # noqa: F401


def add(client, name, building="", floor="", location=""):
    r = client.post("/api/printers", json={"name": name, "building": building, "floor": floor, "location": location})
    assert r.status_code == 200, r.text
    return r.json()


def test_save_and_change(client):
    p = add(client, "A", " Main building ", " 2 ", "Room 204")
    assert (p["building"], p["floor"], p["location"]) == ("Main building", "Floor 2", "Room 204")
    assert client.get("/api/printers").json()[0]["floor"] == "Floor 2"

    url = f"/api/printers/{p['id']}"
    changed = client.patch(url, json={"floor": "-1"}).json()  # leaves the rest alone
    assert (changed["building"], changed["floor"], changed["location"]) == ("Main building", "Floor -1", "Room 204")
    assert client.patch(url, json={"floor": "Ground floor"}).json()["floor"] == "Ground floor"
    assert client.patch(url, json={"building": "", "floor": ""}).json()["building"] == ""
    assert client.patch(url, json={"building": "x" * 101}).status_code == 422

    # Programs made for 0.2.0 only know "location".
    old = client.post("/api/printers", json={"name": "B", "location": "Lobby"}).json()
    assert (old["building"], old["floor"], old["location"]) == ("", "", "Lobby")


def headings(page):
    return [" ".join(text.split()) for text in page.locator("#printers-table .group-heading").all_inner_texts()]


def names(page):
    return page.locator("#printers-table .item strong").all_inner_texts()


def test_the_list_is_grouped_and_filtered(client, live_url, browser_page):  # noqa: F811
    add(client, "Plain")
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.wait_for_selector("#printers-table .item")
    assert headings(page) == [] and not page.is_visible("#printers-place")

    add(client, "Ten", "HQ", "10")
    add(client, "Two", "HQ", "2", "Room 204")
    add(client, "Two again", "hq", "floor 2")
    add(client, "Annex", "Annex")
    add(client, "No building", floor="1")
    page.evaluate("refreshAll({ auto: true })")
    assert headings(page) == ["Annex 1 printer", "HQ, Floor 2 2 printers", "HQ, Floor 10 1 printer", "Floor 1 1 printer",
                              "No building or floor 1 printer"]
    assert names(page) == ["Annex", "Two", "Two again", "Ten", "No building", "Plain"]

    page.select_option("#printers-place", label="HQ")
    page.evaluate("refreshAll({ auto: true })")
    assert names(page) == ["Two", "Two again", "Ten"]
    page.select_option("#printers-place", label="HQ, Floor 2")
    assert names(page) == ["Two", "Two again"]
    page.select_option("#printers-place", label="No building or floor")
    assert names(page) == ["Plain"]
    page.select_option("#printers-place", label="Any location")
    page.fill("#printers-search", "hq, floor 2, room")
    assert names(page) == ["Two"]

    with page.expect_download() as download:
        page.click("text=Export")
    text = Path(download.value.path()).read_text(encoding="utf-8-sig")
    [row] = csv.DictReader(io.StringIO(text))
    assert (row["Building"], row["Floor"], row["Room or area"]) == ("HQ", "Floor 2", "Room 204")


def test_add_and_edit_in_the_console(client, live_url, browser_page):  # noqa: F811
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.fill("#p-name", "Copier")
    page.fill("#p-building", HTML_BREAKOUT)
    page.fill("#p-floor", "3")
    page.fill("#p-location", "Hall")
    page.click(".printer-form button")
    page.wait_for_selector("#printers-table .group-heading")
    assert headings(page) == [f"{HTML_BREAKOUT}, Floor 3 1 printer"]
    assert page.input_value("#p-building") == ""
    assert page.locator("#known-buildings option").get_attribute("value") == HTML_BREAKOUT

    page.click("#printers-table [title=Edit]")
    assert page.input_value("[id^=edit-floor-]") == "Floor 3"
    page.fill("[id^=edit-building-]", "Main building")
    page.fill("[id^=edit-floor-]", "")
    page.click("#printers-table >> text=Save")
    page.wait_for_function("editingPrinterId === null && printersCache[0].building === 'Main building'")
    page.wait_for_selector("#printers-table .item")
    assert headings(page) == ["Main building 1 printer"]
    assert page.evaluate("window.pwned") is None
    assert client.get("/api/printers").json()[0]["location"] == "Hall"

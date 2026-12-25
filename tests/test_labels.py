"""Labels with quick codes, printed from the console. Skipped without
Playwright: see test_admin_ui.py."""
import re
import time

import pytest

from tests.test_admin_ui import HTML_BREAKOUT, browser_page  # noqa: F401


def add_printers(client, count):
    return [client.post("/api/printers", json={"name": f"Printer {n}", "location": f"Room {n}"}).json()
            for n in range(1, count + 1)]


def pdf_pages(page, paper):
    pdf = page.pdf(format=paper, prefer_css_page_size=False, margin={side: "10mm" for side in ("top", "right", "bottom", "left")})
    return len(re.findall(rb"/Type\s*/Page\b", pdf))


def test_print_labels_for_the_printers_shown(client, live_url, browser_page):  # noqa: F811
    printers = add_printers(client, 12)
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.wait_for_selector("#printers-table select")
    page.fill("#printers-search", "room 12")
    page.click("text=Print labels")
    labels = page.locator(".label")
    assert labels.count() == 1
    text = labels.inner_text()
    assert "Printer 12" in text and "Room 12" in text and printers[11]["quick_code"] in text
    assert "Server:" in text

    page.click("#labels-all")
    assert labels.count() == 12
    page.fill("#labels-address", "")
    assert "Server:" not in labels.first.inner_text()
    page.locator("#labels-printers input").first.uncheck()
    page.evaluate("refreshAll({ auto: true })")
    assert labels.count() == 11 and "Printer 1\n" not in page.locator("#labels-sheets").inner_text()
    assert page.locator("#labels-summary").inner_text() == "11 labels on 2 pages"

    page.click("#labels-all")
    page.click("#labels-all")
    assert labels.count() == 0 and page.locator("#labels-print").is_disabled()


@pytest.mark.parametrize("paper", ["A4", "Letter"])
def test_only_the_labels_are_printed_and_each_sheet_is_one_page(client, live_url, browser_page, paper):  # noqa: F811
    add_printers(client, 12)
    page = browser_page
    page.goto(f"{live_url}/#labels")
    page.wait_for_selector(".label")
    for size, pages in [("small", 2), ("medium", 3), ("large", 12)]:
        page.select_option("#labels-size", size)
        assert pdf_pages(page, paper) == pages
    page.emulate_media(media="print", color_scheme="dark")
    # The browser paints the margins too, black for a dark page.
    page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == "light"
    for hidden in (".sidebar", ".topbar", ".labels-options", "#page-labels .page-header"):
        assert not page.locator(hidden).is_visible()


def test_long_text_fits_on_a_label(client, live_url, browser_page):  # noqa: F811
    printer = client.post("/api/printers", json={"name": "Reception " * 20, "location": "Building " * 20}).json()
    client.put(f"/api/printers/{printer['id']}/code-limits", json={"expires_at": time.time() + 86400, "max_uses": None})
    page = browser_page
    page.goto(f"{live_url}/#labels")
    page.wait_for_selector(".label")
    page.fill("#labels-address", "https://printers.a-long-department-name.example-organization.com:8000")
    for size in ("small", "medium", "large"):
        page.select_option("#labels-size", size)
        # The text is centered, so text that doesn't fit would be cut off at the top too.
        assert page.evaluate("""() => {
            const label = document.querySelector('.label'), box = label.getBoundingClientRect();
            return [...label.children].every(e => {
                const r = e.getBoundingClientRect();
                return r.top >= box.top && r.bottom <= box.bottom && r.left >= box.left && r.right <= box.right + 1;
            });
        }"""), size


def test_codes_that_do_not_work_are_not_selected(client, live_url, browser_page):  # noqa: F811
    expired, limited, _ = add_printers(client, 3)
    with client.main.db.get_db() as conn:
        conn.execute("UPDATE printers SET code_expires_at = 1000 WHERE id = ?", (expired["id"],))
        conn.execute("UPDATE printers SET code_expires_at = ? WHERE id = ?", (time.time() + 86400 * 9, limited["id"]))
    page = browser_page
    page.goto(f"{live_url}/#labels")
    page.wait_for_selector(".label")
    text = page.locator("#labels-sheets").inner_text()
    assert expired["quick_code"] not in text and limited["quick_code"] in text
    assert text.count("Code valid through") == 1
    assert "The code has expired" in page.locator("#labels-printers").inner_text()


def test_a_crafted_name_does_not_run_on_a_label(client, live_url, browser_page):  # noqa: F811
    client.post("/api/printers", json={"name": HTML_BREAKOUT, "location": HTML_BREAKOUT})
    page = browser_page
    page.goto(f"{live_url}/#labels")
    page.wait_for_selector(".label")
    page.fill("#labels-address", HTML_BREAKOUT)
    page.wait_for_timeout(200)
    assert page.evaluate("window.pwned") is None


def test_regular_users_can_print_labels(secured):
    _, user_client = secured
    assert 'id="page-labels"' in user_client().get("/").text

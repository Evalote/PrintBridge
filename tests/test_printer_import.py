"""Importing a printer list from an Excel or CSV file."""
import io
import re
import zipfile
from pathlib import Path

import openpyxl
import pytest

from test_admin_ui import HTML_BREAKOUT, browser_page  # noqa: F401 (a fixture)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def workbook(*sheets) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for number, rows in enumerate(sheets):
        sheet = book.create_sheet(f"Sheet {number}")
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def preview(client, data, name="list.csv"):
    data = data.encode() if isinstance(data, str) else data
    return client.post("/api/printers/import/preview", files={"file": (name, data)})


def read(client, data, name="list.csv"):
    response = preview(client, data, name)
    assert response.status_code == 200, response.text
    return response.json()


def refusal(client, data, name="list.csv"):
    response = preview(client, data, name)
    assert response.status_code == 422, response.text
    return response.json()["detail"]


def test_excel_file(client):
    data = workbook([["Read me first"]], [
        ["Printers of the main office"],
        [],
        ["Printer name", "IP Address", "Site", "Floor", "Room", "Asset tag"],
        ["Reception", "192.168.1.50", "Main", 2, 204.0, "A-1"],
        [None, None, None, None, None, None],
        ["Copy room", "ipp://192.168.1.51/ipp/print", None, "Ground", "Copy room", None],
    ])
    answer = read(client, data, "list.xlsx")
    first, second = answer["printers"]
    assert {k: first[k] for k in ("row", "name", "printer_uri", "building", "floor", "location", "kind", "problems", "warnings")} == {
        "row": 4, "name": "Reception", "printer_uri": "192.168.1.50", "building": "Main", "floor": "2",
        "location": "204", "kind": "office", "problems": [], "warnings": []}
    assert (second["row"], second["floor"]) == (6, "Ground")
    assert answer["ignored"] == ["Asset tag"]
    assert client.get("/api/printers").json() == []  # a preview adds nothing


@pytest.mark.parametrize("data", [
    "Name,Address\nCafé,10.0.0.5\n".encode("utf-8-sig"),
    "Name;Address\r\nCafé;10.0.0.5\r\n".encode("cp1252"),
    "sep=;\nName;Address\nCafé;10.0.0.5\n".encode(),
    "Name\tAddress\nCafé\t10.0.0.5\n".encode("utf-16"),
    '"NAME","ip-address"\n"Café","10.0.0.5"\n'.encode(),
    '"PortName","Name"\n"IP_10.0.0.5","Café"\n'.encode(),  # Get-Printer | Export-Csv
])
def test_kinds_of_csv(client, data):
    [printer] = read(client, data)["printers"]
    assert (printer["name"], printer["printer_uri"]) == ("Café", "10.0.0.5")


def test_files_that_cannot_be_used(client):
    assert '"Name"' in refusal(client, "Address\n10.0.0.5\n")
    assert '"Name"' in refusal(client, b"")
    assert '"Name"' in refusal(client, b"%PDF-1.7\x00\xff\x00")
    assert "no printers below" in refusal(client, "Name,Address\n,\n")
    assert "older Excel file" in refusal(client, b"\xd0\xcf\x11\xe0" + b"\0" * 100, "list.xls")
    assert "can't be read" in refusal(client, b"PK\x03\x04 broken", "list.xlsx")
    other_zip = io.BytesIO()
    with zipfile.ZipFile(other_zip, "w") as z:
        z.writestr("content.xml", "<x/>")
    assert "can't be read" in refusal(client, other_zip.getvalue(), "list.ods")
    assert "1,001 printers" in refusal(client, "Name\n" + "".join(f"P{i}\n" for i in range(1001)))
    assert "10 MB" in refusal(client, b"Name\n" + b"x" * (10 * 1024 ** 2))


def edited_workbook(name, change):
    """A normal workbook with one file inside it changed."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook([["Name"], ["Reception"]]))) as old, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for entry in old.namelist():
            data = old.read(entry)
            new.writestr(entry, change(data) if entry == name else data)
    return out.getvalue()


def test_hostile_workbooks(client):
    sheet = "xl/worksheets/sheet1.xml"
    bomb = edited_workbook(sheet, lambda data: data + b" " * (60 * 1024 ** 2))
    assert len(bomb) < 1024 ** 2
    assert "too much" in refusal(client, bomb, "list.xlsx")

    # A made-up row number must not make the server count to it.
    far = edited_workbook(sheet, lambda data: data.replace(b'<row r="2"', b'<row r="99999999999"'))
    assert "no printers below" in refusal(client, far, "list.xlsx")

    strings = "xl/sharedStrings.xml"
    entity = edited_workbook(strings, lambda data: re.sub(rb"<sst", b'<!DOCTYPE x [<!ENTITY f SYSTEM "file:///etc/passwd">]><sst',
                                                          data, count=1).replace(b"Reception", b"A&f;B"))
    response = preview(client, entity, "list.xlsx")
    assert "root:" not in response.text


def test_problems_and_warnings(client):
    client.post("/api/printers", json={"name": "Office", "printer_uri": "ipp://10.0.0.1/ipp/print"})
    rows = read(client, "\n".join([
        "Name,Address,Type,Driver",
        "office,10.0.0.1,,",
        "Office,10.0.0.2,,",
        ",10.0.0.3,,",
        "Lab,10.0.0.4,Laser,HP",
        "lab,10.0.0.5,,",
        "Desk,USB001,,",
        "Other,10.0.0.1,ZPL,",
        "Later,,,",
    ]))["printers"]
    assert [r["added_as"] for r in rows] == ["Office"] + [None] * 7
    problems = [" ".join(r["problems"]) for r in rows]
    warnings = [" ".join(r["warnings"]) for r in rows]
    assert not problems[0] and not warnings[0]
    assert 'printer "Office"' in problems[1]
    assert "missing" in problems[2]
    assert not problems[3] and '"Laser"' in warnings[3] and '"HP"' in warnings[3] and rows[3]["kind"] == "office"
    assert "row 5" in problems[4]
    assert "USB" in problems[5]
    assert not problems[6] and 'printer "Office"' in warnings[6] and rows[6]["kind"] == "zpl"
    assert not problems[7] and "no address" in warnings[7]


def test_list_from_windows(client):
    rows = read(client, "\n".join([
        "#TYPE Microsoft.Management.Infrastructure.CimInstance", "Name,PortName,Type,Location",
        "A,IP_10.0.0.5,Local,Lab", "B,10.0.0.6_1,Local,", "C,WSD-1234-5678,Local,", "D,nul:,Local,"]))["printers"]
    assert [r["printer_uri"] for r in rows] == ["10.0.0.5", "10.0.0.6", "", ""]
    assert not rows[0]["warnings"] and not rows[1]["warnings"] and "no address" in rows[2]["warnings"][0]


def test_building_and_floor_are_kept(client):
    client.post("/api/printers/import", json={"printers": [
        {"name": "A", "building": "Main", "floor": "2", "location": "Room 204"}, {"name": "B", "floor": "Ground"}]})
    assert [p["location"] for p in client.get("/api/printers").json()] == ["Main, Floor 2, Room 204", "Ground"]


def test_drivers_are_found_by_name(client):
    with client.main.db.get_db() as conn:
        conn.executemany("INSERT INTO drivers (id, name, windows_models) VALUES (?, ?, ?)", [
            (1, "HP Universal", '[{"name": "HP UPD PCL 6"}, {"name": "HP UPD PS"}]'),
            (2, "Twin", "[]"), (3, "Twin", "[]")])
    rows = read(client, "Name,DriverName\nA,hp universal\nB,HP UPD PS\nC,Twin\n")["printers"]
    assert [(r["driver_id"], r["driver_model"]) for r in rows] == [(1, None), (1, "HP UPD PS"), (None, None)]
    results = client.post("/api/printers/import", json={"printers": rows}).json()["results"]
    assert all(r["id"] for r in results)
    saved = client.get("/api/printers").json()
    assert [(p["driver"], p["driver_id"], p["driver_model"]) for p in saved] == [
        ("HP Universal", 1, None), ("HP Universal", 1, "HP UPD PS"), ("", None, None)]


def test_import_adds_what_it_can(client):
    answer = client.post("/api/printers/import", json={"printers": [
        {"name": "One", "printer_uri": "10.0.0.1", "location": "Lab", "kind": "zpl"},
        {"name": "one", "printer_uri": "10.0.0.2"},
        {"name": "Two", "driver_id": 99},
        {"name": "Three"},
    ]}).json()["results"]
    assert [bool(r["id"]) for r in answer] == [True, False, False, True]
    assert "too similar" in answer[1]["error"] and answer[2]["error"] == "Driver not found"
    printers = client.get("/api/printers").json()
    assert [(p["name"], p["location"], p["kind"]) for p in printers] == [("One", "Lab", "zpl"), ("Three", "", "office")]
    assert len({p["quick_code"] for p in printers}) == 2
    too_many = {"printers": [{"name": f"P{i}"} for i in range(1001)]}
    assert client.post("/api/printers/import", json=too_many).status_code == 422


def test_only_admins_can_import(secured):
    _admin, user_client = secured
    for person, status in ((user_client(), 403), (None, 401)):
        person = person or type(_admin)(_admin.main.app, base_url="http://testserver")
        assert person.get("/api/printers/import/template").status_code == status
        assert preview(person, "Name\nA\n").status_code == status
        assert person.post("/api/printers/import", json={"printers": []}).status_code == status


def test_template(client):
    with client.main.db.get_db() as conn:
        conn.execute("INSERT INTO drivers (name, windows_models) VALUES ('=1+1', '[]')")
    response = client.get("/api/printers/import/template")
    assert response.headers["content-type"] == XLSX
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    assert book["Choices"]["B2"].value == "=1+1" and book["Choices"]["B2"].data_type == "s"
    assert len(book["Printers"].data_validations.dataValidation) == 2
    assert "no printers below" in refusal(client, response.content, "template.xlsx")  # it has no examples to delete

    book["Printers"].append(["Reception", "Main", "2", "007", "10.0.0.1", "Label printer: ZPL (most Zebra)", "=1+1"])
    filled = io.BytesIO()
    book.save(filled)
    [printer] = read(client, filled.getvalue(), "template.xlsx")["printers"]
    assert (printer["building"], printer["floor"], printer["location"], printer["kind"]) == ("Main", "2", "007", "zpl")
    assert not printer["problems"] and not printer["warnings"][1:]


def test_types_are_called_the_same_in_the_console(client):
    page = (Path(__file__).resolve().parent.parent / "app" / "templates" / "admin.html").read_text(encoding="utf-8")
    block = re.search(r"const PRINTER_KINDS = \{(.*?)\};", page, re.DOTALL).group(1)
    assert dict(re.findall(r"(\w+): '([^']*)'", block)) == client.main.printer_import.KIND_LABELS


def test_import_in_the_console(client, live_url, browser_page, tmp_path):  # noqa: F811
    client.post("/api/printers", json={"name": "Old", "printer_uri": "10.0.0.9"})
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.click("text=Import list")

    page.set_input_files("#import-file", {"name": "bad.csv", "mimeType": "text/csv", "buffer": b"x"})
    page.wait_for_selector("#import-error >> text=The first row must have headings")

    crafted = f'"{HTML_BREAKOUT}"'
    lines = ["Name,Address,Type,Status", "Old,10.0.0.9,,", "Reception,10.0.0.1,,", "reception,10.0.0.2,,",
             f"{crafted},10.0.0.3,{crafted},", "Left out,10.0.0.4,,"]
    page.set_input_files("#import-file", {"name": "list.csv", "mimeType": "text/csv", "buffer": "\n".join(lines).encode()})
    page.wait_for_selector("#import-results:visible")
    summary = page.inner_text("#import-summary")
    assert "Found 5 printers, 1 of them already added." in summary and "aren't used: Status" in summary
    assert page.inner_text("#import-add") == "Add 3 printers"  # not the one with a problem

    page.fill("[aria-label='Name for row 4']", "Reception 2")
    assert page.inner_text("#import-add") == "Add 4 printers"
    page.uncheck("[aria-label='Add printer for row 6']")
    page.fill("[aria-label='Room or area for row 3']", "Lobby")
    page.click("#import-add")
    page.wait_for_selector("#import-summary >> text=Added 3 printers")
    printers = client.get("/api/printers").json()
    assert [(p["name"], p["location"]) for p in printers] == [
        ("Old", ""), ("Reception", "Lobby"), ("Reception 2", ""), (HTML_BREAKOUT, "")]
    assert page.inner_text("#import-add") == "Add printers" and page.is_disabled("#import-add")
    assert page.evaluate("window.pwned") is None


def test_an_exported_list_can_be_imported(client, live_url, browser_page):  # noqa: F811
    client.post("/api/printers", json={"name": "=1+1", "location": "Lab", "printer_uri": "10.0.0.1", "kind": "label"})
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.wait_for_selector("#printers-table button[title=Edit]")
    with page.expect_download() as download:
        page.click("text=Export")
    data = Path(download.value.path()).read_bytes()
    assert read(client, data)["printers"][0]["added_as"] == "=1+1"
    client.delete("/api/printers/1")
    [printer] = read(client, data)["printers"]
    assert (printer["name"], printer["location"], printer["kind"], printer["warnings"]) == ("=1+1", "Lab", "label", [])

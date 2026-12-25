"""
Reads a printer list from a spreadsheet: an Excel workbook (.xlsx) or a CSV file.

It adds nothing. The console shows an admin what was found, lets them correct it,
and sends the chosen printers to POST /api/printers/import.

The file is untrusted. Its size and the size of what is inside are limited, only
the values of cells are read, and formulas aren't calculated.
"""

import csv
import io
import re
import zipfile
from datetime import date, datetime
from typing import BinaryIO, Callable, Iterable

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from . import printer_status

MAX_FILE_BYTES = 10 * 1024 ** 2
MAX_UNPACKED_BYTES = 50 * 1024 ** 2
MAX_PRINTERS = 1000
MAX_COLUMNS = 50
EXCEL_ROWS = 1_048_576
HEADING_ROWS = 20  # lists often start with a title; the headings must be in the first rows

# What each column may be called, ignoring capitals, spaces and punctuation. If
# a file has several of them, the first in the list is used. The export from the
# Printers page uses the headings in TEMPLATE_COLUMNS. "PortName" and
# "DriverName" are from Windows' own list (Get-Printer | Export-Csv).
HEADINGS = {
    "name": ["name", "printername", "printer", "queuename", "queue", "displayname"],
    "building": ["building", "site"],
    "floor": ["floor", "level", "storey", "story"],
    "location": ["roomorarea", "room", "area", "location"],
    "printer_uri": ["address", "ipaddress", "ip", "networkaddress", "printeraddress", "printeruri",
                    "uri", "url", "hostname", "host", "portname"],
    "kind": ["type", "printertype", "kind"],
    "driver": ["driver", "drivername"],
}
MAX_LENGTH = {"name": 200, "building": 100, "floor": 100, "location": 200, "printer_uri": 300, "kind": 100, "driver": 200}
LABELS = {"name": "Name", "building": "Building", "floor": "Floor", "location": "Room or area",
          "printer_uri": "Address", "kind": "Type", "driver": "Driver"}

# Must match PRINTER_KINDS in admin.html (a test checks this).
KIND_LABELS = {
    "office": "Office printer",
    "zpl": "Label printer: ZPL (most Zebra)",
    "epl": "Label printer: EPL2 (older Zebra)",
    "cpcl": "Label printer: CPCL (mobile Zebra)",
    "label": "Other label or receipt printer",
}
# "Local" is what Windows' own list says about nearly every printer.
OTHER_KIND_NAMES = {"office": "office", "local": "office", "epl2": "epl", "label printer": "label", "receipt": "label", "receipt printer": "label"}
KINDS = {**{label.lower(): kind for kind, label in KIND_LABELS.items()}, **{kind: kind for kind in KIND_LABELS}, **OTHER_KIND_NAMES}


class ImportRefused(Exception):
    """The file can't be used. The message is shown to the admin."""


# ---------- Reading ----------

def read(source: BinaryIO) -> dict:
    """The printers in the file as {"rows": [...], "ignored": [headings that aren't used]}.
    Each row has the text of every column in HEADINGS, and its number in the file."""
    data = source.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ImportRefused("The file is larger than 10 MB. Save only the list of printers in a new file.")
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise ImportRefused("This is an older Excel file (.xls), or it has a password. Open it in Excel and save it "
                            "as an Excel workbook (.xlsx) without a password.")
    tables = _workbook_tables(data) if data.startswith(b"PK") else _csv_tables(data)

    # In a workbook the first sheet with printers counts. A CSV file is read once
    # for each separator, and only the right one finds all headings.
    best = None
    for table, first_is_enough in tables:
        found = _find_headings(table)
        if found and (best is None or len(found[1]) > len(best[1][1])):
            best = table, found
            if first_is_enough:
                break
    if not best:
        raise ImportRefused('No column called "Name" was found. The first row must have headings, such as Name and '
                            "Address. The template shows how.")
    table, (heading_index, columns) = best

    rows = []
    for number, cells in table[heading_index + 1:]:
        row = {field: cells[column] if column < len(cells) else "" for field, column in columns.items()}
        if any(row.values()):
            rows.append({"row": number, **{field: row.get(field, "") for field in HEADINGS}})
    if not rows:
        raise ImportRefused("The file has headings, but no printers below them.")
    if len(rows) > MAX_PRINTERS:
        raise ImportRefused(f"The file has {len(rows):,} printers. The limit is {MAX_PRINTERS:,} at a time, "
                            "so divide it into several files.")
    ignored = [text for i, text in enumerate(table[heading_index][1]) if text and i not in columns.values()]
    return {"rows": rows, "ignored": ignored}


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # room 204 is stored as 204.0
    if isinstance(value, datetime) and not (value.hour or value.minute or value.second):
        value = value.date()
    if isinstance(value, date):
        value = value.isoformat()
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())
    # The Printers page exports =A1 as '=A1, so that it doesn't run as a formula.
    return text[1:] if re.match(r"'[=+\-@]", text) else text


def _filled_rows(rows: Iterable) -> list[tuple[int, list[str]]]:
    """(row number, cells) for every row that isn't empty."""
    filled = []
    for number, values in enumerate(rows, start=1):
        cells = [_text(v) for v in values[:MAX_COLUMNS]]
        if any(cells):
            filled.append((number, cells))
    return filled


def _workbook_tables(data: bytes):
    unreadable = ImportRefused("This file can't be read. Open it in your spreadsheet program and save it as an "
                               "Excel workbook (.xlsx) or a CSV file.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            unpacked = sum(entry.file_size for entry in z.infolist())
    except Exception:
        raise unreadable
    if unpacked > MAX_UNPACKED_BYTES:
        raise ImportRefused("There is too much in this workbook. Save only the list of printers in a new file.")
    try:
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        tables = []
        for sheet in book.worksheets:
            if sheet.sheet_state == "visible":
                # Without its own limit, a made-up row number could keep this busy forever.
                rows = sheet.iter_rows(max_row=EXCEL_ROWS, max_col=MAX_COLUMNS, values_only=True)
                tables.append((_filled_rows(rows), True))
        return tables
    except Exception:  # a damaged workbook can raise nearly anything
        raise unreadable


def _csv_tables(data: bytes):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")  # what Excel writes for plain "CSV"
    # Excel uses a semicolon in countries where the comma is for decimals.
    tables = []
    for separator in ",;\t":
        try:
            tables.append((_filled_rows(csv.reader(io.StringIO(text, newline=""), delimiter=separator)), False))
        except csv.Error:
            continue
    return tables


def _find_headings(table) -> tuple[int, dict[str, int]] | None:
    """Where the headings are in the table, and the column of each field. None
    without a column for the name."""
    best = None
    for index, (_number, cells) in enumerate(table[:HEADING_ROWS]):
        names = [re.sub(r"[\W_]+", "", cell).lower() for cell in cells]
        columns = {}
        for field, headings in HEADINGS.items():
            found = next((h for h in headings if h in names), None)
            if found:
                columns[field] = names.index(found)
        if "name" in columns and (best is None or len(columns) > len(best[1])):
            best = index, columns
    return best


# ---------- Checking ----------

def _host(address: str) -> str | None:
    places = printer_status.places_to_try(address) if address else None
    return places[0].lower() if places else None


def review(rows: list[dict], printers: list[dict], drivers: list[dict], queue_name: Callable[[str], str]) -> list[dict]:
    """What the console shows for each row. `problems` have to be solved before
    the printer can be added, `warnings` don't. `added_as` is set for printers
    that PrintBridge already has."""
    known_names = {queue_name(p["name"]): p for p in printers}
    known_hosts = {_host(p["printer_uri"]): f'the printer "{p["name"]}"' for p in printers if _host(p["printer_uri"])}
    names_in_file = {}
    reviewed = []
    for row in rows:
        row, problems, warnings = dict(row), [], []
        for field, limit in MAX_LENGTH.items():
            if len(row[field]) > limit:
                row[field] = row[field][:limit].strip()
                warnings.append(f"{LABELS[field]} was shortened to {limit} characters.")
        # Windows calls the port of a network printer IP_192.168.1.50 or 192.168.1.50_1.
        # Other ports, such as WSD-..., don't say where the printer is.
        address = re.sub(r"^(?:IP_)?(\d+\.\d+\.\d+\.\d+)(?:_\d+)?$", r"\1", row["printer_uri"])
        address = row["printer_uri"] = re.sub(r"^(WSD-.*|(PORTPROMPT|FILE|nul):.*)$", "", address, flags=re.IGNORECASE)
        host = _host(address)

        added_as = None
        key = queue_name(row["name"]) if row["name"] else None
        known = known_names.get(key)
        if not key:
            problems.append("The name is missing.")
        elif known and (not host or host == _host(known["printer_uri"])):
            added_as = known["name"]
        elif known:
            problems.append(f'The name is too similar to the printer "{known["name"]}", which has another address. '
                            "Add something like the room or floor.")
        elif key in names_in_file:
            problems.append(f"The name is too similar to the one in row {names_in_file[key]}. "
                            "Add something like the room or floor.")
        if key:
            names_in_file.setdefault(key, row["row"])

        if not added_as:
            if not address:
                warnings.append("There is no address, so computers can't add this printer yet.")
            elif not host:
                warnings.append("This doesn't look like a network address.")
            elif host in known_hosts:
                warnings.append(f"The address is the same as that of {known_hosts[host]}.")
        if host:
            known_hosts.setdefault(host, f"row {row['row']}")

        kind_text = row.pop("kind")
        row["kind"] = KINDS.get(kind_text.lower(), "office")
        if kind_text and kind_text.lower() not in KINDS:
            warnings.append(f'The type "{kind_text}" isn\'t known. Verify that "{KIND_LABELS["office"]}" is right.')

        driver_text = row.pop("driver")
        row["driver_id"], row["driver_model"] = _find_driver(driver_text, drivers)
        if driver_text and row["driver_id"] is None:
            warnings.append(f'The driver "{driver_text}" isn\'t on the Drivers page. You can assign one later.')
        reviewed.append({**row, "added_as": added_as, "problems": problems, "warnings": warnings})
    return reviewed


def _find_driver(text: str, drivers: list[dict]) -> tuple[int | None, str | None]:
    """The uploaded driver with this name, or the one whose package has a Windows
    driver with this name. Nothing if that could be more than one."""
    wanted = text.casefold()
    if not wanted:
        return None, None
    models = {d["id"]: next((m for m in d["windows_models"] if m.casefold() == wanted), None) for d in drivers}
    found = [d["id"] for d in drivers if d["name"].casefold() == wanted] or [i for i, model in models.items() if model]
    return (found[0], models[found[0]]) if len(found) == 1 else (None, None)


# ---------- Template ----------

TEMPLATE_COLUMNS = [
    ("Name", 28, "Required. Every printer needs its own name.", "Reception LaserJet"),
    ("Building", 20, "Optional", "Main office"),
    ("Floor", 10, "Optional", "2"),
    ("Room or area", 20, "Optional", "Room 204"),
    ("Address", 32, "The printer's IP address or network name. ipp:// and socket:// addresses work too.", "192.168.1.50"),
    ("Type", 34, "Choose from the list. Empty means office printer.", "Office printer"),
    ("Driver", 34, "Choose from the drivers on the server, or leave it empty and assign one later.", ""),
]


def template(driver_names: list[str]) -> bytes:
    """An Excel workbook to fill in, with choices for the type and the driver."""
    book = openpyxl.Workbook()
    sheet, help_sheet, choices = book.active, book.create_sheet("How to fill it in"), book.create_sheet("Choices")
    sheet.title = "Printers"

    def write(target, row, column, text):
        cell = target.cell(row, column, text)
        cell.data_type = "s"  # a driver's name that starts with = must not become a formula
        return cell

    def headings(target, texts):
        for column, text in enumerate(texts, start=1):
            cell = write(target, 1, column, text)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="0F766E")
        target.freeze_panes = "A2"

    headings(sheet, [column[0] for column in TEMPLATE_COLUMNS])
    headings(help_sheet, ["Column", "What to enter", "Example"])
    for i, (name, width, explanation, example) in enumerate(TEMPLATE_COLUMNS, start=1):
        dimension = sheet.column_dimensions[openpyxl.utils.get_column_letter(i)]
        dimension.width, dimension.number_format = width, "@"  # as text, so that room 007 stays 007
        for column, text in enumerate((name, explanation, example), start=1):
            write(help_sheet, i + 1, column, text)
    for letter, width in (("A", 16), ("B", 80), ("C", 24)):
        help_sheet.column_dimensions[letter].width = width

    headings(choices, ["Types", "Drivers"])
    for column, letter, options in ((1, "F", list(KIND_LABELS.values())), (2, "G", driver_names)):
        choices.column_dimensions["AB"[column - 1]].width = 40
        for row, option in enumerate(options, start=2):
            write(choices, row, column, option)
        if options:
            source = "AB"[column - 1]
            validation = DataValidation(type="list", formula1=f"Choices!${source}$2:${source}${len(options) + 1}", allow_blank=True)
            validation.add(f"{letter}2:{letter}{MAX_PRINTERS + 1}")
            sheet.add_data_validation(validation)

    out = io.BytesIO()
    book.save(out)
    return out.getvalue()

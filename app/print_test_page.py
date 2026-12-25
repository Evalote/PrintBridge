"""
Prints a test page, for the button on the Printers page.

The server has no printer drivers, so it asks the printer what it understands
and sends the page in that form: over IPP where the address allows it, and
otherwise to port 9100. Label printers get their own label language.

What a printer answers is untrusted: only known words from it are used, and
its own texts are never shown.
"""

import http.client
import io
import re
import socket
import struct
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

from . import printer_search
from . import printer_status
from .printer_search import ipp_attribute

TITLE = "PrintBridge test page"
CONNECT_TIMEOUT = 5
SEND_TIMEOUT = 20
# How long to wait for the printer to say that the page came out.
FINISH_SECONDS = 10
LETTER = (8.5, 11.0)
INCHES = {"in": 1, "mm": 1 / 25.4}

_busy: set[int] = set()
_busy_lock = threading.Lock()


class PrintError(Exception):
    """The message is for the admin."""


def send(printer: dict, sent_at: str) -> str:
    """Prints the page and returns what is known about it, for the admin.
    `printer` is a row of the printers table; `sent_at` is the time as text."""
    with _busy_lock:
        if printer["id"] in _busy:
            raise PrintError("A test page is already on its way to this printer.")
        _busy.add(printer["id"])
    try:
        return send_to(printer, sent_at)
    finally:
        with _busy_lock:
            _busy.discard(printer["id"])


def send_to(printer: dict, sent_at: str) -> str:
    address = (printer["printer_uri"] or "").strip()
    if not address:
        raise PrintError("This printer has no address. Edit it to add one.")
    if not printer_status.places_to_try(address):
        raise PrintError("The server can't print to this address. Use a form such as ipp://192.168.1.50/ipp/print "
                         "or socket://192.168.1.50:9100.")
    parts = urlsplit(address if "://" in address else f"//{address}")
    host, port, scheme = parts.hostname, parts.port, parts.scheme
    details = [("Printer", printer["name"]), ("Location", printer["location"]), ("Address", address), ("Sent", sent_at)]
    lines = [(label, printable(value)) for label, value in details if printable(value)]

    if printer["kind"] != "office":
        # Label printers understand their language only on port 9100, as in the agent.
        raw_port = port if port and scheme in ("", "socket") else printer_search.RAW_PORT
        send_raw(host, raw_port, LABEL_PAGES[printer["kind"]](lines))
        if printer["kind"] == "label":
            return ("Sent as plain text. Receipt printers print that, but many label printers don't. "
                    "If nothing comes out, print a test page from a computer that has the printer's driver.")
        return "Sent. The printer doesn't report back, so check that a label came out."

    if scheme in ("ipp", "ipps", "http", "https"):
        port = port or {"http": 80, "https": 443}.get(scheme, printer_search.IPP_PORT)
        paths = [parts.path] if parts.path.strip("/") else printer_search.IPP_PATHS
        found = find_ipp(host, port, paths, [True] if scheme in ("ipps", "https") else [False, True])
        if not found:
            raise PrintError("The printer didn't answer. Check that it's switched on and that its address is right.")
        return print_over_ipp(found, lines)
    usual_ipp = (host, printer_search.IPP_PORT, printer_search.IPP_PATHS, [False, True])
    if scheme != "socket" and port in (None, printer_search.IPP_PORT, 515):
        # Computers use IPP for a plain address too (full_address in the agent).
        if found := find_ipp(*usual_ipp):
            return print_over_ipp(found, lines)
        port = None
    port = port or printer_search.RAW_PORT
    if port != printer_search.RAW_PORT:
        # Other ports of this host may belong to something else, so there is nothing to ask.
        send_raw(host, port, text_page(lines))
        return SENT_AS_TEXT
    languages = languages_of(host)
    page = next((make for language, make in RAW_PAGES if language in languages), None)
    if page:
        send_raw(host, port, page(lines))
        return "Sent. The printer doesn't report back over this kind of address, so check that a page came out."
    if languages:
        # Such as inkjet printers that only know their own maker's language.
        if found := find_ipp(*usual_ipp):
            return print_over_ipp(found, lines)
        raise PrintError("This printer only understands its maker's driver, so the server can't print to it. "
                         "Print a test page from a computer that has the printer.")
    send_raw(host, port, text_page(lines))
    return SENT_AS_TEXT


SENT_AS_TEXT = ("Sent as plain text, because the printer didn't say what it understands. If nothing comes out, "
                "print a test page from a computer that has the printer.")


# ---------- Port 9100 ----------

def send_raw(host: str, port: int, data: bytes):
    try:
        connection = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
    except (socket.gaierror, UnicodeError):
        raise PrintError("The server can't find the name in this printer's address.")
    except OSError:
        raise PrintError(f"The printer didn't accept a connection on port {port}. It may be switched off or busy, "
                         "or this port may be turned off in its network settings.")
    with connection:
        try:
            connection.settimeout(SEND_TIMEOUT)
            connection.sendall(data)
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            raise PrintError("The connection broke while the page was being sent. Check the printer before you try again.")
        # Closing at once can make a slow printer lose the end of the page.
        connection.settimeout(2)
        try:
            connection.recv(1024)
        except OSError:
            pass


def languages_of(host: str) -> set[str]:
    """Which of our languages the printer says it knows. {"other"} if it only
    named others, and nothing if it didn't say."""
    commands = ""
    for ask in (printer_search.ask_snmp, printer_search.ask_ipp):
        device_id = (ask(host) or {}).get("device_id", "")
        if match := re.search(r"(?:^|;)\s*(?:CMD|COMMAND SET):([^;]*)", device_id, re.IGNORECASE):
            commands = match[1]
            break
    languages = set()
    for command in filter(None, (c.strip().upper() for c in commands.split(","))):
        # PCLXL and PCL3GUI are different languages that can't print text.
        if re.fullmatch(r"PCL ?(3|5\w?)?", command):
            languages.add("pcl")
        elif re.match(r"POSTSCRIPT|PS\b|BR-SCRIPT", command):
            languages.add("postscript")
        elif command.startswith("PDF"):
            languages.add("pdf")
        elif command not in ("PJL", "MLC", "D4"):  # these only carry other languages
            languages.add("other")
    return languages


# ---------- IPP ----------

QUESTIONS = ("document-format-supported", "media-ready", "media-default", "pwg-raster-document-type-supported",
             "pwg-raster-document-resolution-supported")
# The words are from RFC 8011 and PWG 5100.9.
PROBLEMS = {
    "media-empty": "it's out of paper", "media-needed": "it needs paper", "media-jam": "paper is jammed",
    "input-tray-missing": "a paper tray is missing", "cover-open": "a cover is open", "door-open": "a door is open",
    "interlock-open": "a door is open", "toner-empty": "it's out of toner", "marker-supply-empty": "it's out of ink or toner",
    "output-area-full": "the output tray is full", "output-tray-missing": "the output tray is missing",
    "paused": "it's paused", "shutdown": "it's shutting down",
}
REFUSALS = {
    0x0401: "The printer only accepts pages from people who sign in to it.",
    0x0402: "The printer only accepts pages from people who sign in to it.",
    0x0403: "The printer refused the page. Its settings may only allow certain computers.",
    0x0506: "The printer isn't accepting pages now. Look at its display.",
    0x0507: "The printer is busy. Try again in a moment.",
}


def ask(place, operation: int, more: bytes = b"", questions: tuple = (), data: bytes = b"", timeout: float | None = None):
    host, port, path, encrypted = place
    shown_host = f"[{host}]" if ":" in host else host
    request = printer_search.ipp_request(f"{'ipps' if encrypted else 'ipp'}://{shown_host}:{port}{path}",
                                         operation, more, questions)
    return printer_search.read_ipp(printer_search.post_ipp(host, path, encrypted, request + data, port, timeout))


def find_ipp(host: str, port: int, paths, encryption: list[bool]):
    """Where the printer answers and what it says it can print, or None."""
    deadline = time.monotonic() + 2 * printer_search.ANSWER_TIMEOUT
    for encrypted in encryption:
        for path in paths:
            if time.monotonic() > deadline:
                return None
            place = (host, port, path, encrypted)
            try:
                answer = ask(place, 0x000B, questions=QUESTIONS)
            except TimeoutError:
                return None
            except (OSError, http.client.HTTPException, ValueError):
                break  # this port may only accept encrypted connections
            if answer and answer[0] < 0x0100:
                return place, answer[1]
    return None


def print_over_ipp(found, lines) -> str:
    place, about = found
    formats = [f.lower() for f in about.get("document-format-supported", []) if isinstance(f, str)]
    chosen = next((f for f in IPP_PAGES if f in formats), None)
    if not chosen:
        raise PrintError("The printer doesn't accept any kind of page that the server can make. "
                         "Print a test page from a computer that has the printer.")
    document = IPP_PAGES[chosen](lines, about)
    more = (ipp_attribute(0x42, "requesting-user-name", "PrintBridge") + ipp_attribute(0x42, "job-name", TITLE)
            + ipp_attribute(0x49, "document-format", chosen))
    try:
        answer = ask(place, 0x0002, more, (), document, SEND_TIMEOUT)
        if not answer and not place[3]:
            # Some printers tell anyone about themselves, but only take pages
            # over an encrypted connection. Nothing was printed yet.
            place = (*place[:3], True)
            answer = ask(place, 0x0002, more, (), document, SEND_TIMEOUT)
    except (OSError, http.client.HTTPException, ValueError):
        # Never sent again by itself: it may have arrived.
        raise PrintError("The connection broke while the page was being sent. Check the printer before you try again.")
    if not answer:
        raise PrintError("The printer refused the page. Its settings may ask for a password or only allow certain computers.")
    status, job = answer
    if status >= 0x0100:
        raise PrintError(REFUSALS.get(status, f"The printer refused the page (IPP error {status:04x})."))
    job_id = next((v for v in job.get("job-id", []) if isinstance(v, int)), None)
    return follow(place, job_id)


def follow(place, job_id: int | None) -> str:
    """What becomes of the page."""
    accepted = "The printer accepted the page. Check that it came out."
    deadline = time.monotonic() + FINISH_SECONDS
    while job_id is not None and time.monotonic() < deadline:
        try:
            answer = ask(place, 0x0009, ipp_attribute(0x21, "job-id", job_id), ("job-state",))
            state = answer[1].get("job-state", [None])[0] if answer and answer[0] < 0x0100 else None
            if state == 9:
                return "The printer reports that the page is printed."
            if state in (7, 8):
                raise PrintError(f"The printer canceled the page{because(place)}.")
            if state is None:
                return accepted  # many forget a page as soon as it is done
            if state == 6 and (reason := because(place)):  # stopped
                raise PrintError(f"The printer has the page but can't print it{reason}.")
        except (OSError, http.client.HTTPException, ValueError):
            return accepted
        time.sleep(1)
    if job_id is not None and (reason := because(place)):
        raise PrintError(f"The printer has the page but hasn't printed it yet{reason}.")
    return accepted


def because(place) -> str:
    """Such as ": it's out of paper", or nothing if the printer gives no reason we know."""
    try:
        answer = ask(place, 0x000B, questions=("printer-state-reasons",))
    except (OSError, http.client.HTTPException, ValueError):
        return ""
    reasons = answer[1].get("printer-state-reasons", []) if answer else []
    # Warnings and reports, such as "media-empty-warning" for a second tray, don't stop it.
    known = [PROBLEMS.get(re.sub(r"-error$", "", str(r))) for r in reasons]
    return ": " + " and ".join(dict.fromkeys(k for k in known if k)) if any(known) else ""


# ---------- The page for office printers ----------

# Letters that aren't a plain letter with an accent.
SPELLED_OUT = str.maketrans({"ß": "ss", "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
                             "–": "-", "—": "-", "‘": "'", "’": "'", "“": '"', "”": '"'})


def printable(text: str | None) -> str:
    """On one line and without accents: neither Pillow's font nor every printer
    has other letters. What can't be written that way becomes a question mark."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text or "").split())[:200]
    plain = (unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode() or
             ("" if unicodedata.combining(c) else "?") for c in text.translate(SPELLED_OUT))
    return "".join(plain)


def paper_size(about: dict) -> tuple[float, float]:
    """In inches. The names end in the size: na_letter_8.5x11in, iso_a4_210x297mm."""
    for name in [*about.get("media-default", []), *about.get("media-ready", [])]:
        if match := re.search(r"_(\d{1,4}(?:\.\d{1,4})?)x(\d{1,4}(?:\.\d{1,4})?)(in|mm)$", str(name)):
            width, height = (float(v) * INCHES[match[3]] for v in match.groups()[:2])
            if 2 <= width <= 14 and 2 <= height <= 20:
                return width, height
    return LETTER


def draw(lines, size: tuple[float, float], dpi: int = 300) -> Image.Image:
    """The page as a picture, with things that show common print problems."""
    width, height = round(size[0] * dpi), round(size[1] * dpi)
    image = Image.new("RGB", (width, height), "white")
    pen = ImageDraw.Draw(image)
    unit = min(width, height) / 85  # 0.1 inch on Letter paper
    margin = 6 * unit

    def font(units):
        return ImageFont.load_default(units * unit)

    def shortened(text, chosen, room):
        while pen.textlength(text, chosen) > room:
            text = text[:-2].rstrip("\u2026 ") + "\u2026"
        return text

    # Missing edges mean that the paper size is wrong.
    pen.rectangle((margin / 2, margin / 2, width - margin / 2, height - margin / 2), outline="black", width=round(unit / 4))
    y = margin + 2 * unit
    pen.text((margin, y), TITLE, "black", font(4))
    y += 6 * unit
    pen.text((margin, y), "If you can read this, the PrintBridge server can print to this printer.", "black", font(1.7))
    y += 5 * unit
    for label, value in lines:
        pen.text((margin, y), label, "black", font(1.7))
        room = width - 2 * margin - 11 * unit
        pen.text((margin + 11 * unit, y), shortened(value, font(1.7), room), "black", font(1.7))
        y += 3 * unit
    y += 2 * unit

    room = width - 2 * margin
    pen.text((margin, y), "Colors (shades of gray on a black-and-white printer)", "black", font(1.4))
    y += 2.5 * unit
    colors = ("#00aeef", "#ec008c", "#ffde00", "#000000")
    for i, color in enumerate(colors):
        pen.rectangle((margin + i * room / 4, y, margin + (i + 0.94) * room / 4, y + 6 * unit), fill=color)
    y += 8 * unit
    pen.text((margin, y), "From white to black", "black", font(1.4))
    y += 2.5 * unit
    for i in range(11):
        shade = 255 - round(i * 25.5)
        pen.rectangle((margin + i * room / 11, y, margin + (i + 1) * room / 11, y + 4 * unit), fill=(shade,) * 3)
    pen.rectangle((margin, y, margin + room, y + 4 * unit), outline="black", width=round(unit / 10) or 1)
    y += 6 * unit
    pen.text((margin, y), "Thin lines", "black", font(1.4))
    y += 2.5 * unit
    for thickness in (1, 2, 3, 5, 8):
        pen.rectangle((margin, y, margin + room, y + thickness - 1), fill="black")
        y += thickness + unit
    return image


def pdf_page(lines, about: dict | None = None) -> bytes:
    return save(draw(lines, paper_size(about or {})), "PDF")


def jpeg_page(lines, about: dict) -> bytes:
    return save(draw(lines, paper_size(about)), "JPEG")


def save(image: Image.Image, form: str) -> bytes:
    out = io.BytesIO()
    image.save(out, form, resolution=300.0, dpi=(300, 300), quality=90)
    return out.getvalue()


def pwg_page(lines, about: dict) -> bytes:
    """PWG Raster (PWG 5102.4), which every IPP Everywhere printer knows."""
    size = paper_size(about)
    resolutions = [struct.unpack(">iiB", r) for r in about.get("pwg-raster-document-resolution-supported", [])
                   if isinstance(r, bytes) and len(r) == 9]
    usable = [x for x, y, unit in resolutions if x == y and unit == 3 and 100 <= x <= 1200]
    dpi = min(usable, key=lambda x: abs(x - 300), default=300)
    types = about.get("pwg-raster-document-type-supported", [])
    color = "srgb_8" in types or "sgray_8" not in types
    image = draw(lines, size, dpi)
    if not color:
        image = image.convert("L")
    pixel = 3 if color else 1
    points = [round(v * 72) for v in size]

    header = bytearray(1796)
    header[:9] = b"PwgRaster"
    for offset, *numbers in (
            (276, dpi, dpi), (340, 1), (352, *points), (372, image.width, image.height),
            (384, 8, 8 * pixel, pixel * image.width, 0, 19 if color else 18),
            (420, pixel),
            (452, 1, 1, 1)):  # the number of pages, and not mirrored
        struct.pack_into(f">{len(numbers)}I", header, offset, *numbers)

    out, data, row_size = [b"RaS2", bytes(header)], image.tobytes(), pixel * image.width
    rows = [data[i:i + row_size] for i in range(0, len(data), row_size)]
    i = 0
    while i < len(rows):
        same = 1
        while same < 256 and i + same < len(rows) and rows[i + same] == rows[i]:
            same += 1
        out += [bytes([same - 1]), pack_row(rows[i], pixel)]
        i += same
    return b"".join(out)


def pack_row(row: bytes, pixel: int) -> bytes:
    """Repeated pixels become a count and one pixel; others are listed."""
    out, pixels = bytearray(), [row[i:i + pixel] for i in range(0, len(row), pixel)]
    i = 0
    while i < len(pixels):
        end = i + 1
        while end < len(pixels) and end - i < 128 and pixels[end] == pixels[i]:
            end += 1
        if end - i > 1 or end == len(pixels):
            out += bytes([end - i - 1]) + pixels[i]
        else:
            while end < len(pixels) and end - i < 128 and pixels[end] != pixels[end - 1]:
                end += 1
            if end - i == 1:
                out += bytes([0]) + pixels[i]
            else:
                out += bytes([257 - (end - i)]) + b"".join(pixels[i:end])
        i = end
    return bytes(out)


def text_page(lines, about: dict | None = None) -> bytes:
    rows = [TITLE, "", "If you can read this, the PrintBridge server", "can print to this printer.", ""]
    for label, value in lines:
        # Older printers cut off long lines instead of starting a new one.
        rows += [f"{label + ':':<10}{value[i:i + 60]}" if i == 0 else f"{'':<10}{value[i:i + 60]}"
                 for i in range(0, len(value), 60)]
    return ("\r\n".join(["", "", *(f"     {row}".rstrip() for row in rows)]) + "\r\n\f").encode()


def pcl_page(lines, about: dict | None = None) -> bytes:
    # Reset, the page, and reset again.
    return b"\x1b%-12345X@PJL ENTER LANGUAGE=PCL\r\n\x1bE" + text_page(lines) + b"\x1bE\x1b%-12345X"


def postscript_page(lines, about: dict | None = None) -> bytes:
    def quoted(text):
        return "(" + re.sub(r"([()\\])", r"\\\1", text) + ")"
    rows = [(24, TITLE), (12, "If you can read this, the PrintBridge server can print to this printer."),
            *((12, f"{label}: {value}") for label, value in lines)]
    out = ["%!PS-Adobe-3.0",
           "/font { /Helvetica findfont exch scalefont setfont } def"]
    y = 700
    for size, text in rows:
        out += [f"{size} font 54 {y} moveto {quoted(text)} show"]
        y -= 2 * size
    return ("\n".join([*out, "showpage", ""])).encode()


# In order of preference: the first that the printer knows is used.
IPP_PAGES = {"application/pdf": pdf_page, "image/pwg-raster": pwg_page, "image/jpeg": jpeg_page,
             "application/postscript": postscript_page, "application/vnd.hp-pcl": pcl_page, "text/plain": text_page}
RAW_PAGES = (("pcl", pcl_page), ("postscript", postscript_page), ("pdf", pdf_page))


# ---------- Label and receipt printers ----------
# The size of the labels isn't known, so the text is small and starts in the
# top left corner. Nothing here changes the printer's settings.

def label_rows(lines) -> list[str]:
    return [TITLE, *(value[:40] for label, value in lines if label != "Location")]


def zpl_label(lines) -> bytes:
    def quoted(text):  # ^ and ~ start commands, so they are sent as numbers
        return "".join(f"_{ord(c):02X}" if c in "^~_\\" else c for c in text)
    fields = "".join(f"^FO20,{20 + 30 * i}^A0N,24,24^FH_^FD{quoted(row)}^FS\n" for i, row in enumerate(label_rows(lines)))
    return f"^XA\n{fields}^PQ1^XZ\n".encode()


def epl_label(lines) -> bytes:
    def quoted(text):
        return '"' + re.sub(r'(["\\])', r"\\\1", text) + '"'
    fields = "".join(f"A20,{20 + 26 * i},0,2,1,1,N,{quoted(row)}\n" for i, row in enumerate(label_rows(lines)))
    return f"\nN\n{fields}P1\n".encode()


def cpcl_label(lines) -> bytes:
    rows = label_rows(lines)
    fields = "".join(f"TEXT 7 0 20 {20 + 30 * i} {row}\r\n" for i, row in enumerate(rows))
    return f"! 0 200 200 {40 + 30 * len(rows)} 1\r\n{fields}FORM\r\nPRINT\r\n".encode()


def receipt(lines) -> bytes:
    # The empty lines move the text past the cutter.
    return ("\r\n".join(label_rows(lines)) + "\r\n" * 7).encode()


LABEL_PAGES = {"zpl": zpl_label, "epl": epl_label, "cpcl": cpcl_label, "label": receipt}

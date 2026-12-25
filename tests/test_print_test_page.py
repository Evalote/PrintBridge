"""The test page button, against stand-in printers on this computer."""
import http.server
import io
import re
import socket
import struct
import threading

import pytest
from PIL import Image

from test_admin_ui import HTML_BREAKOUT, browser_page  # noqa: F401 - a fixture


def attribute(tag, name, *values):
    out = b""
    for i, value in enumerate(values):
        key = b"" if i else name.encode()
        value = struct.pack(">i", value) if isinstance(value, int) else value if isinstance(value, bytes) else value.encode()
        out += struct.pack(">BH", tag, len(key)) + key + struct.pack(">H", len(value)) + value
    return out


class IppPrinter:
    """Speaks enough IPP to take a page. Tests change its fields."""

    def __init__(self):
        self.formats = ["image/urf", "application/pdf"]
        self.media = "na_letter_8.5x11in"
        self.raster_types = ["sgray_8"]
        self.reasons = ["none"]
        self.device_id = ""
        self.print_status = 0
        self.job_states = [5, 9]
        self.pages = []
        printer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                answer = printer.answer(body) if self.path == "/ipp/print" else None
                self.send_response(200 if answer else 404)
                self.end_headers()
                self.wfile.write(answer or b"")

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.uri = f"ipp://127.0.0.1:{self.port}/ipp/print"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, body):
        operation, = struct.unpack_from(">H", body, 2)
        status, group = 0, b""
        if operation == 0x000B:
            group = (attribute(0x49, "document-format-supported", *self.formats)
                     + attribute(0x44, "media-default", self.media)
                     + attribute(0x44, "pwg-raster-document-type-supported", *self.raster_types)
                     + attribute(0x32, "pwg-raster-document-resolution-supported",
                                 struct.pack(">iiB", 600, 600, 3), struct.pack(">iiB", 200, 200, 3))
                     + attribute(0x41, "printer-device-id", self.device_id)
                     + attribute(0x44, "printer-state-reasons", *self.reasons))
        elif operation == 0x0002:
            status = self.print_status
            if status < 0x0100:
                self.pages.append(body)
                group = attribute(0x21, "job-id", 7)
        elif operation == 0x0009:
            state = self.job_states.pop(0) if len(self.job_states) > 1 else self.job_states[0]
            group = attribute(0x23, "job-state", state)
        return struct.pack(">BBHIB", 2, 0, status, 1, 0x04) + group + b"\x03"

    def document(self):
        [page] = self.pages
        # The document starts after the end of the attributes.
        kind = re.search(rb"document-format..(application/pdf|image/pwg-raster|image/jpeg)\x03", page, re.DOTALL)
        return kind[1].decode(), page[kind.end():]


@pytest.fixture
def ipp(client, monkeypatch):
    printer = IppPrinter()
    monkeypatch.setattr(client.main.print_test_page, "FINISH_SECONDS", 1.5)
    yield printer
    printer.server.shutdown()
    printer.server.server_close()


class RawPrinter:
    def __init__(self):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.uri = f"socket://127.0.0.1:{self.port}"
        self.received = []
        self.arrived = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                data = b"".join(iter(lambda: connection.recv(65536), b""))
            if data:
                self.received.append(data)
                self.arrived.set()

    def page(self):
        assert self.arrived.wait(5)
        [data] = self.received
        return data


@pytest.fixture
def raw():
    printer = RawPrinter()
    yield printer
    try:
        printer.server.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # the test closed it
    printer.server.close()


@pytest.fixture
def usual_ports(client, monkeypatch, raw):
    """Makes the stand-in's port the usual one for port 9100."""
    search = client.main.printer_search
    monkeypatch.setattr(search, "RAW_PORT", raw.port)
    monkeypatch.setattr(search, "IPP_PORT", 1)
    monkeypatch.setattr(search, "ask_snmp", lambda host: None)
    return search


def add(client, address, kind="office", name="Front desk", location="Floor 2"):
    return client.post("/api/printers", json={"name": name, "location": location, "printer_uri": address, "kind": kind}).json()["id"]


def test_page(client, address, **printer):
    return client.post(f"/api/printers/{add(client, address, **printer)}/test-page")


test_page.__test__ = False


def test_pdf_over_ipp(client, ipp):
    ipp.media = "iso_a4_210x297mm"
    r = test_page(client, ipp.uri)
    assert r.status_code == 200 and r.json()["message"] == "The printer reports that the page is printed."
    kind, data = ipp.document()
    assert kind == "application/pdf" and data.startswith(b"%PDF")
    width, height = map(float, re.search(rb"/MediaBox \[ 0 0 ([\d.]+) ([\d.]+)", data).groups())
    assert (round(width), round(height)) == (595, 842)


def unpack_pwg(data):
    assert data[:4] == b"RaS2"
    header = data[4:1800]
    width, height = struct.unpack_from(">II", header, 372)
    bits, row_size = struct.unpack_from(">II", header, 388)
    pixel, position, rows = bits // 8, 1800, []
    while len(rows) < height:
        repeat, row = data[position] + 1, b""
        position += 1
        while len(row) < row_size:
            count = data[position]
            position += 1
            assert count != 128
            if count < 128:
                row += data[position:position + pixel] * (count + 1)
                position += pixel
            else:
                row += data[position:position + pixel * (257 - count)]
                position += pixel * (257 - count)
        assert len(row) == row_size
        rows += [row] * repeat
    assert len(rows) == height and position == len(data)
    return Image.frombytes("RGB" if pixel == 3 else "L", (width, height), b"".join(rows))


@pytest.mark.parametrize("types, mode", [(["black_1", "sgray_8"], "L"), (["sgray_8", "srgb_8"], "RGB")])
def test_pwg_raster(client, ipp, types, mode):
    ipp.formats, ipp.raster_types = ["image/jpeg", "image/pwg-raster"], types
    assert test_page(client, ipp.uri).status_code == 200
    kind, data = ipp.document()
    image = unpack_pwg(data)
    assert kind == "image/pwg-raster" and image.size == (1700, 2200) and image.mode == mode  # 200 dpi
    module = client.main.print_test_page
    drawn = module.draw([], (3, 4), 100).convert(mode)
    about = {"media-default": ["custom_x_3x4in"], "pwg-raster-document-type-supported": types,
             "pwg-raster-document-resolution-supported": [struct.pack(">iiB", 100, 100, 3)]}
    assert unpack_pwg(module.pwg_page([], about)).tobytes() == drawn.tobytes()


def test_jpeg_for_printers_with_nothing_better(client, ipp):
    ipp.formats, ipp.media = ["image/jpeg", "image/urf"], "unknown"
    assert test_page(client, ipp.uri).status_code == 200
    kind, data = ipp.document()
    assert kind == "image/jpeg" and Image.open(io.BytesIO(data)).size == (2550, 3300)


@pytest.mark.parametrize("change, message", [
    ({"formats": ["image/urf"]}, "doesn't accept any kind of page"),
    ({"print_status": 0x0506}, "isn't accepting pages"),
    ({"print_status": 0x0500}, "IPP error 0500"),
    ({"job_states": [8]}, "canceled the page"),
    ({"job_states": [6], "reasons": ["media-empty-error", "<b>"]}, "can't print it: it's out of paper."),
    ({"job_states": [5], "reasons": ["cover-open", "toner-low-warning"]}, "hasn't printed it yet: a cover is open."),
])
def test_problems_the_printer_reports(client, ipp, change, message):
    for field, value in change.items():
        setattr(ipp, field, value)
    r = test_page(client, ipp.uri)
    assert r.status_code == 409 and message in r.json()["detail"], r.text


def test_page_that_takes_long(client, ipp):
    ipp.job_states, ipp.reasons = [5], ["media-empty-warning"]  # another tray
    assert test_page(client, ipp.uri).json()["message"] == "The printer accepted the page. Check that it came out."


def test_unusable_addresses(client, usual_ports, raw):
    raw.server.shutdown(socket.SHUT_RDWR)  # close() alone leaves it open while its thread waits
    raw.server.close()
    for address, message in (("", "no address"), ("usb://Zebra/ZD420", "can't print to this address"),
                             ("socket://127.0.0.1:1", "connection on port 1."), ("ipp://127.0.0.1:1/ipp/print", "didn't answer"),
                             ("127.0.0.1", "didn't accept a connection")):
        r = test_page(client, address, name=f"P {address}")
        assert r.status_code == 409 and message in r.json()["detail"], (address, r.text)
    assert client.post("/api/printers/999/test-page").status_code == 404


@pytest.mark.parametrize("kind, start, name", [
    ("zpl", b"^XA\n", rb"^FDA_5EXZ_7E x^FS"),
    ("epl", b"\nN\n", rb',N,"A^XZ~ x"'),
    ("cpcl", b"! 0 200 200 ", b" A^XZ~ x\r\n"),
    ("label", b"PrintBridge test page\r\n", b"A^XZ~ x\r\n"),
])
def test_label_languages(client, usual_ports, raw, kind, start, name):
    """In the printer's own language, on port 9100 whatever the address says.
    A name must not be able to add commands."""
    assert test_page(client, "ipp://127.0.0.1/ipp/print", kind=kind, name="A^XZ~\r\nx").status_code == 200
    data = raw.page()
    assert data.startswith(start) and name in data


def test_quotes_in_epl(client, raw):
    test_page(client, raw.uri, kind="epl", name='x"\\')
    assert rb'"x\"\\"' in raw.page()


@pytest.mark.parametrize("commands, start", [
    ("PJL,PCLXL,PCL,POSTSCRIPT", b"\x1b%-12345X@PJL ENTER LANGUAGE=PCL"), ("PCLXL,PostScript Emulation", b"%!PS"),
    ("PJL,PDF,PCL3GUI", b"%PDF"), ("PJL", b"\r\n\r\n     PrintBridge test page"), ("", b"\r\n\r\n     PrintBridge test page")])
def test_raw_office_printers(client, usual_ports, raw, monkeypatch, commands, start):
    monkeypatch.setattr(usual_ports, "ask_snmp", lambda host: {"device_id": f"MFG:Acme;CMD:{commands};MDL:9;"})
    r = test_page(client, "socket://127.0.0.1", name="Büro (東)")
    assert r.status_code == 200 and ("plain text" in r.json()["message"]) == (start[:1] == b"\r")
    data = raw.page()
    assert data.startswith(start)
    assert start == b"%PDF" or (rb"Buro \(?\)" if start == b"%!PS" else b"Buro (?)") in data


def test_printer_with_only_its_makers_language(client, usual_ports, raw, ipp, monkeypatch):
    """Such as Epson's ESC/P-R. Text on port 9100 would come out as nothing, or as pages of nonsense."""
    monkeypatch.setattr(usual_ports, "ask_snmp", lambda host: {"device_id": "MFG:EPSON;CMD:ESCPL2,BDC,D4,ESCPR7;"})
    r = test_page(client, "socket://127.0.0.1")
    assert r.status_code == 409 and "maker's driver" in r.json()["detail"]
    monkeypatch.setattr(usual_ports, "IPP_PORT", ipp.port)
    assert test_page(client, "socket://127.0.0.1", name="Second").status_code == 200
    assert ipp.pages and not raw.received


def test_plain_address_uses_ipp_first(client, usual_ports, raw, ipp, monkeypatch):
    monkeypatch.setattr(usual_ports, "IPP_PORT", ipp.port)
    assert test_page(client, "127.0.0.1").status_code == 200
    assert ipp.pages and not raw.received
    assert test_page(client, f"127.0.0.1:{raw.port}", name="Second").status_code == 200
    assert raw.page()


def test_one_page_at_a_time_and_only_for_admins(secured, raw):
    admin, user_client = secured
    pid = add(admin, raw.uri)
    assert user_client().post(f"/api/printers/{pid}/test-page").status_code == 403
    busy = admin.main.print_test_page._busy
    busy.add(pid)
    assert "already on its way" in admin.post(f"/api/printers/{pid}/test-page").json()["detail"]
    busy.clear()
    assert not raw.received
    assert admin.post(f"/api/printers/{pid}/test-page").status_code == 200
    assert not busy and raw.page()


def test_button_in_the_console(client, live_url, browser_page, ipp, raw):  # noqa: F811
    ipp.job_states, ipp.reasons = [6], ["media-empty"]
    add(client, ipp.uri, name="Empty")
    add(client, raw.uri, name=HTML_BREAKOUT, kind="zpl")
    add(client, "", name="No address")
    page = browser_page
    page.goto(f"{live_url}/#printers")
    rows = page.locator("#printers-table tbody tr")
    rows.nth(0).get_by_text("Print test page").click()
    rows.nth(0).get_by_text("out of paper").wait_for()
    rows.nth(1).get_by_text("Print test page").click()
    rows.nth(1).get_by_text("check that a label came out").wait_for()
    assert raw.page().startswith(b"^XA")
    assert rows.nth(2).get_by_text("Print test page").count() == 0
    # The result stays while the page refreshes itself.
    page.evaluate("refreshAll({ auto: true })")
    assert rows.nth(0).get_by_text("out of paper").count() == 1

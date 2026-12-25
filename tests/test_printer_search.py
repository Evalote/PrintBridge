"""The search for network printers, against stand-ins on this computer. They
listen on free ports, because the real ones may be in use here."""
import http.server
import socket
import struct
import threading

import pytest

from test_admin_ui import HTML_BREAKOUT, JS_BREAKOUT, browser_page  # noqa: F401 - a fixture


def ipp_answer(status=0, **attributes):
    out = struct.pack(">BBHIB", 2, 0, status, 1, 0x04)
    for name, value in attributes.items():
        name, value = name.replace("_", "-").encode(), value.encode()
        out += struct.pack(">BH", 0x41, len(name)) + name + struct.pack(">H", len(value)) + value
    return out + b"\x03"


@pytest.fixture
def network(client, monkeypatch):
    """Stand-in printers on 127.0.0.1. Nothing listens until a test asks for it."""
    search = client.main.printer_search
    stops, received = [], []

    def closed_port():
        with socket.create_server(("127.0.0.1", 0)) as s:
            return s.getsockname()[1]
    for name in ("RAW_PORT", "IPP_PORT", "SNMP_PORT"):
        monkeypatch.setattr(search, name, closed_port())
    monkeypatch.setattr(search, "SNMP_TIMEOUT", 0.2)

    class Network:
        def raw(self):
            server = socket.create_server(("127.0.0.1", 0))
            monkeypatch.setattr(search, "RAW_PORT", server.getsockname()[1])
            stops.append(server.close)
            return server

        def ipp(self, answer, path="/ipp/print"):
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    received.append(self.rfile.read(int(self.headers["Content-Length"])))
                    self.send_response(200 if self.path == path else 404)
                    self.end_headers()
                    if self.path == path:
                        self.wfile.write(answer)

                def log_message(self, *args):
                    pass
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            monkeypatch.setattr(search, "IPP_PORT", server.server_address[1])
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stops.append(lambda: (server.shutdown(), server.server_close()))
            return received

        def snmp(self, answers):
            server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            server.bind(("127.0.0.1", 0))
            monkeypatch.setattr(search, "SNMP_PORT", server.getsockname()[1])

            def serve():
                while True:
                    try:
                        question, sender = server.recvfrom(4096)
                    except OSError:
                        return
                    if not question:
                        return
                    server.sendto(snmp_answer(search, question, answers), sender)
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()

            def stop():
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.sendto(b"", server.getsockname())
                thread.join(5)
                server.close()
            stops.append(stop)

    yield Network()
    for stop in stops:
        stop()


def snmp_answer(search, question, answers):
    """Like a printer with SNMP version 1: "no such name" for what it doesn't know."""
    ber = search.ber
    number = next(n for n in range(1, 20) if any(search.snmp_request(n, oid) == question for oid in search.SNMP_QUESTIONS))
    oid = next(o for o in search.SNMP_QUESTIONS if search.snmp_request(number, o) == question)
    value = answers.get(oid)
    content = b"\x05\x00" if value is None else ber(6, value) if isinstance(value, bytes) else ber(4, value.encode())
    error = b"\x02\x01\x02\x02\x01\x01" if value is None else b"\x02\x01\x00\x02\x01\x00"
    variables = ber(0x30, ber(0x30, ber(6, search.encode_oid(oid)) + content))
    return ber(0x30, b"\x02\x01\x00" + ber(4, b"public") + ber(0xA2, ber(2, bytes([number])) + error + variables))


def find(client, networks="127.0.0.1"):
    r = client.post("/api/printers/search", json={"networks": networks})
    assert r.status_code == 200, r.text
    return r.json()


def test_finds_a_modern_printer(client, network):
    port = client.main.printer_search
    network.raw()
    questions = network.ipp(ipp_answer(
        printer_make_and_model="HP LaserJet M404dn", printer_dns_sd_name="Reception [1A2B3C]", printer_location="Floor 2"))
    answer = find(client)
    [p] = answer["printers"]
    assert (p["name"], p["model"], p["location"], p["kind"]) == ("Reception", "HP LaserJet M404dn", "Floor 2", "office")
    assert p["printer_uri"] == f"ipp://127.0.0.1:{port.IPP_PORT}/ipp/print"
    assert p["identified"] and p["raw_port_open"] and p["added_as"] is None
    assert questions[0][2:4] == b"\x00\x0b"  # it only asked for the printer's details
    assert client.get("/api/printers").json() == []  # searching adds nothing


def test_older_ipp_path_and_a_closed_raw_port(client, network):
    network.ipp(ipp_answer(printer_make_and_model="Old Jet"), path="/ipp/port1")
    [p] = find(client)["printers"]
    assert p["printer_uri"].endswith("/ipp/port1") and p["name"] == "Old Jet"
    assert not p["raw_port_open"]


def test_a_computer_that_shares_printers_is_not_a_printer(client, network):
    network.ipp(ipp_answer(status=0x0406))  # what CUPS answers: not found
    assert find(client)["printers"] == []


def test_nothing_is_sent_to_the_raw_port(client, network):
    """A printer would print it."""
    server = network.raw()
    [p] = find(client)["printers"]
    assert not p["identified"] and p["name"] == "Printer 127.0.0.1"
    connection, _ = server.accept()
    with connection:
        assert connection.recv(10) == b""
    server.settimeout(0.2)
    with pytest.raises(TimeoutError):
        server.accept()


def test_label_printer_over_snmp(client, network):
    search = client.main.printer_search
    network.raw()
    network.ipp(ipp_answer(printer_make_and_model="Zebra ZT411"))
    network.snmp({search.ZEBRA_MODEL: "ZTC ZT411-300dpi ZPL", search.LOCATION: "Warehouse"})
    [p] = find(client)["printers"]
    # Not ipp://, because label printers print only what arrives on the raw port.
    assert p["printer_uri"] == f"socket://127.0.0.1:{search.RAW_PORT}"
    assert (p["kind"], p["location"], p["identified"]) == ("zpl", "Warehouse", True)


def test_older_office_printer_over_snmp(client, network):
    search = client.main.printer_search
    network.raw()
    network.snmp({search.DEVICE_TYPE: search.encode_oid(search.IS_PRINTER), search.DESCRIPTION: "Kyocera FS-2020D"})
    [p] = find(client)["printers"]
    assert (p["name"], p["kind"], p["identified"]) == ("Kyocera FS-2020D", "office", True)


def test_a_server_with_snmp_is_not_identified_as_a_printer(client, network):
    """Prometheus, for example, uses port 9100 on servers."""
    search = client.main.printer_search
    network.raw()
    network.snmp({search.DESCRIPTION: "GenuineIntel CPU", search.LOCATION: "Rack 3"})
    [p] = find(client)["printers"]
    assert not p["identified"] and p["model"] == ""


def test_known_printers_and_names(client, network):
    network.ipp(ipp_answer(printer_make_and_model="Acme 9"))
    printer = client.post("/api/printers", json={"name": "Acme-9", "printer_uri": "ipp://192.0.2.9/ipp/print"}).json()
    [p] = find(client)["printers"]
    # Computers couldn't tell "Acme-9" and "Acme 9" apart.
    assert p["name"] == "Acme 9 (127.0.0.1)" and p["added_as"] is None
    client.patch(f"/api/printers/{printer['id']}", json={"printer_uri": "socket://localhost:9100"})
    assert find(client)["printers"][0]["added_as"] == "Acme-9"


@pytest.mark.parametrize("answer", [b"", b"\x02", b"\x02\x00\x00\x00\x00\x00\x00\x01\x04\x41\xff\xff", b"<html>", b"\x02\x00\x00\x00" + b"\x41" * 400])
def test_broken_answers(client, network, answer):
    network.raw()
    network.ipp(answer)
    [p] = find(client)["printers"]
    assert not p["identified"]
    for wrong in (answer, b"\x30\x84\xff\xff\xff\xff", b"\x30\x03\x02\x01"):
        with pytest.raises((IndexError, ValueError)):
            client.main.printer_search.parse_snmp(wrong)


def test_a_device_that_answers_forever_is_cut_off(client, network, monkeypatch):
    search = client.main.printer_search
    monkeypatch.setattr(search, "ANSWER_TIMEOUT", 0.5)
    stop = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(search, "IPP_PORT", server.getsockname()[1])

        def drip():
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection:
                    try:
                        connection.sendall(b"HTTP/1.0 200 OK\r\n")
                        while not stop.wait(0.1):
                            connection.sendall(b"x")
                    except OSError:
                        pass
        threading.Thread(target=drip, daemon=True).start()
        done = []
        thread = threading.Thread(target=lambda: done.append(search.ask_ipp("127.0.0.1")), daemon=True)
        thread.start()
        thread.join(8)
        stop.set()
        assert done == [None]


def test_networks(client):
    parse = client.main.printer_search.parse_networks
    assert len(parse("192.168.1.0/24")) == 254
    assert parse("192.168.1.77/30") == ["192.168.1.77", "192.168.1.78"]
    assert parse("10.0.0.5, 10.0.1.20-22;10.0.0.5") == ["10.0.0.5", "10.0.1.20", "10.0.1.21", "10.0.1.22"]
    assert parse("10.0.0.255 - 10.0.1.1") == ["10.0.0.255", "10.0.1.0", "10.0.1.1"]
    for wrong, reason in (("", "Enter"), ("office", "isn't a network"), ("10.0.0.9-3", "isn't a network"),
                          ("10.0.0.0/8", "too large"), ("0.0.0.0/0", "too large"), ("10.0.0.0/22 10.1.0.0/22", "at most"),
                          ("8.8.8.8", "on the internet"), ("::1", "isn't a network")):
        r = client.post("/api/printers/search", json={"networks": wrong})
        assert r.status_code == 422 and reason in r.json()["detail"], wrong


def test_suggested_networks(client, monkeypatch):
    search = client.main.printer_search
    monkeypatch.setattr(search, "own_address", lambda: "172.17.0.2")
    monkeypatch.setattr(search, "in_container", lambda: True)
    # In Docker, the server's own network and its gateway hold no printers.
    assert search.suggest_networks(["192.168.7.10", "172.17.0.1", "print.lan", "8.8.8.8", "127.0.0.1", None]) == "192.168.7.0/24"
    monkeypatch.setattr(search, "in_container", lambda: False)
    assert search.suggest_networks(["10.0.5.1"]) == "10.0.5.0/24, 172.17.0.0/24"

    client.post("/api/printers", json={"name": "P", "printer_uri": "ipp://192.168.50.3/ipp/print"})
    r = client.get("/api/printers/search", headers={"Host": "192.168.1.10:8000"})
    assert r.json()["networks"] == "192.168.1.0/24, 192.168.50.0/24, 172.17.0.0/24"


def test_one_search_at_a_time_and_only_for_admins(secured):
    admin, user_client = secured
    user = user_client()
    assert user.get("/api/printers/search").status_code == 403
    assert user.post("/api/printers/search", json={"networks": "127.0.0.1"}).status_code == 403
    lock = admin.main.printer_search._one_search_at_a_time
    with lock:
        r = admin.post("/api/printers/search", json={"networks": "127.0.0.1"})
        assert r.status_code == 422 and "already running" in r.json()["detail"]
    assert not lock.locked()


@pytest.mark.parametrize("name", [JS_BREAKOUT, HTML_BREAKOUT, '">' + HTML_BREAKOUT])
def test_find_and_add_in_the_console(client, network, live_url, browser_page, name):  # noqa: F811
    network.ipp(ipp_answer(printer_make_and_model=name, printer_location=name))
    page = browser_page
    page.goto(f"{live_url}/#printers")
    page.click("#page-printers >> text=Find printers >> nth=0")
    page.fill("#find-networks", "nonsense")
    page.click("#find-button")
    page.wait_for_selector("#find-error >> text=isn't a network")

    page.fill("#find-networks", "127.0.0.1")
    page.click("#find-button")
    field = page.locator("#found-table [data-field=name]")
    assert field.input_value() == name
    assert page.locator("#found-table >> text=Port 9100 is closed").count() == 1
    client.post("/api/printers", json={"name": "Lobby"})
    field.fill("Lobby")
    page.click("#find-add")
    page.wait_for_selector("#found-table >> text=too similar")  # and what was typed is still there
    assert field.input_value() == "Lobby"
    field.fill(name)
    page.fill("#find-building", "Annex")
    page.fill("#find-floor", "2")
    page.click("#find-add")
    page.wait_for_selector("#found-table .badge >> text=Added")
    page.wait_for_timeout(200)  # an <img onerror> fires a moment later
    assert page.evaluate("window.pwned") is None
    assert [p["name"] for p in client.get("/api/printers").json()] == ["Lobby", name]
    added = client.get("/api/printers").json()[1]
    assert not page.is_visible("#find-building")  # nothing is left to add
    assert (added["building"], added["floor"], added["location"]) == ("Annex", "Floor 2", name)


def test_from_the_setup_guide_and_back(client, network, live_url, browser_page):  # noqa: F811
    network.ipp(ipp_answer(printer_make_and_model="Acme 9"))
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    page = browser_page
    page.goto(f"{live_url}/login")
    page.fill("#login-username", "admin@example.com")
    page.fill("#login-password", "adminpass1")
    page.click("button[type=submit]")
    page.click("#setup-printer >> text=Find printers")
    page.fill("#find-networks", "127.0.0.1")
    page.click("#find-button")
    page.wait_for_selector("#find-add >> text=Add 1 printer")
    assert not page.is_visible("#find-continue")
    page.click("#find-add")
    page.click("#find-continue")
    page.wait_for_selector("#setup-printers >> text=Acme 9")

"""HTTPS: the certificate the server makes, HTTP and HTTPS on one port, and
what programs and browsers do with it."""
import http.client
import json
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import desktop_client as desktop  # noqa: E402
import job_reports  # noqa: E402
import printbridge_agent as agent  # noqa: E402

ADMIN = {"username": "admin@example.com", "password": "adminpass1"}


@pytest.fixture(autouse=True)
def own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "settings_file", lambda: tmp_path / "desktop" / "desktop.json")
    monkeypatch.setattr(agent, "key_file", lambda: tmp_path / "agent" / "agent.json")
    monkeypatch.setattr(agent, "windows_print_events", lambda seconds: [])
    monkeypatch.setattr(agent, "_certificates", {})


@pytest.fixture
def http_url(client, live_url):
    """A server with an account, reached over HTTP. HTTPS is still off."""
    client.post("/api/users", json={"email": ADMIN["username"], "password": ADMIN["password"]})
    client.post("/auth/login/local", json=ADMIN)
    return live_url


@pytest.fixture
def https_url(client, http_url):
    """The same with HTTPS turned on."""
    assert _turn_on(client).status_code == 200
    return http_url.replace("http://", "https://")


def _turn_on(client, addresses="192.168.1.10, print.lan", **more):
    return client.put("/api/settings/https", json={"addresses": addresses, **more})


def _trusting(client):
    """Like a browser on a computer where the certificate was installed."""
    pem = client.get("/certificate.crt").text
    return ssl.create_default_context(cadata=pem)


def _handshake(url, context, name):
    port = int(url.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port), timeout=5) as plain:
        with context.wrap_socket(plain, server_hostname=name) as secure:
            return secure.getpeercert()


# ---------- The server ----------

def test_nothing_changes_until_it_is_turned_on(client, http_url):
    info = client.get("/api/client/info").json()
    assert (info["https"], info["certificate"]) == (False, None)
    assert client.get("/certificate.crt").status_code == 404
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(http_url.replace("http", "https"), context=ssl._create_unverified_context(), timeout=5)
    assert urllib.request.urlopen(f"{http_url}/login", timeout=5).status == 200


def test_http_and_https_on_one_port(client, http_url, https_url):
    trusting = _trusting(client)
    assert urllib.request.urlopen(f"{https_url}/login", context=trusting, timeout=5).status == 200
    assert urllib.request.urlopen(f"{http_url}/login", timeout=5).url == f"{http_url}/login"
    for name in ("192.168.1.10", "print.lan", "localhost", "127.0.0.1"):
        assert _handshake(https_url, trusting, name)
    for name in ("192.168.1.11", "other.lan"):
        with pytest.raises(ssl.SSLCertVerificationError):
            _handshake(https_url, trusting, name)


def test_large_uploads_and_kept_connections(client, https_url):
    host = https_url.removeprefix("https://")
    connection = http.client.HTTPSConnection(host, context=_trusting(client), timeout=10)
    for size in (10, 3_000_000):
        connection.request("POST", "/auth/login/local", json.dumps({"username": "x" * size, "password": "x"}),
                           {"Content-Type": "application/json"})
        answer = connection.getresponse()
        answer.read()
        assert answer.status == 401


def test_a_slow_first_byte_and_a_silent_connection(http_url, client, monkeypatch):
    monkeypatch.setattr(client.main.https.Listener, "WAIT_SECONDS", 1)
    address = ("127.0.0.1", int(http_url.rsplit(":", 1)[1]))
    with socket.create_connection(address, timeout=5) as slow, socket.create_connection(address, timeout=5) as silent:
        time.sleep(0.3)
        slow.sendall(b"G")
        time.sleep(0.1)
        slow.sendall(b"ET /api/client/info HTTP/1.1\r\nHost: x\r\n\r\n")
        assert slow.recv(100).startswith(b"HTTP/1.1 200")
        assert silent.recv(1) == b""  # closed after the wait


def test_openssl_accepts_the_certificate_and_its_limits(client, https_url, tmp_path):
    ca = tmp_path / "ca.crt"
    ca.write_text(client.get("/certificate.crt").text)
    server = client.main.https.SERVER_FILE
    check = ["openssl", "verify", "-x509_strict", "-purpose", "sslserver", "-CAfile", str(ca)]
    try:
        assert subprocess.run(check + [str(server)], capture_output=True).returncode == 0
    except FileNotFoundError:
        pytest.skip("openssl isn't installed")
    # A stolen authority is no use for other websites.
    https = client.main.https
    https._issue(https._authority(), ["www.example.com"])
    result = subprocess.run(check + [str(server)], capture_output=True, text=True)
    assert result.returncode != 0 and "permitted subtree violation" in result.stderr


def test_addresses_can_change_without_trusting_again(client, https_url):
    before = client.get("/certificate.crt").text
    trusting = _trusting(client)
    changed = _turn_on(client, "http://10.0.0.5:8000/ printers.local").json()
    assert changed["https"]["addresses"] == ["10.0.0.5", "printers.local"]
    assert client.get("/certificate.crt").text == before
    assert _handshake(https_url, trusting, "10.0.0.5")

    refused = _turn_on(client, "print.example.com")
    assert refused.status_code == 409 and "new certificate" in refused.json()["detail"]
    assert _turn_on(client, "print.example.com", replace=True).status_code == 200
    assert client.get("/certificate.crt").text != before
    assert _handshake(https_url, _trusting(client), "print.example.com")
    assert _turn_on(client, "print.example.com 10.0.0.6").status_code == 200


@pytest.mark.parametrize("addresses", ["", "localhost", "two!", "192.168.1", "999.1.1.1", "a..b", "-a.lan", "x" * 300,
                                       " ".join(f"p{i}.lan" for i in range(21))])
def test_wrong_addresses_are_refused(client, http_url, addresses):
    assert _turn_on(client, addresses).status_code == 422
    assert not client.get("/api/settings").json()["https"]["on"]


def test_the_certificate_renews_itself(client, https_url, monkeypatch):
    https, trusting = client.main.https, _trusting(client)
    before = https._own_certificates()[0]
    monkeypatch.setattr(https, "_next_check", 0)
    https.context()
    assert https._own_certificates()[0] == before
    monkeypatch.setattr(https, "RENEW_DAYS", 400)
    monkeypatch.setattr(https, "_next_check", 0)
    https.context()
    after = https._own_certificates()[0]
    assert after.serial_number != before.serial_number and https._addresses(after) == https._addresses(before)
    assert int(_handshake(https_url, trusting, "print.lan")["serialNumber"], 16) == after.serial_number


def test_who_may_change_it(client, live_url):
    assert _turn_on(client).status_code == 409  # no accounts yet
    client.post("/api/users", json={"email": ADMIN["username"], "password": ADMIN["password"]})
    assert _turn_on(client).status_code == 401
    assert client.put("/api/settings/https/required", json={"required": True}).status_code == 401


def test_a_server_started_another_way_says_so(secured):
    answer = _turn_on(secured[0])
    assert answer.status_code == 409 and "app.serve" in answer.json()["detail"]


def test_keys_are_private_and_never_shown(client, https_url):
    https = client.main.https
    if sys.platform != "win32":
        assert {f.stat().st_mode & 0o777 for f in (https.CA_FILE, https.SERVER_FILE)} == {0o600}
    for path in ("/certificate.crt", "/api/client/info", "/api/settings", "/"):
        assert "PRIVATE KEY" not in client.get(path).text


def test_own_certificate_from_the_environment(make_client, tmp_path, monkeypatch):
    first = make_client()
    first.main.https.available = True
    first.main.https.turn_on(["print.lan"])
    files = tmp_path / "company.pem"
    files.write_text(first.main.https.SERVER_FILE.read_text())
    first.main.https.SERVER_FILE.unlink()

    client = make_client({"PRINTBRIDGE_HTTPS_CERTIFICATE": str(files)})
    client.main.https.available = True
    info = client.get("/api/client/info").json()
    assert (info["https"], info["certificate"]) == (True, None)
    client.post("/api/users", json={"email": ADMIN["username"], "password": ADMIN["password"]})
    client.post("/auth/login/local", json=ADMIN)
    assert _turn_on(client).status_code == 409
    files.write_text("broken")
    monkeypatch.setattr(client.main.https, "_next_check", 0)
    assert client.main.https.is_on()  # the one from before stays in use


# ---------- Browsers ----------

def test_always_https(client, http_url, https_url):
    browser = TestClient(client.main.app, base_url="http://print.lan:8000", follow_redirects=False)
    required = {"required": True}
    assert client.put("/api/settings/https/required", json=required).status_code == 409  # not opened with HTTPS
    client.patch("/api/settings", json={"public_url": "http://print.lan:8000"})

    secure = TestClient(client.main.app, base_url="https://print.lan:8000", follow_redirects=False)
    assert secure.post("/auth/login/local", json=ADMIN).status_code == 200
    saved = secure.put("/api/settings/https/required", json=required).json()
    assert saved["https"]["required"] and saved["public_url"] == "https://print.lan:8000"

    moved = browser.get("/reset-password?a=1")
    assert (moved.status_code, moved.headers["location"]) == (307, "https://print.lan:8000/reset-password?a=1")
    ipv6 = browser.get("/login", headers={"Host": "[fd00::1]:80"})
    assert ipv6.headers["location"] == "https://[fd00::1]:8000/login"
    # What older programs and new computers need still answers.
    for path in ("/api/client/info", "/certificate.crt", "/static/style.css"):
        assert browser.get(path).status_code == 200
    assert browser.post("/auth/login/local", json=ADMIN).status_code == 200
    # On the server itself, and once nothing would answer HTTPS.
    assert browser.get("/forgot-password", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    client.main.https.available = False
    assert browser.get("/forgot-password").status_code == 200
    client.main.https.available = True

    assert secure.put("/api/settings/https/required", json={"required": False}).status_code == 200
    assert browser.get("/forgot-password").status_code == 200


def test_signing_in_works_on_both_addresses(client, http_url, https_url):
    browser = TestClient(client.main.app, base_url="https://print.lan:8000")
    cookie = browser.post("/auth/login/local", json=ADMIN).headers["set-cookie"].lower()
    assert "secure_session=" in cookie and "; secure" in cookie
    assert browser.get("/api/users").status_code == 200
    assert browser.get("http://print.lan:8000/api/users").status_code == 401  # the cookie isn't sent there
    cookie = browser.post("http://print.lan:8000/auth/login/local", json=ADMIN).headers["set-cookie"].lower()
    assert cookie.startswith("session=") and "; secure" not in cookie
    assert browser.get("http://print.lan:8000/api/users").status_code == 200


# ---------- The client and the desktop app ----------

@pytest.fixture
def printer(client, http_url):
    return client.post("/api/printers", json={"name": "Front Desk", "printer_uri": "ipp://x/ipp/print"}).json()


def _run_client(monkeypatch, server, code, *extra):
    monkeypatch.setattr(sys, "argv", ["agent", "--server", server, "--code", code, "--device-name", "pc", *extra])
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(agent, "install_printer", lambda printer, *_: "queue")
    agent.main()


def test_client_switches_to_https_and_keeps_its_key(client, http_url, printer, monkeypatch, capsys):
    _run_client(monkeypatch, http_url, printer["quick_code"])
    key = agent.load_key(http_url)
    assert key and "encrypted" not in capsys.readouterr().out
    _turn_on(client)
    _run_client(monkeypatch, http_url, printer["quick_code"])
    https = http_url.replace("http", "https")
    assert "encrypted" in capsys.readouterr().out
    assert agent.read_keys() == {https: key}
    assert len(client.get("/api/devices").json()) == 1
    _run_client(monkeypatch, https, printer["quick_code"])  # nothing to approve any more


def test_client_asks_about_a_certificate_for_an_https_address(client, https_url, printer, monkeypatch, capsys):
    with pytest.raises(SystemExit, match="--trust-certificate"):
        _run_client(monkeypatch, https_url, printer["quick_code"])
    with pytest.raises(SystemExit, match="wasn't approved"):
        _run_client(monkeypatch, https_url, printer["quick_code"], "--trust-certificate", "AB:CD")
    assert client.get("/api/devices").json() == []
    right = client.get("/api/settings").json()["https"]["fingerprint"]
    _run_client(monkeypatch, https_url, printer["quick_code"], "--trust-certificate", right.lower().replace(":", " "))
    assert len(client.get("/api/devices").json()) == 1

    _turn_on(client, "print.example.com", replace=True)
    for address in (https_url, https_url.replace("https", "http")):
        with pytest.raises(SystemExit, match="certificate has changed"):
            _run_client(monkeypatch, address, printer["quick_code"])


def test_a_proxy_that_only_passes_on_http(client, http_url, https_url, monkeypatch):
    real = agent.server_info

    def no_https(server, *args, **kwargs):
        if server.startswith("https"):
            raise ConnectionRefusedError
        return real(server, *args, **kwargs)
    monkeypatch.setattr(agent, "server_info", no_https)
    assert agent.secure_server(http_url) == http_url
    assert desktop.connect(http_url).address == http_url


def test_driver_downloads_and_job_reports_use_https(client, http_url, printer, monkeypatch):
    agent.redeem_code(http_url, printer["quick_code"], "pc")
    events = [{"RecordId": 1, "Queue": "Front_Desk", "Document": "one", "Pages": 1,
               "TimeCreated": int(time.time() * 1000)}]
    monkeypatch.setattr(agent, "windows_print_events", lambda seconds: list(events))
    assert job_reports.report_new_jobs()
    since = job_reports._load_progress()[http_url]["since"]
    _turn_on(client)
    https = http_url.replace("http", "https")
    assert job_reports.report_new_jobs()
    assert list(agent.read_keys()) == [https] and job_reports._load_progress()[https]["since"] == since
    events.append({**events[0], "RecordId": 2, "Document": "two", "TimeCreated": events[0]["TimeCreated"] + 1})
    assert job_reports.report_new_jobs()
    assert sorted(j["job_name"] for j in client.get("/api/print-jobs").json()) == ["one", "two"]
    _turn_on(client, "print.example.com", replace=True)
    assert not job_reports.report_new_jobs()


def test_desktop_app_switches_to_https(client, http_url, printer, monkeypatch):
    desktop.save_settings(server=http_url)
    _turn_on(client)
    server = desktop.connect(http_url)
    assert server.address == http_url.replace("http", "https")
    server.remember()
    server = desktop.connect(desktop.load_settings()["server"])
    server.sign_in(ADMIN["username"], ADMIN["password"])
    assert [p["name"] for p in server.printers()] == ["Front Desk"]

    monkeypatch.setattr(desktop.platform, "system", lambda: "Linux")
    monkeypatch.setattr(agent, "install_printer", lambda printer, *_: "queue")
    assert not desktop.install(server.address, printer["quick_code"], fingerprint="AB")["ok"]
    assert desktop.add_printer(server.address, printer["quick_code"], certificate=server.certificate)["ok"]


def test_desktop_app_asks_about_an_https_address(client, https_url):
    with pytest.raises(desktop.UntrustedServer) as asked:
        desktop.connect(https_url)
    assert asked.value.fingerprint == client.get("/api/settings").json()["https"]["fingerprint"]
    assert not asked.value.changed
    desktop.remember_certificate(asked.value.address, asked.value.certificate)
    assert desktop.connect(https_url).address == https_url
    _turn_on(client, "print.example.com", replace=True)
    with pytest.raises(desktop.UntrustedServer, match="changed"):
        desktop.connect(https_url)

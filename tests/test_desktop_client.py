"""The desktop app: its server routes, the logic behind the windows, and the
windows themselves. The last ones need customtkinter and a screen, and are
skipped without them:
    pip install -r requirements-desktop.txt
"""
import contextlib
import gc
import hashlib
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from fake_oidc import FakeOIDC

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import desktop_client as desktop  # noqa: E402
import printbridge_agent as agent  # noqa: E402

EMAIL, PASSWORD = "admin@example.com", "adminpass1"


@pytest.fixture(autouse=True)
def own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "settings_file", lambda: tmp_path / "desktop" / "desktop.json")
    monkeypatch.setattr(agent, "key_file", lambda: tmp_path / "agent" / "agent.json")


@pytest.fixture
def computer(monkeypatch):
    """The names of the printers on a pretend computer. Adding one always works."""
    queues = []

    def install_printer(printer, *_):
        print(f"\nInstalling: {printer['name']}")
        queues.append(agent.sanitize_queue_name(printer["name"]))
        return queues[-1]

    monkeypatch.setattr(desktop.platform, "system", lambda: "Linux")
    monkeypatch.setattr(desktop, "_cups_queues", lambda: queues)
    monkeypatch.setattr(agent, "install_printer", install_printer)
    return queues


@pytest.fixture
def printer(client):
    """A printer on a server that has one account."""
    created = client.post("/api/printers", json={
        "name": "Front Desk", "location": "Floor 1", "printer_uri": "ipp://x/ipp/print"}).json()
    client.post("/api/users", json={"email": EMAIL, "password": PASSWORD, "name": "Ada"})
    return created


# ---------- The server's address ----------

@pytest.mark.parametrize("typed, tried", [
    ("192.168.1.10:8000", ["http://192.168.1.10:8000", "https://192.168.1.10:8000"]),
    (" https://print.example.com/login ", ["https://print.example.com"]),
    ("HTTP://Print.lan:8000/", ["http://print.lan:8000"]),
    ("print.lan", ["https://print.lan", "http://print.lan:8000", "http://print.lan"]),
    ("[fe80::1]:8000", ["http://[fe80::1]:8000", "https://[fe80::1]:8000"]),
])
def test_address_can_be_typed_in_several_ways(typed, tried):
    assert desktop.possible_addresses(typed) == tried


@pytest.mark.parametrize("typed", ["", "http://", "two words", "ftp://x", "file:///etc/passwd", "x:99999", 'a"b'])
def test_nonsense_addresses_are_refused(typed):
    with pytest.raises(desktop.ClientError, match="look like a server address"):
        desktop.possible_addresses(typed)


def test_settings_are_remembered_and_survive_a_broken_file():
    assert desktop.load_settings() == {}
    desktop.save_settings(server="http://a:8000")
    desktop.save_settings(email="a@b.c")
    assert desktop.load_settings() == {"server": "http://a:8000", "email": "a@b.c"}
    desktop.settings_file().write_text("[oops")
    assert desktop.load_settings() == {}


def test_other_websites_and_dead_addresses_are_told_apart():
    other = FakeOIDC().start()
    try:
        with pytest.raises(desktop.ClientError, match="not a PrintBridge server"):
            desktop.connect(other.base)
    finally:
        other.stop()
    with pytest.raises(desktop.ClientError, match="can't be reached"):
        desktop.connect(other.base)


# ---------- Signing in ----------

def test_client_info_is_public_and_says_little(secured):
    from fastapi.testclient import TestClient
    admin, _ = secured
    anyone = TestClient(admin.main.app)
    assert set(anyone.get("/api/client/info").json()) == {"app", "version", "login_required", "providers"}
    assert anyone.get("/api/client/me").status_code == 401


def test_sign_in_with_a_password(live_url, printer):
    server = desktop.connect(live_url)
    assert server.address == live_url and server.login_required
    with pytest.raises(desktop.SignedOut, match="Incorrect"):
        server.sign_in(EMAIL, "wrong")
    with pytest.raises(desktop.SignedOut):
        server.printers()
    server.sign_in(EMAIL, PASSWORD)
    assert server.person() == "Ada"
    assert [p["name"] for p in server.printers()] == ["Front Desk"]
    server.sign_out()
    with pytest.raises(desktop.SignedOut):
        server.printers()


def test_new_server_without_accounts_needs_no_sign_in(live_url):
    server = desktop.connect(live_url)
    assert not server.login_required
    assert server.printers() == []


@pytest.fixture
def oidc():
    provider = FakeOIDC().start()
    yield provider
    provider.stop()


@pytest.fixture
def client(request, make_client):
    """Google sign-in is only set up for tests that ask for the fake provider."""
    if "oidc" not in request.fixturenames:
        return make_client()
    provider = request.getfixturevalue("oidc")
    return make_client(env={
        "GOOGLE_CLIENT_ID": provider.client_id, "GOOGLE_CLIENT_SECRET": provider.client_secret,
        "_TEST_GOOGLE_DISCOVERY_URL": provider.discovery_url})


def test_sign_in_through_the_browser(oidc, live_url):
    server = desktop.connect(live_url)
    assert server.providers == ["google"]
    pages = []

    def browser(url):
        port = parse_qs(urlsplit(url).query)["port"][0]
        # Another web page guessing at the app's address must not end the sign-in.
        httpx.get(f"http://127.0.0.1:{port}/?code=wrong")

        def visit():
            with httpx.Client(follow_redirects=True) as visitor:
                pages.append(visitor.get(url).text)
                pages.append(visitor.get(f"{live_url}/api/client/me").status_code)
        threading.Thread(target=visit).start()

    assert desktop.BrowserSignIn(server, "google").run(timeout=20, open_browser=browser)
    assert server.person() == "SSO User"
    deadline = time.time() + 5
    while len(pages) < 2 and time.time() < deadline:
        time.sleep(0.05)
    assert "close this tab" in pages[0]
    assert pages[1] == 401  # only the app is signed in, not the browser


def test_browser_sign_in_can_be_cancelled_or_run_out(oidc, live_url):
    server = desktop.connect(live_url)
    sign_in = desktop.BrowserSignIn(server, "google")
    assert sign_in.run(open_browser=lambda url: sign_in.cancel()) is False
    with pytest.raises(desktop.ClientError, match="in time"):
        desktop.BrowserSignIn(server, "google").run(timeout=0.1, open_browser=lambda url: None)


def _desktop_code(client, secret):
    challenge = hashlib.sha256(secret.encode()).hexdigest()
    to_provider = client.get(f"/auth/desktop/google?port=5000&challenge={challenge}", follow_redirects=False)
    assert "prompt=select_account" in to_provider.headers["location"]
    back = httpx.get(to_provider.headers["location"], follow_redirects=False)
    to_app = client.get(back.headers["location"], follow_redirects=False).headers["location"]
    assert to_app.startswith("http://127.0.0.1:5000/?code=")
    return to_app.split("code=")[1]


def test_a_code_works_once_and_only_with_its_secret(oidc, client):
    def redeem(code, verifier):
        return client.post("/auth/desktop-session", json={"code": code, "verifier": verifier}).status_code

    code = _desktop_code(client, "secret")
    assert redeem(code, "guess") == 401
    assert redeem(code, "secret") == 401  # used up by the wrong guess
    code = _desktop_code(client, "secret")
    assert client.get("/api/client/me").status_code == 401
    assert redeem(code, "secret") == 200
    assert redeem(code, "secret") == 401


def test_codes_expire():
    from app.desktop_login import LIFETIME, OneTimeCodes
    now = [0.0]
    codes = OneTimeCodes(clock=lambda: now[0])
    challenge = hashlib.sha256(b"s").hexdigest()
    code = codes.issue(7, challenge)
    now[0] = LIFETIME - 1
    assert codes.redeem(code, "s") == 7
    code = codes.issue(7, challenge)
    now[0] += LIFETIME
    assert codes.redeem(code, "s") is None


def test_abandoned_desktop_sign_in_doesnt_affect_the_console(oidc, client):
    client.get(f"/auth/desktop/google?port=5000&challenge={'a' * 64}", follow_redirects=False)
    to_provider = client.get("/auth/login/google", follow_redirects=False).headers["location"]
    back = httpx.get(to_provider, follow_redirects=False).headers["location"]
    assert client.get(back, follow_redirects=False).headers["location"] == "/"


@pytest.mark.parametrize("query", ["port=80&challenge=" + "a" * 64, "port=5000&challenge=x",
                                   "port=5000@evil.example&challenge=" + "a" * 64, ""])
def test_desktop_sign_in_only_returns_to_this_computer(oidc, client, query):
    assert client.get(f"/auth/desktop/google?{query}", follow_redirects=False).status_code == 422


# ---------- Printers ----------

def test_windows_lists_only_printbridge_printers(monkeypatch):
    monkeypatch.setattr(desktop.platform, "system", lambda: "Windows")
    monkeypatch.setattr(desktop, "_windows_printers", lambda: [
        ("Microsoft Print to PDF", "PORTPROMPT:"), ("Upstairs_Printer", "PB_10.0.0.5_9100"), ("Front_Desk", "PB_Front_Desk")])
    known = [{"name": "Front Desk", "location": "Floor 1"}, {"name": "Never added", "location": None}]
    assert desktop.added_printers(known) == [
        {"queue": "Front_Desk", "name": "Front Desk", "location": "Floor 1"},
        {"queue": "Upstairs_Printer", "name": "Upstairs Printer", "location": ""}]


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_windows_answers_with_real_printers():
    assert all(name and port for name, port in desktop._windows_printers())


def test_code_is_checked_before_asking_for_permission(computer):
    known = [{"name": "A", "quick_code": "ABC123"}, {"name": "B", "quick_code": "ABC124", "driver_id": 1}]
    assert desktop.clean_code(" abc-123x") == "ABC123"
    assert desktop.check_code("ABC123", known)["name"] == "A"
    with pytest.raises(desktop.ClientError, match="6 characters"):
        desktop.check_code("ABC", known)
    with pytest.raises(desktop.ClientError, match="No printer"):
        desktop.check_code("ZZZZZZ", known)
    computer += ["A", "B"]
    with pytest.raises(desktop.ClientError, match="already on this computer"):
        desktop.check_code("ABC123", known)
    assert desktop.check_code("ABC124", known)  # adding it again switches its driver


def test_install_reports_success_failure_and_refusal(live_url, printer, computer, monkeypatch):
    lines = []
    result = desktop.install(live_url, printer["quick_code"], lines.append)
    assert result["ok"] and result["message"] == "Front Desk is ready to use." and computer == ["Front_Desk"]
    assert "Installing: Front Desk" in lines

    def fails(*_):
        print("  Failed: no such driver")
    monkeypatch.setattr(agent, "install_printer", fails)
    result = desktop.install(live_url, printer["quick_code"])
    assert not result["ok"] and "Failed: no such driver" in result["log"]

    result = desktop.install(live_url, "ZZZZZZ")
    assert (result["ok"], result["message"]) == (False, "Invalid code")


def test_install_says_when_the_vendor_driver_wasnt_used(live_url, printer, monkeypatch):
    monkeypatch.setattr(desktop.platform, "system", lambda: "Windows")
    monkeypatch.setattr(agent, "save_key", lambda *_: None)
    monkeypatch.setattr(agent, "install_windows", lambda name, uri: "Q")
    real = agent.redeem_code

    def with_driver(*args):
        result = real(*args)
        result["printers"][0]["driver_package"] = {"problem": "it is broken"}
        return result
    monkeypatch.setattr(agent, "redeem_code", with_driver)
    result = desktop.install(live_url, printer["quick_code"])
    assert result["ok"] and result["note"] == "Vendor driver not used: it is broken."


class _FakeHelper:
    def __init__(self, target, *args):
        self.thread = threading.Thread(target=target, args=args)
        self.thread.start()

    def running(self):
        return self.thread.is_alive()


def _windows_with(monkeypatch, helper):
    monkeypatch.setattr(desktop.platform, "system", lambda: "Windows")
    monkeypatch.setattr(desktop, "_start_as_administrator", lambda command: _FakeHelper(helper, *command[-4:]))


def test_administrator_copy_reports_back(live_url, printer, monkeypatch):
    monkeypatch.setattr(agent, "save_key", lambda *_: None)
    monkeypatch.setattr(agent, "ask_about_publisher", None)  # run_as_helper replaces it

    def install_printer(*_):
        print("  Working on it")
        return "Q"
    monkeypatch.setattr(agent, "install_printer", install_printer)
    _windows_with(monkeypatch, desktop.run_as_helper)
    lines = []
    assert desktop.add_printer(live_url, printer["quick_code"], lines.append)["ok"]
    assert "Working on it" in lines


def test_strangers_cant_pose_as_the_administrator_copy(monkeypatch):
    def stranger(server, code, port, token):
        with desktop.socket.create_connection(("127.0.0.1", int(port))) as connection:
            connection.sendall(b'wrong\n{"result": {"ok": true}}\n')
    _windows_with(monkeypatch, stranger)
    with pytest.raises(desktop.ClientError, match="stopped unexpectedly"):
        desktop.add_printer("http://x", "ABC123")


def test_administrator_copy_that_dies_is_noticed(monkeypatch):
    _windows_with(monkeypatch, lambda *_: None)
    with pytest.raises(desktop.ClientError, match="stopped unexpectedly"):
        desktop.add_printer("http://x", "ABC123")


# ---------- The windows ----------

@pytest.fixture
def open_app(monkeypatch):
    pytest.importorskip("customtkinter")
    import tkinter
    import printbridge_desktop as ui
    monkeypatch.setattr(ui, "set_icon", lambda window: None)  # Windows only, and `computer` pretends otherwise
    apps = []

    def start():
        """One at a time: tkinter mixes up the pictures of two open apps."""
        for attempts_left in (2, 1, 0):
            try:
                apps.append(ui.App())
                return apps[-1]
            except tkinter.TclError as e:
                if "display" in str(e):
                    pytest.skip(f"no screen: {e}")
                # On GitHub's Windows machines, Tcl now and then fails to read its own
                # init.tcl ("No error") when a process opens one window after another,
                # as these tests do. The app opens one window per process.
                if not attempts_left or "init.tcl" not in str(e) or "No error" not in str(e):
                    raise
                time.sleep(0.5)
    yield start
    if apps:
        with contextlib.suppress(tkinter.TclError):  # closed by the test
            apps[-1].destroy()
    gc.collect()  # in this thread; see App.__init__
    gc.enable()


def _until(app, condition, seconds=10):
    deadline = time.time() + seconds
    while not condition():
        assert time.time() < deadline, "the window never got there"
        app.update()
        time.sleep(0.01)


def _view(app, name):
    _until(app, lambda: type(app.view).__name__ == name)
    return app.view


def _sign_in(app, password=PASSWORD):
    view = _view(app, "SignIn")
    view.email.delete(0, "end")
    view.email.insert(0, EMAIL)
    view.password.insert(0, password)
    view.sign_in()
    return view


def _texts(widget):
    found = [widget.cget("text")] if "text" in dir(widget) or hasattr(widget, "_text") else []
    return found + [t for child in widget.winfo_children() for t in _texts(child)]


def test_from_first_start_to_an_added_printer(live_url, printer, computer, open_app):
    app = open_app()
    setup = _view(app, "Setup")
    setup.address.insert(0, live_url.removeprefix("http://"))
    setup.connect()
    sign_in = _sign_in(app, "wrong")
    _until(app, lambda: "Incorrect" in sign_in.error.cget("text"))
    _sign_in(app)
    printers = _view(app, "Printers")
    _until(app, lambda: printers.shown == [])

    printers.open_dialog()
    dialog = next(w for w in printers.winfo_children() if type(w).__name__ == "AddPrinter")
    dialog.code.insert(0, "zzzzzz")
    dialog.add()
    _until(app, lambda: "No printer has this code" in dialog.message.cget("text"))
    dialog.code.delete(0, "end")
    dialog.code.insert(0, printer["quick_code"].lower())
    dialog.add()
    _until(app, lambda: dialog.heading.cget("text") == "Printer added")
    _until(app, lambda: printers.shown)
    assert "Front Desk" in _texts(printers.list) and "Floor 1" in _texts(printers.list)
    dialog.close()
    app.destroy()

    # Next time it knows the server, but wants a sign-in again.
    again = open_app()
    view = _view(again, "SignIn")
    assert view.email.get() == EMAIL and view.password.get() == ""


def test_expired_session_returns_to_sign_in(client, live_url, printer, computer, open_app):
    desktop.save_settings(server=live_url)
    app = open_app()
    _sign_in(app)
    printers = _view(app, "Printers")
    _until(app, lambda: printers.shown is not None)
    app.server.sign_out()
    printers.refresh(now=True)
    assert _view(app, "SignIn").error.cget("text") == "Please sign in again."


def test_unreachable_server_can_be_retried_or_changed(open_app):
    desktop.save_settings(server="http://127.0.0.1:9")
    app = open_app()
    view = _view(app, "Connecting")
    _until(app, lambda: "can't be reached" in view.error.cget("text"))
    assert view.button.cget("state") == "normal"

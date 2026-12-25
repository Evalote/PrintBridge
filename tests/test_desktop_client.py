"""The desktop app: its server routes, the logic behind the windows, and the
windows themselves. The last ones need customtkinter and a screen, and are
skipped without them:
    pip install -r requirements-desktop.txt
"""
import contextlib
import gc
import http.server
import re
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import desktop_client as desktop  # noqa: E402
import printbridge_agent as agent  # noqa: E402

EMAIL, PASSWORD = "admin@example.com", "adminpass1"
TCL_FILE_UNREADABLE = re.compile(r"""couldn't read file "[^"]*/tcl/[^"]*\.tcl\"""")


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
    desktop.save_settings(username="ada")
    assert desktop.load_settings() == {"server": "http://a:8000", "username": "ada"}
    desktop.settings_file().write_text("[oops")
    assert desktop.load_settings() == {}


def test_other_websites_and_dead_addresses_are_told_apart():
    other = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    address = f"http://127.0.0.1:{other.server_port}"
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        with pytest.raises(desktop.ClientError, match="not a PrintBridge server"):
            desktop.connect(address)
    finally:
        other.shutdown()
        other.server_close()
    with pytest.raises(desktop.ClientError, match="can't be reached"):
        desktop.connect(address)


# ---------- Signing in ----------

def test_client_info_is_public_and_says_little(secured):
    from fastapi.testclient import TestClient
    admin, _ = secured
    anyone = TestClient(admin.main.app)
    assert set(anyone.get("/api/client/info").json()) == {"app", "version", "login_required", "providers", "password_reset",
                                                             "https", "certificate"}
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
    known[0]["kind"] = "zpl"
    assert desktop.check_code("ABC123", known)  # so does marking it as a label printer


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
                # On GitHub's Windows machines, Tcl now and then fails to read one of its
                # own files, such as init.tcl or combobox.tcl, when a process opens one
                # window after another, as these tests do. The file is there: the windows
                # before it used it too. The app opens one window per process.
                if not attempts_left or not TCL_FILE_UNREADABLE.search(str(e)):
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
    view.username.delete(0, "end")
    view.username.insert(0, EMAIL)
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
    assert view.username.get() == EMAIL and view.password.get() == ""


def test_expired_session_returns_to_sign_in(client, live_url, printer, computer, open_app):
    desktop.save_settings(server=live_url)
    app = open_app()
    _sign_in(app)
    printers = _view(app, "Printers")
    _until(app, lambda: printers.shown is not None)
    app.server.sign_out()
    printers.refresh(now=True)
    assert _view(app, "SignIn").error.cget("text") == "Please sign in again."


def test_forgotten_password_opens_the_browser(client, live_url, printer, open_app, monkeypatch):
    import printbridge_desktop as ui
    # The address that 0.1.0 remembered is still filled in.
    desktop.save_settings(server=live_url, email=EMAIL)
    opened = []
    monkeypatch.setattr(ui.webbrowser, "open", opened.append)
    app = open_app()
    view = _view(app, "SignIn")
    assert view.username.get() == EMAIL
    assert "Forgot your password?" not in _texts(view)  # this server can't send email
    app.server.password_reset = True
    app.show(ui.SignIn)
    link = next(w for w in app.view.form.winfo_children() if "Forgot your password?" in _texts(w))
    link.invoke()
    assert opened == [f"{live_url}/forgot-password"]


def test_unreachable_server_can_be_retried_or_changed(open_app):
    desktop.save_settings(server="http://127.0.0.1:9")
    app = open_app()
    view = _view(app, "Connecting")
    _until(app, lambda: "can't be reached" in view.error.cget("text"))
    assert view.button.cget("state") == "normal"


def test_certificate_is_shown_before_it_is_trusted(client, live_url, printer, open_app):
    client.post("/auth/login/local", json={"username": EMAIL, "password": PASSWORD})
    client.put("/api/settings/https", json={"addresses": "print.lan"})
    address = live_url.replace("http", "https")
    app = open_app()
    app.view.address.insert(0, address)
    app.view.connect()
    _until(app, lambda: _view(app, "TrustServer"))
    shown = "".join(_texts(app.view)).replace(" ", "").replace("\n", "")
    fingerprint = client.get("/api/settings").json()["https"]["fingerprint"].replace(":", "")
    assert fingerprint in shown and address in shown
    assert "server" not in desktop.load_settings()
    app.view.button.invoke()
    _until(app, lambda: _view(app, "SignIn"))
    assert desktop.load_settings()["server"] == address
    _sign_in(app)
    _until(app, lambda: _view(app, "Printers"))

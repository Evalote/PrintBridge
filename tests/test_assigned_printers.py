"""Printers that an add-on assigns to people and computers: what the server hands
out, and how the agent and the desktop app add them. The add-on is a pretend one."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import desktop_client as desktop  # noqa: E402
import job_reports  # noqa: E402
import printbridge_agent as agent  # noqa: E402

from test_desktop_client import (  # noqa: E402,F401
    EMAIL, PASSWORD, _sign_in, _texts, _until, _view, computer, open_app, own_files, printer)


class Assignments:
    def __init__(self):
        self.users, self.devices, self.results = {}, {}, []

    def for_user(self, conn, user_id):
        return self.users.get(user_id, [])

    def for_device(self, conn, device_id):
        return self.devices.get(device_id, [])

    def device_result(self, conn, device_id, printer_id, ok, message):
        self.devices[device_id].remove(printer_id)
        self.results.append((printer_id, ok, message))


@pytest.fixture
def assignments(client, monkeypatch):
    pretend = Assignments()
    monkeypatch.setattr(client.main.addons, "printer_assignments", pretend)
    return pretend


@pytest.fixture
def paired(client, live_url, printer):  # noqa: F811
    """This computer, with the first printer. Returns (device id, its key)."""
    answer = agent.redeem_code(live_url, printer["quick_code"], "PC")
    client.post("/auth/login/local", json={"username": EMAIL, "password": PASSWORD})
    return answer["device_id"], answer["device_key"]


def _add(client, name="Copy Room", **details):
    return client.post("/api/printers", json={"name": name, "printer_uri": "ipp://y/ipp/print", **details}).json()


def _names(client):
    return [p["name"] for p in client.get("/api/devices").json()[0]["printers"]]


def test_without_an_addon_nothing_is_assigned(client, live_url, paired):
    assert client.get("/api/client/assigned").json() == {"printers": []}
    assert agent.add_assigned_printers(live_url, paired[1]) == (0, 0)


def test_both_lists_need_a_login_or_a_key(secured):
    admin, _ = secured
    admin.cookies.clear()
    assert admin.get("/api/client/assigned").status_code == 401
    assert admin.post("/api/agent/assigned").status_code == 401
    assert admin.post("/api/agent/assigned/1", json={"ok": True}).status_code == 401


def test_a_computer_adds_what_is_assigned_to_it(client, live_url, paired, computer, assignments):  # noqa: F811
    device_id, key = paired
    second = _add(client)
    assignments.devices[device_id] = [second["id"], 999]
    assert agent.add_assigned_printers(live_url, key) == (1, 0)
    assert computer == ["Copy_Room"]
    assert _names(client) == ["Front Desk", "Copy Room"]  # so its jobs and driver work too
    assert assignments.results == [(second["id"], True, "")]
    assert agent.add_assigned_printers(live_url, key) == (0, 0)


def test_the_server_hears_why_a_printer_failed(client, live_url, paired, assignments, monkeypatch, capsys):
    device_id, key = paired
    first, second = _add(client, "A"), _add(client, "B")
    assignments.devices[device_id] = [first["id"], second["id"]]

    def install(printer, *_):
        print(f"\nInstalling: {printer['name']}")
        if printer["name"] == "A":
            raise RuntimeError("the spooler is off")
        print("  Failed: no such driver.\n  Ask your admin.")
    monkeypatch.setattr(agent, "install_printer", install)
    assert agent.add_assigned_printers(live_url, key) == (0, 2)
    assert assignments.results == [(first["id"], False, "Failed: the spooler is off"),
                                   (second["id"], False, "Failed: no such driver. Ask your admin.")]
    assert "no such driver" in capsys.readouterr().out  # someone at the computer sees it too


def test_an_open_server_never_hands_printers_to_computers(client, live_url, assignments, monkeypatch, tmp_path):
    """Anyone on the network is an admin there."""
    monkeypatch.setattr(agent, "key_file", lambda: tmp_path / "agent.json")
    first = _add(client)
    answer = agent.redeem_code(live_url, first["quick_code"], "PC")
    assignments.devices[answer["device_id"]] = [first["id"]]
    assert agent.add_assigned_printers(live_url, answer["device_key"]) == (0, 0)


@pytest.mark.parametrize("server, unattended, used", [
    ("http://print.lan:8000", True, False), ("http://print.lan:8000", False, True), ("https://print.lan", True, True),
    # The task switched this one to HTTPS by itself, and nobody has used it since.
    ("https://own.lan", True, False), ("https://own.lan", False, True), ("https://used.lan", True, True)])
def test_unattended_computers_only_take_drivers_from_known_servers(monkeypatch, server, unattended, used):
    monkeypatch.setattr(agent, "_certificates", {"https://own.lan": "PEM", "https://used.lan": "PEM"})
    agent.confirm_server("https://used.lan/")
    package = {"id": 3, "problem": None}
    installed = []
    monkeypatch.setattr(agent, "post_json", lambda server, path, *_, **__: (
        {"printers": [{"id": 1, "name": "A", "driver_package": dict(package)}]} if path.endswith("assigned") else {}))
    monkeypatch.setattr(agent, "install_printer", lambda printer, *_: installed.append(printer) or "A")
    agent.add_assigned_printers(server, "key", unattended=unattended)
    assert (installed[0]["driver_package"]["problem"] is None) == used


def test_the_scheduled_task_adds_printers_too(client, live_url, paired, computer, assignments, monkeypatch):  # noqa: F811
    device_id, _ = paired
    monkeypatch.setattr(agent, "windows_print_events", lambda seconds: [])
    assignments.devices[device_id] = [_add(client)["id"]]
    assert job_reports.run("--report-jobs") == 0
    assert computer == ["Copy_Room"]
    client.post(f"/api/devices/{device_id}/revoke")
    assert job_reports.run("--report-jobs") == 1


def test_a_server_that_is_off_or_older_is_no_problem(live_url, monkeypatch, capsys):
    monkeypatch.setattr(agent, "post_json", lambda *_, **__: None)
    assert agent.add_assigned_printers(live_url, "key") == (0, 0)

    def timeout(*_, **__):
        raise TimeoutError("timed out")
    monkeypatch.setattr(agent, "post_json", timeout)
    assert agent.add_assigned_printers(live_url, "key") == (0, 0)
    assert "timed out" in capsys.readouterr().out


def test_the_command_line_client_can_fetch_them(client, live_url, paired, computer, assignments, monkeypatch, capsys):  # noqa: F811
    def run(server):
        monkeypatch.setattr(sys, "argv", ["agent", "--server", server, "--assigned"])
        with pytest.raises(SystemExit) as stopped:
            agent.run()
        return stopped.value.code, "".join(capsys.readouterr())

    assert run("http://other.lan")[0] == 2
    assignments.devices[paired[0]] = [_add(client)["id"]]
    assert run(live_url)[0] == 0 and computer == ["Copy_Room"]
    code, text = run(live_url)
    assert code == 0 and "No printers are waiting" in text


def test_the_command_line_client_follows_the_server_to_https(monkeypatch, capsys):
    """The key moves to the https:// address, but people keep typing the old one."""
    agent.save_key("https://print.lan:8000", "key")
    monkeypatch.setattr(agent, "secure_server", lambda server, approve: server.replace("http:", "https:"))
    asked = []
    monkeypatch.setattr(agent, "post_json", lambda server, path, *_, **__: asked.append(server) or {"printers": []})
    monkeypatch.setattr(sys, "argv", ["agent", "--server", "http://print.lan:8000", "--assigned"])
    with pytest.raises(SystemExit) as stopped:
        agent.run()
    assert stopped.value.code == 0 and asked == ["https://print.lan:8000"]


def test_pairing_by_a_person_confirms_the_certificate_and_a_new_one_needs_it_again(monkeypatch):
    server = "https://own.lan"
    monkeypatch.setattr(agent, "_certificates", {server: "ONE"})
    monkeypatch.setattr(agent, "post_json", lambda *_, **__: {"device_key": "k", "printers": []})
    assert not agent.is_confirmed(server)
    agent.redeem_code(server, "ABC123", "PC")
    assert agent.is_confirmed(server)
    agent._certificates[server] = "TWO"
    assert not agent.is_confirmed(server)


# ---------- The desktop app ----------

def test_the_app_asks_for_this_persons_printers(client, live_url, printer, assignments):  # noqa: F811
    server = desktop.connect(live_url)
    server.sign_in(EMAIL, PASSWORD)
    assert server.assigned() == []
    with client.main.db.get_db() as conn:
        assignments.users[conn.execute("SELECT id FROM users").fetchone()[0]] = [printer["id"]]
    assert server.assigned() == [printer["id"]]


def test_servers_without_this_route_are_fine(monkeypatch):
    server = desktop.Server("http://x", {})

    def answer(code):
        def request(path, payload=None):
            raise desktop.ClientError("no") from desktop.urllib.error.HTTPError(path, code, "no", {}, None)
        return request
    monkeypatch.setattr(server, "request", answer(404))
    assert server.assigned() == []
    monkeypatch.setattr(server, "request", answer(500))
    with pytest.raises(desktop.ClientError):
        server.assigned()


def test_waiting_printers_leave_out_the_ones_already_there():
    known = [{"id": 1, "name": "Zed"}, {"id": 2, "name": "Copy Room"}, {"id": 3, "name": "Attic"}, {"id": 4, "name": "B"}]
    waiting = desktop.waiting_printers(known, [1, 2, 3, 99], [{"queue": "Copy_Room"}])
    assert [p["name"] for p in waiting] == ["Attic", "Zed"]


def test_an_assigned_printer_is_added_with_one_click(client, live_url, printer, computer, assignments, open_app):  # noqa: F811
    with client.main.db.get_db() as conn:
        assignments.users[conn.execute("SELECT id FROM users").fetchone()[0]] = [printer["id"]]
    desktop.save_settings(server=live_url)
    app = open_app()
    _sign_in(app)
    printers = _view(app, "Printers")
    _until(app, lambda: printers.waiting)
    assert "Assigned to you" in _texts(printers.list) and "Add" in _texts(printers.list)
    printers.open_dialog(printers.waiting[0])
    dialog = next(w for w in printers.winfo_children() if type(w).__name__ == "AddPrinter")
    _until(app, lambda: dialog.heading.cget("text") == "Printer added")
    _until(app, lambda: printers.shown and not printers.waiting)
    assert computer == ["Front_Desk"] and "Assigned to you" not in _texts(printers.list)


# ---------- The console ----------

def test_the_console_loads_scripts_of_addons_for_admins_only(secured, monkeypatch):
    admin, user_client = secured
    monkeypatch.setattr(admin.main.addons, "console_scripts", ["/extra/console.js"])
    assert '<script src="/extra/console.js"></script>' in admin.get("/").text
    assert "/extra/console.js" not in user_client().get("/").text

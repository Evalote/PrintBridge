"""Vendor driver packages: reading them, serving them to the agent, and the
agent's Windows install. Windows itself is faked here; the real thing runs in
.github/workflows/windows-driver.yml."""
import hashlib
import io
import sqlite3
import subprocess
import urllib.error
import zipfile
from pathlib import Path

import pytest

import printbridge_agent as agent
from app import driver_package

INF = """
[Version]
Signature="$Windows NT$" ; comment
Class=Printer
Provider=%Acme%
[Manufacturer]
%Acme%=AcmeModels,NTamd64.6.0,NTarm64
[AcmeModels.NTamd64.6.0]
"Acme Laser; PCL 6" = PCL6,USBPRINT\\Acme
%Ps% = PS,Acme_PS
"{11111111-2222-3333-4444-555555555555}" = {11111111-2222-3333-4444-555555555555},{11111111-2222-3333-4444-555555555555}
[AcmeModels.NTarm64]
%Ps% = PS,Acme_PS
[Strings]
Acme="Acme Inc."
Ps="Acme Laser PS (v1.0)"
[Strings.0407]
Ps="Acme Laser PS (deutsch)"
"""
ONE_MODEL = INF.replace('"Acme Laser; PCL 6" = PCL6,USBPRINT\\Acme\n', "")
PS = "Acme Laser PS (v1.0)"


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def upload(client, data, filename="acme.zip"):
    r = client.post("/api/drivers", data={"vendor": "Acme"}, files={"file": (filename, data)})
    assert r.status_code == 200, r.text
    return r.json()


def printer_with(client, data, model=None, filename="acme.zip"):
    driver = upload(client, data, filename)
    printer = client.post("/api/printers", json={"name": f"Desk {filename}", "printer_uri": "socket://10.0.0.5:9101"}).json()
    r = client.post(f"/api/printers/{printer['id']}/driver", json={"driver_id": driver["id"], "driver_model": model})
    assert r.status_code == 200, r.text
    return printer, driver


def pair(client, code):
    r = client.post("/api/pair", json={"code": code, "device_name": "pc"})
    assert r.status_code == 200, r.text
    return r.json()["printers"][0]


# ---------- Reading .inf files ----------

def test_inf_models_per_architecture():
    assert driver_package.parse_inf(INF) == [("Acme Laser; PCL 6", "x64"), (PS, "x64"), (PS, "arm64")]


def test_the_inf_for_current_windows_comes_first(tmp_path):
    """Epson ships two, with the same names. Each has an empty section for the other's Windows versions."""
    text = """[Version]
Class=Printer
[Manufacturer]
"Acme"=Acme,NTamd64.5.2,NTarm64,NTamd64.10.0
[Acme.NTamd64.5.2]
{old}
[Acme.NTamd64.10.0]
{new}
"""
    model = '"Acme Jet" = Jet,USBPRINT\\Acme'
    path = tmp_path / "acme.zip"
    path.write_bytes(make_zip({"a_old.inf": text.format(old=model, new=""), "b_new.inf": text.format(old="", new=model)}))
    assert [(m["name"], m["inf"]) for m in driver_package.windows_models(path)] == [
        ("Acme Jet", "b_new.inf"), ("Acme Jet", "a_old.inf")]


def test_inf_for_other_device_types_is_ignored():
    assert driver_package.parse_inf(INF.replace("Class=Printer", "Class=Net")) == []


def test_inf_without_architecture_is_32_bit_only():
    text = '[Version]\nClass=Printer\n[Manufacturer]\n"Acme"\n[Acme]\n"Old" = X,Y\n'
    assert driver_package.parse_inf(text) == [("Old", "x86")]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig", "cp1252"])
def test_inf_encodings(tmp_path, encoding):
    path = tmp_path / "d.zip"
    path.write_bytes(make_zip({"x64/acme.inf": INF.replace("(v1.0)", "(é)").encode(encoding)}))
    assert {"name": "Acme Laser PS (é)", "arch": "arm64", "inf": "x64/acme.inf"} in driver_package.windows_models(path)


@pytest.mark.parametrize("data", [b"not a zip", make_zip({"../x.inf": INF}), make_zip({"setup.exe": b"MZ"})])
def test_packages_without_a_usable_driver(tmp_path, data):
    path = tmp_path / "d.zip"
    path.write_bytes(data)
    assert driver_package.windows_models(path) == []


def test_the_windows_test_driver_is_readable():
    text = (Path(__file__).parent / "windows_driver" / "pbtest.inf").read_text()
    assert [name for name, _ in driver_package.parse_inf(text)] == [
        "PrintBridge Test Driver (One)", "PrintBridge Test Driver (Two)"]


# ---------- Server ----------

def test_pairing_describes_the_only_driver(client):
    data = make_zip({"x64/acme.inf": ONE_MODEL})
    printer, driver = printer_with(client, data)
    package = pair(client, printer["quick_code"])["driver_package"]
    assert package == {
        "id": driver["id"], "filename": "acme.zip", "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(), "model": PS, "problem": None,
        "targets": [{"arch": "x64", "inf": "x64/acme.inf"}, {"arch": "arm64", "inf": "x64/acme.inf"}],
    }


def test_several_drivers_need_a_choice(client):
    printer, driver = printer_with(client, make_zip({"acme.inf": INF}))
    assert "none is chosen" in pair(client, printer["quick_code"])["driver_package"]["problem"]
    url = f"/api/printers/{printer['id']}/driver"
    assert client.post(url, json={"driver_id": driver["id"], "driver_model": "Other"}).status_code == 422
    client.post(url, json={"driver_id": driver["id"], "driver_model": PS})
    package = pair(client, printer["quick_code"])["driver_package"]
    assert package["problem"] is None and package["model"] == PS


def test_stored_only_package_says_so(client):
    printer, _ = printer_with(client, b"*PPD-Adobe", filename="acme.ppd")
    assert "only stored" in pair(client, printer["quick_code"])["driver_package"]["problem"]
    assert "only stored" in client.get("/api/drivers").json()[0]["problem"]


@pytest.mark.parametrize("typed, version, method", [
    ("", "2.3.0.0", "inf_driver_version"), ("mine", "mine", "manual")])
def test_package_shows_the_driver_not_a_helper_program(client, typed, version, method):
    inf = ONE_MODEL.replace("Class=Printer", "Class=Printer\nDriverVer = 06/11/2026,2.3.0.0")
    data = make_zip({"gdi/dpinstx64_9.9.exe": b"MZ", "gdi/ACME.INF": inf})
    r = client.post("/api/drivers", data={"vendor": "Acme", "version": typed}, files={"file": ("gdi.zip", data)})
    driver = r.json()
    assert (driver["version"], driver["detection_method"]) == (version, method)
    assert driver["extracted_filename"].endswith("gdi/ACME.INF")


@pytest.mark.parametrize("line", ["", "DriverVer=", "DriverVer=06/11/2026", "DriverVer=06/11/2026,<b>1</b>"])
def test_inf_without_a_usable_version(tmp_path, line):
    path = tmp_path / "a.inf"
    path.write_text(f"[Version]\nClass=Printer\n{line}\n")
    assert driver_package.inf_version(path) is None


def test_delete_removes_the_files_and_unassigns_printers(client):
    printer, driver = printer_with(client, make_zip({"a.inf": ONE_MODEL}))
    keep = upload(client, make_zip({"a.inf": ONE_MODEL}))  # same name, so stored as acme-2.zip
    uploads = client.main.UPLOAD_DIR
    assert (uploads / "acme.zip").is_file() and (uploads / "acme_extracted").is_dir()

    r = client.delete(f"/api/drivers/{driver['id']}")
    assert r.json() == {"deleted": True, "id": driver["id"], "printers_unassigned": 1}
    assert sorted(p.name for p in uploads.iterdir()) == ["acme-2.zip", "acme-2_extracted"]
    assert [d["id"] for d in client.get("/api/drivers").json()] == [keep["id"]]
    left = client.get("/api/printers").json()[0]
    assert (left["driver_id"], left["driver"], left["driver_model"]) == (None, "", None)
    assert pair(client, printer["quick_code"])["driver_package"] is None
    assert client.delete(f"/api/drivers/{driver['id']}").status_code == 404


def test_delete_keeps_a_file_that_another_driver_shares(client):
    first = upload(client, make_zip({"a.inf": ONE_MODEL}))
    with client.main.db.get_db() as conn:
        second = conn.execute("INSERT INTO drivers (name, filename) VALUES ('acme.zip', 'acme.zip')").lastrowid
        no_file = conn.execute("INSERT INTO drivers (name) VALUES ('very old')").lastrowid
    uploads = client.main.UPLOAD_DIR
    assert client.delete(f"/api/drivers/{no_file}").status_code == 200
    assert client.delete(f"/api/drivers/{first['id']}").status_code == 200
    assert (uploads / "acme.zip").is_file() and (uploads / "acme_extracted").is_dir()
    assert client.delete(f"/api/drivers/{second}").status_code == 200
    assert list(uploads.iterdir()) == []


def test_delete_changes_nothing_while_the_file_is_in_use(client, monkeypatch):
    printer, driver = printer_with(client, make_zip({"a.inf": ONE_MODEL}))

    def in_use(self, missing_ok=False):
        raise PermissionError("in use")
    monkeypatch.setattr(Path, "unlink", in_use)
    assert client.delete(f"/api/drivers/{driver['id']}").status_code == 409
    assert client.get("/api/printers").json()[0]["driver_id"] == driver["id"]


def test_only_admins_delete_drivers(client):
    driver = upload(client, b"x", "a.ppd")
    client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    client.main.auth.create_local_user("user@example.com", "User", "userpass1")
    assert client.delete(f"/api/drivers/{driver['id']}").status_code == 401
    client.post("/auth/login/local", json={"email": "user@example.com", "password": "userpass1"})
    assert client.delete(f"/api/drivers/{driver['id']}").status_code == 403


def test_no_driver_assigned(client):
    printer = client.post("/api/printers", json={"name": "P"}).json()
    assert pair(client, printer["quick_code"])["driver_package"] is None


def pair_new_computer(client, printer):
    r = client.post("/api/pair", json={"code": printer["quick_code"], "device_name": "pc"}).json()
    return {"Authorization": f"Bearer {r['device_key']}"}


def test_download_is_only_for_paired_computers(client):
    data = make_zip({"acme.inf": INF})
    printer, driver = printer_with(client, data)
    other, other_driver = printer_with(client, b"secret", filename="other.ppd")
    key = pair_new_computer(client, printer)
    ok = client.get(f"/api/agent/drivers/{driver['id']}", headers=key)
    assert ok.status_code == 200 and ok.content == data
    assert client.get(f"/api/agent/drivers/{driver['id']}").status_code == 401
    assert client.get(f"/api/agent/drivers/{other_driver['id']}", headers=key).status_code == 404


def test_same_filename_does_not_replace_an_earlier_driver(client):
    first = make_zip({"acme.inf": ONE_MODEL, "v": b"1"})
    printer, driver = printer_with(client, first)
    upload(client, make_zip({"acme.inf": ONE_MODEL, "v": b"2"}))
    r = client.get(f"/api/agent/drivers/{driver['id']}", headers=pair_new_computer(client, printer))
    assert r.content == first


def test_older_uploads_are_described_on_startup(make_client, tmp_path):
    client = make_client()
    data = make_zip({"acme.inf": INF})
    (tmp_path / "uploads" / "old.zip").write_bytes(data)
    with sqlite3.connect(tmp_path / "printbridge.db") as conn:
        conn.executemany("INSERT INTO drivers (name, filename) VALUES (?, ?)", [("old.zip", "old.zip")] * 2)
    conn.close()
    client.main.on_startup()
    overwritten, current = client.get("/api/drivers").json()
    assert overwritten["sha256"] is None  # its file was replaced by the later upload
    assert current["sha256"] == hashlib.sha256(data).hexdigest() and PS in current["windows_models"]
    assert (current["name"], current["vendor"], current["original_name"]) == ("Acme printer driver (2 models)", "Acme", "old.zip")
    client.patch(f"/api/drivers/{current['id']}", json={"name": "Mine"})
    client.main.on_startup()
    assert client.get("/api/drivers").json()[1]["name"] == "Mine"


# ---------- Agent on Windows ----------

STANDARD = "Microsoft IPP Class Driver"


class FakeWindows:
    def __init__(self):
        self.commands, self.added, self.refuse, self.vendor_code = [], [], False, 0

    def run(self, command, **kwargs):
        self.commands.append((command, kwargs))
        code = 0 if kwargs["env"]["PB_DRIVER"] == STANDARD else self.vendor_code
        return subprocess.CompletedProcess(command, code, "", "no such driver")

    def add_to_driver_store(self, inf):
        assert inf.is_file()
        if self.refuse:
            raise agent.DriverError("Windows refused the driver package")
        self.added.append(inf.name)

    @property
    def used_standard_driver(self):
        return any(options["env"]["PB_DRIVER"] == STANDARD for _, options in self.commands)


@pytest.fixture
def windows(monkeypatch):
    fake = FakeWindows()
    monkeypatch.setattr(agent.platform, "system", lambda: "Windows")
    monkeypatch.setattr(agent.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(agent, "is_windows_admin", lambda: True)
    monkeypatch.setattr(agent, "add_to_driver_store", fake.add_to_driver_store)
    monkeypatch.setattr(agent.subprocess, "run", fake.run)
    return fake


@pytest.fixture
def serve(monkeypatch):
    """Answers the agent's downloads with the given bytes."""
    def factory(data):
        monkeypatch.setattr(agent.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data))
    return factory


def job(data, **changes):
    package = {"id": 1, "filename": "acme.zip", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
               "model": PS, "targets": [{"arch": "x64", "inf": "x64/acme.inf"}], "problem": None, **changes}
    return {"name": "Front Desk", "printer_uri": "socket://10.0.0.5:9101", "driver_package": package}


GOOD = make_zip({"x64/acme.inf": INF})


def test_vendor_driver_is_installed(windows, serve):
    serve(GOOD)
    assert agent.install_printer(job(GOOD), "http://s", "KEY") == "Front_Desk"
    assert windows.added == ["acme.inf"]
    [(_, options)] = windows.commands
    assert options["env"]["PB_DRIVER"] == PS and options["env"]["PB_TCP"] == "9101"
    assert options["env"]["PB_HOST"] == "10.0.0.5"


def test_driver_name_never_becomes_script(windows, serve):
    serve(GOOD)
    agent.install_printer(job(GOOD, model='x"; calc; "'), "http://s", "KEY")
    for command, _ in windows.commands:
        assert "calc" not in " ".join(command)


@pytest.mark.parametrize("changes, served, reason", [
    ({"problem": "none is chosen"}, GOOD, "none is chosen"),
    ({"targets": [{"arch": "arm64", "inf": "a.inf"}]}, GOOD, "processor"),
    ({"sha256": "0" * 64}, GOOD, "checksum"),
    ({}, GOOD[:-1], "checksum"),
    ({}, GOOD + b"x", "checksum"),
    ({"targets": [{"arch": "x64", "inf": "../../evil.inf"}]}, GOOD, "missing"),
    ({"size": agent.MAX_PACKAGE_BYTES + 1}, GOOD, "too large"),
])
def test_unusable_package_falls_back_before_touching_windows(windows, serve, capsys, changes, served, reason):
    serve(served)
    assert agent.install_printer(job(GOOD, **changes), "http://s", "KEY") == "Front_Desk"
    assert reason in capsys.readouterr().out
    assert windows.added == [] and len(windows.commands) == 1 and windows.used_standard_driver


@pytest.mark.parametrize("name", ["../evil.inf", "/evil.inf", "..\\evil.inf"])
def test_agent_rejects_unsafe_archive(windows, serve, capsys, tmp_path, name):
    archive = tmp_path / "bad.zip"
    archive.write_bytes(make_zip({name: "x"}))
    with pytest.raises(agent.DriverError, match="unsafe"):
        agent.unpack_package(archive, tmp_path / "out")
    assert not (tmp_path / "evil.inf").exists()


@pytest.mark.parametrize("setting", ["refuse", "vendor_code"])
def test_windows_refusal_falls_back(windows, serve, capsys, setting):
    serve(GOOD)
    setattr(windows, setting, 5)
    assert agent.install_printer(job(GOOD), "http://s", "KEY") == "Front_Desk"
    assert "Vendor driver not used" in capsys.readouterr().out and windows.used_standard_driver


def test_failed_download_and_missing_admin_fall_back(windows, monkeypatch, capsys):
    def fail(*a, **k):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(agent.urllib.request, "urlopen", fail)
    agent.install_printer(job(GOOD), "http://s", "KEY")
    assert "download failed" in capsys.readouterr().out
    monkeypatch.setattr(agent, "is_windows_admin", lambda: False)
    agent.install_printer(job(GOOD), "http://s", "KEY")
    assert "Administrator" in capsys.readouterr().out


@pytest.mark.parametrize("uri, expected", [
    ("socket://p.lan", ("p.lan", 9100)), ("ipp://10.0.0.5:631/ipp/print", ("10.0.0.5", 9100)),
])
def test_raw_port(uri, expected):
    assert agent.raw_port(uri) == expected


@pytest.mark.parametrize("uri", ["lpd://x/q", 'socket://x"; calc', "ipp://x`y/"])
def test_raw_port_rejects(uri):
    with pytest.raises(agent.DriverError):
        agent.raw_port(uri)


def test_linux_and_mac_keep_their_current_install(monkeypatch, capsys):
    monkeypatch.setattr(agent.platform, "system", lambda: "Linux")
    monkeypatch.setattr(agent, "install_linux_or_mac", lambda name, uri, kind: "q")
    assert agent.install_printer(job(GOOD), "http://s", "KEY") == "q"
    assert "only installs those on Windows" in capsys.readouterr().out


@pytest.mark.parametrize("address, expected", [
    ("192.168.1.50", "ipp://192.168.1.50/ipp/print"),
    (" printer.lan:631 ", "ipp://printer.lan/ipp/print"),
    ("192.168.1.50:9100", "socket://192.168.1.50:9100"),
    ("socket://p:9101", "socket://p:9101"),
    ('x"; calc', 'x"; calc'),
])
def test_plain_addresses_are_completed(address, expected):
    assert agent.full_address(address) == expected


def test_vendor_driver_with_a_plain_address(windows, serve):
    serve(GOOD)
    assert agent.install_printer({**job(GOOD), "printer_uri": "192.168.1.50"}, "http://s", "KEY") == "Front_Desk"
    [(_, options)] = windows.commands
    assert options["env"]["PB_HOST"] == "192.168.1.50" and options["env"]["PB_TCP"] == "9100"


@pytest.fixture
def unapproved(windows, monkeypatch):
    """Windows holding out for its publisher to be approved."""
    approved, log = set(), []

    def add(inf):
        if "Brother" not in approved:
            raise agent.PublisherNotApproved("not approved")
        windows.added.append(inf.name)

    def publisher(catalog, action="read"):
        log.append(action)
        {"add": approved.add, "remove": approved.discard, "read": lambda n: None}[action]("Brother")
        return "Brother"

    monkeypatch.setattr(agent, "add_to_driver_store", add)
    monkeypatch.setattr(agent, "publisher", publisher)
    return log


SIGNED = make_zip({"x64/acme.inf": INF.replace("Class=Printer", "Class=Printer\nCatalogFile = acme.cat"), "x64/acme.cat": b"c"})


def test_approved_publisher_is_trusted_only_while_installing(windows, unapproved, serve):
    serve(SIGNED)
    agent.install_printer(job(SIGNED), "http://s", "KEY", "Brother")
    assert windows.added == ["acme.inf"] and unapproved == ["read", "add", "remove"]


@pytest.mark.parametrize("name", [None, "Someone else"])
def test_unapproved_publisher_falls_back(windows, unapproved, serve, monkeypatch, capsys, name):
    serve(SIGNED)
    monkeypatch.setattr(agent.sys, "stdin", io.StringIO())
    agent.install_printer(job(SIGNED), "http://s", "KEY", name)
    assert '--trust-publisher "Brother"' in capsys.readouterr().out
    assert unapproved == ["read"] and windows.used_standard_driver


@pytest.mark.parametrize("answer, installed", [("y", True), ("", False), ("n", False)])
def test_person_is_asked_about_the_publisher(monkeypatch, answer, installed):
    monkeypatch.setattr(agent.sys, "stdin", type("Terminal", (), {"isatty": lambda self: True})())
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    assert agent.publisher_is_approved("Brother", None) is installed


# Label and receipt printers can't print what the standard driver sends.

def label_job(kind="zpl", uri="192.168.1.50", **changes):
    return {**job(GOOD, **changes), "printer_uri": uri, "kind": kind}


def test_label_printer_uses_its_driver(windows, serve):
    serve(GOOD)
    assert agent.install_printer(label_job(), "http://s", "KEY") == "Front_Desk"
    [(_, options)] = windows.commands
    assert options["env"]["PB_DRIVER"] == PS and options["env"]["PB_TCP"] == "9100"


def test_label_printer_never_gets_the_standard_driver(windows, serve, capsys):
    """Regression: the client said "Installed", but labels never printed."""
    serve(GOOD)
    assert agent.install_printer(label_job(problem="none is chosen"), "http://s", "KEY") is None
    assert "Not installed: none is chosen" in capsys.readouterr().out
    assert agent.install_printer({**label_job("label"), "driver_package": None}, "http://s", "KEY") is None
    assert "needs its maker's driver" in capsys.readouterr().out
    assert windows.commands == []


@pytest.mark.parametrize("address", ["USB001", "lpt1:", " COM3 "])
def test_usb_port_is_not_taken_for_a_host(windows, capsys, address):
    assert agent.install_printer({"name": "P", "printer_uri": address}) is None
    assert "not a network address" in capsys.readouterr().out and windows.commands == []


@pytest.mark.parametrize("address, expected", [
    ("192.168.1.50", "socket://192.168.1.50:9100"),
    ("192.168.1.50:6101", "socket://192.168.1.50:6101"),
    ("zebra.lan:631", "ipp://zebra.lan/ipp/print"),
    ("ipp://zebra.lan/ipp/print", "ipp://zebra.lan/ipp/print"),
])
def test_label_printer_address(address, expected):
    assert agent.full_address(address, "zpl") == expected


@pytest.mark.parametrize("kind, broken, models", [
    ("zpl", (), ["drv:///sample.drv/zebra.ppd"]),
    ("epl", (), ["drv:///sample.drv/zebraep2.ppd"]),
    ("cpcl", (), ["drv:///sample.drv/zebracpl.ppd"]),
    ("zpl", ("drv:///sample.drv/zebra.ppd",), ["drv:///sample.drv/zebra.ppd", "raw"]),
    ("label", (), ["raw"]),
])
def test_label_printer_on_linux(monkeypatch, capsys, kind, broken, models):
    tried = []

    def lpadmin(queue, uri, model):
        tried.append(model)
        assert uri == "socket://192.168.1.50:9100"
        return subprocess.CompletedProcess([], int(model in broken), "", "no such driver")
    monkeypatch.setattr(agent.platform, "system", lambda: "Linux")
    monkeypatch.setattr(agent.shutil, "which", lambda name: name)
    monkeypatch.setattr(agent, "run_lpadmin", lpadmin)
    assert agent.install_printer({"name": "Zebra", "printer_uri": "192.168.1.50", "kind": kind}) == "Zebra"
    assert tried == models
    assert ("without a driver" in capsys.readouterr().out) == (models[-1] == "raw")


def test_printer_types_match_the_server():
    from typing import get_args
    from app import main
    assert set(get_args(main.PrinterKind)) == {"office", *agent.LABEL_KINDS}

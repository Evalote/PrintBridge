import re
import sys
from pathlib import Path

CODE_RE = re.compile(r"^[0-9ACDEFGHJKMNPQRTUVWXY]{6}$")


def test_starts_with_zero_printers(client):
    assert client.get("/api/printers").json() == []
    assert client.get("/api/print-jobs/summary").json() == {"total": 0, "by_printer": []}


def test_create_gives_permanent_code(client):
    p = client.post("/api/printers", json={"name": "Front Desk", "printer_uri": "ipp://1.2.3.4/ipp/print"}).json()
    assert CODE_RE.match(p["quick_code"])
    assert client.get("/api/printers").json()[0]["quick_code"] == p["quick_code"]


def test_edit_and_blank_name_rejected(client):
    pid = client.post("/api/printers", json={"name": "A"}).json()["id"]
    r = client.patch(f"/api/printers/{pid}", json={"name": "B", "location": "Lobby"})
    assert r.json()["name"] == "B" and r.json()["location"] == "Lobby"
    assert client.patch(f"/api/printers/{pid}", json={"name": "  "}).status_code == 422
    assert client.patch("/api/printers/999", json={"name": "x"}).status_code == 404


def test_names_that_match_on_a_computer_are_refused(client):
    """Regression: the second printer silently replaced the first on computers."""
    first = client.post("/api/printers", json={"name": "HP 2nd floor"}).json()
    r = client.post("/api/printers", json={"name": "hp-2nd-floor"})
    assert r.status_code == 409 and "HP 2nd floor" in r.json()["detail"]
    other = client.post("/api/printers", json={"name": "HP 3rd floor"}).json()
    assert client.patch(f"/api/printers/{other['id']}", json={"name": "HP/2nd/floor"}).status_code == 409
    # The console sends the name along with every edit.
    assert client.patch(f"/api/printers/{first['id']}", json={"name": "HP 2nd floor", "location": "x"}).status_code == 200
    assert client.patch(f"/api/printers/{first['id']}", json={"name": "HP 2nd Floor"}).status_code == 200


def test_missing_name_is_refused(client):
    pid = client.post("/api/printers", json={"name": "A"}).json()["id"]
    assert client.post("/api/printers", json={"name": "  "}).status_code == 422
    assert client.patch(f"/api/printers/{pid}", json={"name": None}).status_code == 422


def test_server_and_agent_simplify_names_the_same_way(client):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
    import printbridge_agent as agent
    for name in ("Front Desk / 2nd Floor!", "Büro-Drucker", "__x__", "!!!", "A_b"):
        assert client.main.queue_name(name) == agent.sanitize_queue_name(name).casefold()


def test_regenerate_code_changes_it(client):
    p = client.post("/api/printers", json={"name": "A"}).json()
    new = client.post(f"/api/printers/{p['id']}/regenerate-code").json()["quick_code"]
    assert CODE_RE.match(new)
    assert client.post("/api/pair", json={"code": p["quick_code"], "device_name": "d"}).status_code in (404, 200)


def test_delete_printer_with_jobs_and_devices(client):
    """Regression: used to 500 on FOREIGN KEY when print_jobs existed."""
    p = client.post("/api/printers", json={"name": "A"}).json()
    dev = client.post("/api/pair", json={"code": p["quick_code"], "device_name": "pc"}).json()
    client.post("/api/print-jobs", json={"printer_id": p["id"], "device_id": dev["device_id"], "external_job_id": "1"})
    assert client.delete(f"/api/printers/{p['id']}").status_code == 200
    assert client.get("/api/printers").json() == []
    assert client.delete(f"/api/printers/{p['id']}").status_code == 404


def test_printer_type_is_stored_and_sent_to_computers(client):
    office = client.post("/api/printers", json={"name": "Office"}).json()
    label = client.post("/api/printers", json={"name": "Zebra", "kind": "zpl"}).json()
    assert (office["kind"], label["kind"]) == ("office", "zpl")
    paired = client.post("/api/pair", json={"code": label["quick_code"], "device_name": "PC"}).json()
    assert paired["printers"][0]["kind"] == "zpl"

    changed = client.patch(f"/api/printers/{label['id']}", json={"kind": "label"}).json()
    assert changed["kind"] == "label"
    # Leaving the type out keeps it.
    assert client.patch(f"/api/printers/{label['id']}", json={"location": "Dock"}).json()["kind"] == "label"
    for wrong in ("laser", None):
        assert client.patch(f"/api/printers/{label['id']}", json={"kind": wrong}).status_code == 422
    assert client.post("/api/printers", json={"name": "X", "kind": "laser"}).status_code == 422


def test_usb_port_is_refused_as_an_address(client):
    """Regression: USB001 was taken for a host name and the printer never printed."""
    r = client.post("/api/printers", json={"name": "Zebra", "printer_uri": " USB001 "})
    assert r.status_code == 422 and "USB001 is a port" in r.json()["detail"]
    pid = client.post("/api/printers", json={"name": "Zebra", "printer_uri": "usb-dock.lan"}).json()["id"]
    assert client.patch(f"/api/printers/{pid}", json={"printer_uri": "LPT1:"}).status_code == 422

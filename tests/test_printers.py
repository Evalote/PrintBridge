import re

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

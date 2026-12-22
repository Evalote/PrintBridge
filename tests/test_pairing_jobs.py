def _printer(client):
    return client.post("/api/printers", json={"name": "P", "printer_uri": "ipp://x/ipp/print"}).json()


def test_pair_is_unauthenticated_reusable_and_case_insensitive(client):
    p = _printer(client)
    a = client.post("/api/pair", json={"code": p["quick_code"].lower(), "device_name": "pc1", "os": "windows"})
    b = client.post("/api/pair", json={"code": p["quick_code"], "device_name": "pc2"})
    assert a.status_code == b.status_code == 200
    assert a.json()["device_id"] != b.json()["device_id"]  # code never "used up"
    assert a.json()["printers"][0]["printer_uri"] == "ipp://x/ipp/print"


def test_pair_invalid_code(client):
    assert client.post("/api/pair", json={"code": "ZZZZZZ", "device_name": "x"}).status_code == 404


def test_job_report_is_idempotent(client):
    p = _printer(client)
    body = {"printer_id": p["id"], "external_job_id": "42", "job_name": "doc"}
    assert client.post("/api/print-jobs", json=body).json()["recorded"] is True
    again = client.post("/api/print-jobs", json=body).json()
    assert again == {"recorded": False, "already_existed": True}
    s = client.get("/api/print-jobs/summary").json()
    assert s["total"] == 1 and s["by_printer"][0]["job_count"] == 1


def test_job_report_unknown_printer_or_device(client):
    p = _printer(client)
    assert client.post("/api/print-jobs", json={"printer_id": 999, "external_job_id": "1"}).status_code == 404
    assert client.post("/api/print-jobs", json={"printer_id": p["id"], "device_id": 999, "external_job_id": "1"}).status_code == 404

import time

def _printer(client):
    name = f"P{len(client.get('/api/printers').json())}"
    return client.post("/api/printers", json={"name": name, "printer_uri": "ipp://x/ipp/print"}).json()


def test_pair_is_unauthenticated_reusable_and_case_insensitive(client):
    p = _printer(client)
    a = client.post("/api/pair", json={"code": p["quick_code"].lower(), "device_name": "pc1", "os": "windows"})
    b = client.post("/api/pair", json={"code": p["quick_code"], "device_name": "pc2"})
    assert a.status_code == b.status_code == 200
    assert a.json()["device_id"] != b.json()["device_id"]  # code never "used up"
    assert a.json()["printers"][0]["printer_uri"] == "ipp://x/ipp/print"


def test_pair_invalid_code(client):
    assert client.post("/api/pair", json={"code": "ZZZZZZ", "device_name": "x"}).status_code == 404


def _pair(client, printer, key=None, name="pc"):
    return client.post("/api/pair", json={"code": printer["quick_code"], "device_name": name}, headers=_auth(key)).json()


def _auth(key):
    return {"Authorization": f"Bearer {key}"} if key else {}


def _report(client, printer_id, key, job="42", **extra):
    return client.post("/api/print-jobs", json={"printer_id": printer_id, "external_job_id": job, **extra}, headers=_auth(key))


def test_job_report_is_idempotent(client):
    p = _printer(client)
    key = _pair(client, p)["device_key"]
    assert _report(client, p["id"], key).json()["recorded"] is True
    assert _report(client, p["id"], key).json() == {"recorded": False, "already_existed": True}
    s = client.get("/api/print-jobs/summary").json()
    assert s["total"] == 1 and s["by_printer"][0]["job_count"] == 1


def test_job_report_needs_a_valid_key(client):
    p = _printer(client)
    _pair(client, p)
    for key in (None, "wrong"):
        r = _report(client, p["id"], key)
        assert r.status_code == 401 and "Pair it again" in r.json()["detail"]
    assert client.get("/api/print-jobs/summary").json()["total"] == 0


def test_job_report_only_for_own_printers_and_name(client):
    mine, other = _printer(client), _printer(client)
    me, them = _pair(client, mine, name="me"), _pair(client, other, name="them")
    assert _report(client, other["id"], me["device_key"]).status_code == 403
    assert _report(client, 999, me["device_key"]).status_code == 403
    # Claiming to be another computer has no effect.
    assert _report(client, mine["id"], me["device_key"], device_id=them["device_id"]).status_code == 200
    assert client.get("/api/print-jobs").json()[0]["device_name"] == "me"


def test_pairing_again_with_the_key_keeps_one_device(client):
    a, b = _printer(client), _printer(client)
    first = _pair(client, a)
    second = _pair(client, b, key=first["device_key"])
    assert second["device_id"] == first["device_id"] and second["device_key"] is None
    devices = client.get("/api/devices").json()
    assert len(devices) == 1 and len(devices[0]["printers"]) == 2


def test_revoked_computer_must_pair_again(client):
    p = _printer(client)
    d = _pair(client, p)
    assert client.post(f"/api/devices/{d['device_id']}/revoke").status_code == 200
    assert _report(client, p["id"], d["device_key"]).status_code == 401
    assert client.get("/api/devices").json()[0]["status"] == "revoked"
    again = _pair(client, p, key=d["device_key"])
    assert again["device_id"] != d["device_id"]
    assert _report(client, p["id"], again["device_key"]).status_code == 200
    assert client.post("/api/devices/999/revoke").status_code == 404


def test_only_admins_revoke_and_keys_are_never_shown(secured):
    admin, user_client = secured
    p = _printer(admin)
    d = _pair(admin, p)
    assert user_client().post(f"/api/devices/{d['device_id']}/revoke").status_code == 403
    assert "key_hash" not in admin.get("/api/devices").text
    with admin.main.db.get_db() as conn:
        assert d["device_key"] not in str([tuple(r) for r in conn.execute("SELECT * FROM devices")])


def test_device_paired_before_keys_existed(client):
    p = _printer(client)
    with client.main.db.get_db() as conn:
        conn.execute("INSERT INTO devices (name) VALUES ('old')")
        conn.execute("INSERT INTO device_printers VALUES (1, ?)", (p["id"],))
    assert client.get("/api/devices").json()[0]["status"] == "needs_pairing"
    assert _report(client, p["id"], None).status_code == 401


def test_same_job_number_on_two_computers_counts_twice(client):
    p = _printer(client)
    a, b = _pair(client, p, name="pc1"), _pair(client, p, name="pc2")
    # Even when both finish at the same moment.
    assert _report(client, p["id"], a["device_key"], completed_at=1000.0).json()["recorded"] is True
    assert _report(client, p["id"], b["device_key"], completed_at=1000.0).json()["recorded"] is True
    assert _report(client, p["id"], b["device_key"], completed_at=1000.0).json()["already_existed"] is True
    assert client.get("/api/print-jobs/summary").json()["total"] == 2
    assert {j["device_name"] for j in client.get("/api/print-jobs").json()} == {"pc1", "pc2"}


def test_pairing_a_computer_again_does_not_count_its_history_twice(client):
    p = _printer(client)
    old = _pair(client, p, name="pc1")
    _report(client, p["id"], old["device_key"], completed_at=1000.5)
    client.post(f"/api/devices/{old['device_id']}/revoke")
    new = _pair(client, p, name="pc1")
    assert _report(client, p["id"], new["device_key"], completed_at=1000.5).json()["already_existed"] is True
    # A later job that happens to get the same number is a different job.
    assert _report(client, p["id"], new["device_key"], completed_at=2000.0).json()["recorded"] is True
    assert client.get("/api/print-jobs/summary").json()["total"] == 2


def test_job_history_counts_recent_jobs_per_quarter_hour(client):
    printer = client.post("/api/printers", json={"name": "P"}).json()
    key = client.post("/api/pair", json={"code": printer["quick_code"], "device_name": "PC"}).json()["device_key"]
    slot = int(time.time()) // 900 * 900 - 1800
    for number, finished in enumerate((slot, slot + 899, slot + 900, slot - 40 * 86400)):
        client.post("/api/print-jobs", headers={"Authorization": f"Bearer {key}"},
                    json={"printer_id": printer["id"], "external_job_id": str(number), "completed_at": finished})
    assert client.get("/api/print-jobs/history").json() == [
        {"start": slot, "jobs": 2}, {"start": slot + 900, "jobs": 1}]
    assert client.get("/api/print-jobs/history?days=0").status_code == 422


def test_job_history_needs_a_login(secured):
    admin, user_client = secured
    assert user_client().get("/api/print-jobs/history").status_code == 200
    admin.cookies.clear()
    assert admin.get("/api/print-jobs/history").status_code == 401

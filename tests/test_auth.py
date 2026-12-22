"""Auth / roles. Mirrors the manual permission matrix verified during development."""


def test_open_until_first_account(client):
    assert client.get("/api/printers").status_code == 200
    assert client.post("/api/printers", json={"name": "A"}).status_code == 200
    assert client.get("/").status_code == 200  # no redirect


def test_first_account_forced_admin_then_login_enforced(client):
    r = client.post("/api/users", json={"email": "a@x.com", "password": "password1", "role": "user"}).json()
    assert r["role"] == "admin" and "password_hash" not in r
    assert client.get("/api/printers").status_code == 401
    assert client.get("/", follow_redirects=False).status_code in (302, 307)


def test_bad_password_and_short_password(client):
    assert client.post("/api/users", json={"email": "a@x.com", "password": "short"}).status_code == 422
    client.post("/api/users", json={"email": "a@x.com", "password": "password1"})
    assert client.post("/auth/login/local", json={"email": "a@x.com", "password": "nope"}).status_code == 401


def test_permission_matrix(secured):
    admin, user_client = secured
    bob = user_client()
    pid = admin.post("/api/printers", json={"name": "A"}).json()["id"]
    # reads allowed for regular users
    for path in ("/api/printers", "/api/drivers", "/api/devices", "/api/print-jobs", "/api/print-jobs/summary"):
        assert bob.get(path).status_code == 200, path
    # writes / admin data forbidden
    assert bob.post("/api/printers", json={"name": "B"}).status_code == 403
    assert bob.patch(f"/api/printers/{pid}", json={"name": "B"}).status_code == 403
    assert bob.delete(f"/api/printers/{pid}").status_code == 403
    assert bob.post(f"/api/printers/{pid}/regenerate-code").status_code == 403
    assert bob.get("/api/users").status_code == 403
    assert bob.post("/api/users", json={"email": "c@x.com", "password": "password1"}).status_code == 403


def test_users_endpoint_never_leaks_hashes(secured):
    admin, _ = secured
    users = admin.get("/api/users").json()
    assert len(users) == 2 and all("password_hash" not in u for u in users)


def test_admin_html_hides_admin_tabs_from_regular_user(secured):
    admin, user_client = secured
    bob = user_client()
    assert "id=\"lu-email\"" in admin.get("/").text
    assert "id=\"lu-email\"" not in bob.get("/").text


def test_last_admin_protected(secured):
    admin, _ = secured
    users = {u["email"]: u for u in admin.get("/api/users").json()}
    aid = users["admin@example.com"]["id"]
    assert admin.post(f"/api/users/{aid}/role", json={"role": "user"}).status_code == 400
    assert admin.delete(f"/api/users/{aid}").status_code == 400
    # promote bob, then demoting the original admin is allowed
    bid = users["bob@example.com"]["id"]
    assert admin.post(f"/api/users/{bid}/role", json={"role": "admin"}).status_code == 200
    assert admin.post(f"/api/users/{aid}/role", json={"role": "user"}).status_code == 200


def test_pair_and_job_report_stay_open_when_locked_down(secured):
    admin, _ = secured
    p = admin.post("/api/printers", json={"name": "A"}).json()
    from fastapi.testclient import TestClient
    anon = TestClient(admin.main.app)
    assert anon.get("/api/printers").status_code == 401
    d = anon.post("/api/pair", json={"code": p["quick_code"], "device_name": "pc"})
    assert d.status_code == 200
    assert anon.post("/api/print-jobs", json={"printer_id": p["id"], "external_job_id": "1"}).status_code == 200
    assert anon.get("/device").status_code == 200

"""Auth / roles. Mirrors the manual permission matrix verified during development."""
import os

import pytest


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


def test_agent_needs_no_login_when_locked_down(secured):
    admin, _ = secured
    p = admin.post("/api/printers", json={"name": "A"}).json()
    from fastapi.testclient import TestClient
    anon = TestClient(admin.main.app)
    assert anon.get("/api/printers").status_code == 401
    d = anon.post("/api/pair", json={"code": p["quick_code"], "device_name": "pc"})
    assert d.status_code == 200
    assert anon.post("/api/print-jobs", json={"printer_id": p["id"], "external_job_id": "1"},
                     headers={"Authorization": f"Bearer {d.json()['device_key']}"}).status_code == 200
    assert anon.get("/device").status_code == 200


def _user_id(admin, email):
    return next(u["id"] for u in admin.get("/api/users").json() if u["email"] == email)


def test_deleted_admin_session_stops_working_immediately(secured):
    admin, user_client = secured
    bob = user_client()
    bid = _user_id(admin, "bob@example.com")
    assert admin.post(f"/api/users/{bid}/role", json={"role": "admin"}).status_code == 200
    bob.post("/auth/login/local", json={"email": "bob@example.com", "password": "bobpass123"})
    assert bob.post("/api/printers", json={"name": "A"}).status_code == 200

    assert admin.delete(f"/api/users/{bid}").status_code == 200
    assert bob.post("/api/printers", json={"name": "B"}).status_code == 401
    assert bob.get("/api/printers").status_code == 401
    # The pages must agree with each other, or the browser loops between them.
    assert bob.get("/", follow_redirects=False).headers["location"] == "/login"
    assert bob.get("/login", follow_redirects=False).status_code == 200

    # A new account with the same email doesn't revive the old session.
    admin.post("/api/users", json={"email": "bob@example.com", "password": "bobpass123", "role": "admin"})
    assert bob.get("/api/printers").status_code == 401


def test_role_change_applies_to_existing_session(secured):
    admin, user_client = secured
    bob = user_client()
    bid = _user_id(admin, "bob@example.com")
    assert bob.post("/api/printers", json={"name": "A"}).status_code == 403
    admin.post(f"/api/users/{bid}/role", json={"role": "admin"})
    assert bob.post("/api/printers", json={"name": "A"}).status_code == 200
    assert "id=\"lu-email\"" in bob.get("/").text

    admin.post(f"/api/users/{bid}/role", json={"role": "user"})
    assert bob.post("/api/printers", json={"name": "B"}).status_code == 403
    assert bob.get("/api/printers").status_code == 200
    assert "id=\"lu-email\"" not in bob.get("/").text


def test_session_from_another_database_is_rejected(secured):
    """Same SESSION_SECRET_KEY, fresh database: user id 1 is now someone else."""
    admin, _ = secured
    with admin.main.db.get_db() as conn:
        user = dict(conn.execute("SELECT * FROM users WHERE email = 'admin@example.com'").fetchone())
        conn.execute("DELETE FROM users WHERE id = ?", (user["id"],))
        conn.execute("INSERT INTO users (id, email, provider, provider_subject, role) VALUES (?, ?, 'local', 'x', 'admin')",
                     (user["id"], user["email"]))
    assert admin.get("/api/users").status_code == 401


# ---------- Staying signed in after a restart ----------

NO_KEY = {"SESSION_SECRET_KEY": ""}


def _signed_in(make_client):
    c = make_client(env=NO_KEY)
    c.post("/api/users", json={"username": "admin", "password": "adminpass1"})
    assert c.post("/auth/login/local", json={"username": "admin", "password": "adminpass1"}).status_code == 200
    return c


def _restarted(make_client, before, env=NO_KEY):
    after = make_client(env=env)
    after.cookies.update(before.cookies)
    return after


def test_a_restart_keeps_people_signed_in(make_client, tmp_path):
    before = _signed_in(make_client)
    key_file = tmp_path / "session_key"
    assert len(key_file.read_text()) == 64
    if os.name == "posix":
        assert key_file.stat().st_mode & 0o777 == 0o600
    assert _restarted(make_client, before).get("/api/users").status_code == 200

    key_file.unlink()  # the documented way to sign everyone out
    assert _restarted(make_client, before).get("/api/users").status_code == 401


def test_the_environment_goes_before_the_key_file(make_client, tmp_path):
    before = _signed_in(make_client)
    assert _restarted(make_client, before, {"SESSION_SECRET_KEY": "x" * 64}).get("/api/users").status_code == 401
    (tmp_path / "session_key").unlink()
    make_client(env={"SESSION_SECRET_KEY": "x" * 64})
    assert not (tmp_path / "session_key").exists()


@pytest.mark.parametrize("damaged", [b"", b"short\n", b"\xff" * 64])
def test_a_damaged_key_file_is_never_used(make_client, tmp_path, damaged):
    (tmp_path / "session_key").write_bytes(damaged)
    c = _signed_in(make_client)
    assert len(c.main.session_secret) == 64 and c.get("/api/users").status_code == 200


def test_the_server_starts_when_the_key_cannot_be_kept(make_client, tmp_path):
    (tmp_path / "session_key").mkdir()
    assert _signed_in(make_client).get("/api/users").status_code == 200

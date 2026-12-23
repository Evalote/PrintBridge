"""Add-ons, and what happens to a server that used the Google or Microsoft
sign-in that was built in until version 0.1.0."""
import getpass
import sys

import pytest

from conftest import _fresh_app

# What a sign-in add-on looks like: it signs everyone in as the same person.
ADDON = '''
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from app import addons, auth, database

router = APIRouter()

@router.get("/auth/login/badge")
def login(request: Request):
    with database.get_db() as conn:
        conn.execute("""INSERT OR IGNORE INTO users (email, name, provider, provider_subject, role)
                        VALUES ('badge@example.com', 'Badge', 'badge', '1', 'admin')""")
        user = dict(conn.execute("SELECT * FROM users WHERE provider = 'badge'").fetchone())
    auth.start_session(request, user)
    return RedirectResponse("/")

def register(app):
    app.include_router(router)
    addons.sign_in_methods.append(addons.SignInMethod("badge", "a badge", "Staff badges", "users"))
'''
OLD_SETTINGS = {"GOOGLE_CLIENT_ID": "x", "GOOGLE_CLIENT_SECRET": "y"}


@pytest.fixture
def badge_client(make_client, tmp_path, monkeypatch):
    folder = tmp_path / "addon"
    folder.mkdir()
    (folder / "badge_addon.py").write_text(ADDON)
    monkeypatch.syspath_prepend(str(folder))
    return make_client(env={"PRINTBRIDGE_ADDONS": "badge_addon"})


def _add_google_admin(client):
    with client.main.db.get_db() as conn:
        conn.execute("""INSERT INTO users (email, name, provider, provider_subject, role)
                        VALUES ('Ada@example.com', 'Ada', 'google', 'sub-1', 'admin')""")


def test_an_addon_can_add_a_way_to_sign_in(badge_client):
    c = badge_client
    assert c.get("/api/printers").status_code == 401
    assert "Sign in with a badge" in c.get("/login").text
    assert c.get("/api/client/info").json()["providers"] == ["badge"]
    assert c.get("/auth/login/badge").status_code == 200
    assert c.get("/api/users").json()[0]["provider"] == "badge"
    assert "Staff badges" in c.get("/").text


def test_an_addon_that_is_missing_stops_the_server(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="'not_there', but it isn't installed"):
        _fresh_app(tmp_path, monkeypatch, {"PRINTBRIDGE_ADDONS": "not_there"})


def test_google_and_microsoft_are_not_offered(client):
    for page in ("/", "/login"):
        text = client.get(page).text
        assert "Google" not in text and "Microsoft 365" not in text
    assert client.get("/api/client/info").json()["providers"] == []
    assert client.get("/auth/login/google").status_code == 404


def test_old_sso_settings_do_not_open_the_console(make_client):
    """Without an account yet, only those settings made sign-in required."""
    c = make_client(env=OLD_SETTINGS)
    assert c.get("/api/printers").status_code == 401
    assert c.post("/api/users", json={"email": "x@example.com", "password": "password1"}).status_code == 401
    assert "No admin can sign in" in c.get("/login").text
    c.main.auth.set_local_admin("ada@example.com", "password1")
    assert "No admin can sign in" not in c.get("/login").text


def test_a_server_with_only_sso_accounts_stays_closed_and_can_be_recovered(client, monkeypatch, capsys):
    _add_google_admin(client)
    assert client.get("/api/printers").status_code == 401
    assert client.post("/api/printers", json={"name": "A"}).status_code == 401
    assert "No admin can sign in" in client.get("/login").text

    from app import serve
    monkeypatch.setattr(sys, "argv", ["printbridge-server", "--set-admin", "ada@example.com"])
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "password1")
    with pytest.raises(SystemExit) as stopped:
        serve.main()
    assert not stopped.value.code
    assert "password1" not in capsys.readouterr().out

    assert client.post("/auth/login/local", json={"email": "ada@example.com", "password": "password1"}).status_code == 200
    users = client.get("/api/users").json()
    assert [(u["name"], u["provider"], u["role"]) for u in users] == [("Ada", "local", "admin")]


def test_set_admin_refuses_a_short_password_and_changes_nothing(client):
    _add_google_admin(client)
    for email in ("ada@example.com", "new@example.com"):
        with pytest.raises(ValueError, match="at least 8"):
            client.main.auth.set_local_admin(email, "short")
    with client.main.db.get_db() as conn:
        assert [r["provider"] for r in conn.execute("SELECT * FROM users")] == ["google"]


def test_the_last_admin_who_can_sign_in_is_protected(secured):
    """An admin left over from Google sign-in doesn't count."""
    admin, _ = secured
    _add_google_admin(admin)
    ids = {u["email"]: u["id"] for u in admin.get("/api/users").json()}
    r = admin.post(f"/api/users/{ids['admin@example.com']}/role", json={"role": "user"})
    assert r.status_code == 400 and "who can sign in" in r.json()["detail"]
    assert admin.delete(f"/api/users/{ids['admin@example.com']}").status_code == 400
    assert admin.delete(f"/api/users/{ids['Ada@example.com']}").status_code == 200

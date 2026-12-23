"""Usernames, changing accounts, and password resets by email."""
import re
import sys

import pytest
from fastapi.testclient import TestClient

MAIL = {"PRINTBRIDGE_SMTP_HOST": "mail.example.com", "PRINTBRIDGE_SMTP_FROM": "printers@example.com",
        "PRINTBRIDGE_PUBLIC_URL": "http://print.lan:8000/"}


def _login(client, username, password):
    return client.post("/auth/login/local", json={"username": username, "password": password}).status_code


def _anyone(client):
    return TestClient(client.main.app, base_url="http://testserver")


@pytest.fixture
def office(make_client, monkeypatch):
    """An admin who is signed in, bob with an email and carol without one.
    Emails end up in the `sent` list."""
    c = make_client(env=MAIL)
    c.post("/api/users", json={"username": "admin", "password": "adminpass1"})
    assert _login(c, "admin", "adminpass1") == 200
    for body in ({"username": "bob", "password": "bobpass123", "email": "bob@example.com"},
                 {"username": "carol", "password": "carolpass1"}):
        assert c.post("/api/users", json=body).status_code == 200
    c.sent = []
    monkeypatch.setattr(c.main.mailer, "send", lambda to, subject, email: c.sent.append((to, subject, email.plain())))
    return c


def _id(client, username):
    return next(u["id"] for u in client.get("/api/users").json() if u["username"] == username)


def _ask(client, username):
    return client.post("/auth/password-reset/request", json={"username": username})


def _token(client):
    return re.search(r"http://print\.lan:8000/reset-password#(\S+)", client.sent[-1][2]).group(1)


# ---------- Usernames ----------

def test_an_account_needs_only_a_username_and_password(client):
    r = client.post("/api/users", json={"username": " Billy ", "password": "password1"}).json()
    assert (r["username"], r["email"], r["name"], r["role"]) == ("billy", None, "billy", "admin")
    assert client.get("/api/printers").status_code == 401
    assert _login(client, "BILLY", "password1") == 200
    assert client.get("/api/client/me").json() == {"name": "billy", "username": "billy", "email": None}
    assert "billy" in client.get("/").text


def test_username_and_email_both_sign_in(office):
    assert _login(_anyone(office), "bob", "bobpass123") == 200
    assert _login(_anyone(office), "Bob@Example.com", "bobpass123") == 200


@pytest.mark.parametrize("body", [
    {}, {"username": "x"}, {"username": "two words"}, {"username": "bob@example.com"}, {"username": "a" * 51},
    {"username": "dave", "email": "not an address"}, {"username": "BOB"}, {"username": "dave", "email": "BOB@example.com"},
])
def test_unusable_or_taken_names_are_refused(office, body):
    r = office.post("/api/users", json={"password": "password1", **body})
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)


# ---------- Changing an account ----------

def test_admin_can_change_an_account(office):
    bob = _id(office, "bob")
    r = office.patch(f"/api/users/{bob}", json={"username": "robert", "name": "Robert", "email": ""})
    assert (r.json()["username"], r.json()["name"], r.json()["email"]) == ("robert", "Robert", None)
    assert _login(_anyone(office), "robert", "bobpass123") == 200
    for body in ({"username": ""}, {"username": "carol"}, {"password": "short"}, {"email": "nope"}):
        assert office.patch(f"/api/users/{bob}", json=body).status_code == 422
    assert office.patch("/api/users/999", json={"name": "x"}).status_code == 404
    assert _login(_anyone(office), "robert", "bobpass123") == 200


def test_only_admins_can_change_accounts_and_send_test_messages(office):
    bob = _anyone(office)
    _login(bob, "bob", "bobpass123")
    assert bob.patch(f"/api/users/{_id(office, 'bob')}", json={"username": "x1"}).status_code == 403
    assert bob.post("/api/email/test", json={"to": "x@example.com"}).status_code == 403


def test_accounts_from_an_addon_cannot_be_edited(office):
    with office.main.db.get_db() as conn:
        user_id = conn.execute("""INSERT INTO users (email, provider, provider_subject)
                                  VALUES ('g@example.com', 'google', 's')""").lastrowid
    assert office.patch(f"/api/users/{user_id}", json={"password": "password1"}).status_code == 422


def test_a_new_password_signs_out_other_browsers(office):
    bob, other_admin = _anyone(office), _anyone(office)
    _login(bob, "bob", "bobpass123")
    _login(other_admin, "admin", "adminpass1")
    office.patch(f"/api/users/{_id(office, 'bob')}", json={"password": "newpass123"})
    assert bob.get("/api/printers").status_code == 401
    office.patch(f"/api/users/{_id(office, 'admin')}", json={"password": "newpass123"})
    assert other_admin.get("/api/printers").status_code == 401
    assert office.get("/api/users").status_code == 200  # the browser that changed it stays signed in


def _change_own(client, current, new):
    return client.post("/api/account/password", json={"current_password": current, "new_password": new})


def test_people_can_change_their_own_password(office):
    bob, phone = _anyone(office), _anyone(office)
    _login(bob, "bob", "bobpass123")
    _login(phone, "bob", "bobpass123")
    _ask(office, "bob")
    for current, new in (("wrong", "brandnew12"), ("bobpass123", "short"), ("bobpass123", "bobpass123")):
        r = _change_own(bob, current, new)
        assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    assert phone.get("/api/printers").status_code == 200  # nothing changed yet
    assert _change_own(bob, "bobpass123", "brandnew12").json() == {"success": True}
    assert bob.get("/api/printers").status_code == 200  # the browser that changed it stays signed in
    assert phone.get("/api/printers").status_code == 401
    assert _login(_anyone(office), "bob", "bobpass123") == 401
    assert _login(_anyone(office), "bob", "brandnew12") == 200
    assert _login(_anyone(office), "carol", "carolpass1") == 200
    r = office.post("/auth/password-reset", json={"token": _token(office), "password": "password1"})
    assert r.status_code == 400  # an older reset link stops working


def test_changing_your_own_password_needs_an_account(office):
    assert _change_own(_anyone(office), "bobpass123", "brandnew12").status_code == 401


def test_changing_a_password_on_an_open_server(client):
    assert _change_own(client, "x", "brandnew12").status_code == 409


def test_an_addon_account_has_no_password_to_change(office):
    with office.main.db.get_db() as conn:
        conn.execute("UPDATE users SET provider = 'google' WHERE username = 'admin'")
    assert _change_own(office, "adminpass1", "brandnew12").status_code == 422
    assert 'id="password-form"' not in office.get("/").text


def test_guessing_the_current_password_is_limited(office):
    bob = _anyone(office)
    _login(bob, "bob", "bobpass123")
    assert [_change_own(bob, "bobpass123", "short").status_code for _ in range(12)] == [422] * 12  # not a guess
    assert [_change_own(bob, f"guess{i}", "brandnew12").status_code for i in range(11)] == [422] * 10 + [429]
    assert _change_own(bob, "bobpass123", "brandnew12").status_code == 429
    assert _change_own(office, "adminpass1", "brandnew12").status_code == 200  # other people aren't affected


def test_secrets_never_leave_the_server(office):
    _ask(office, "bob")
    bob = _id(office, "bob")
    for answer in (office.get("/api/users"), office.patch(f"/api/users/{bob}", json={"name": "B"}),
                   office.post(f"/api/users/{bob}/role", json={"role": "user"})):
        assert not re.search("password_hash|session_stamp|reset_", answer.text)


def test_set_admin_accepts_a_username(client, monkeypatch, capsys):
    import getpass
    from app import serve
    monkeypatch.setattr(sys, "argv", ["printbridge-server", "--set-admin", "Billy"])
    for password in ("password1", "password2"):  # creates it, then changes the password
        monkeypatch.setattr(getpass, "getpass", lambda prompt: password)
        with pytest.raises(SystemExit) as stopped:
            serve.main()
        assert not stopped.value.code
        assert _login(client, "billy", password) == 200
    assert _login(client, "billy", "password1") == 401


# ---------- Password reset ----------

def test_reset_link_works_once_and_signs_out_everywhere(office):
    bob = _anyone(office)
    _login(bob, "bob", "bobpass123")
    assert _ask(_anyone(office), "BOB").status_code == 200
    assert office.sent[0][0] == ["bob@example.com"]
    token = _token(office)
    use = lambda password: _anyone(office).post("/auth/password-reset", json={"token": token, "password": password})
    assert use("short").status_code == 422
    assert _login(_anyone(office), "bob", "bobpass123") == 200  # nothing changed yet
    assert use("brandnew12").status_code == 200
    assert use("another123").status_code == 400
    assert bob.get("/api/printers").status_code == 401
    assert _login(_anyone(office), "bob", "bobpass123") == 401
    assert _login(_anyone(office), "bob", "brandnew12") == 200


def test_the_answer_does_not_show_which_accounts_exist(office):
    with office.main.db.get_db() as conn:
        conn.execute("""INSERT INTO users (email, provider, provider_subject) VALUES ('g@example.com', 'google', 's')""")
    answers = {(r.status_code, r.text) for r in map(lambda name: _ask(office, name),
                                                     ("bob", "bob@example.com", "carol", "nobody", "g@example.com"))}
    assert len(answers) == 1
    assert [to for to, *_ in office.sent] == [["bob@example.com"]] * 2


def test_expired_replaced_and_outdated_links_are_refused(office):
    use = lambda token: office.post("/auth/password-reset", json={"token": token, "password": "brandnew12"}).status_code
    _ask(office, "bob")
    first = _token(office)
    _ask(office, "bob")
    assert use(first) == 400  # only the newest works
    with office.main.db.get_db() as conn:
        conn.execute("UPDATE users SET reset_expires_at = 1 WHERE username = 'bob'")
    assert use(_token(office)) == 400
    _ask(office, "bob")
    office.patch(f"/api/users/{_id(office, 'bob')}", json={"email": "bob@new.example"})
    assert use(_token(office)) == 400
    assert use("") == 400


def test_the_link_ignores_the_address_in_the_request(office):
    """Otherwise anyone could make the server mail out links to their own site."""
    office.post("/auth/password-reset/request", json={"username": "bob"},
                headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"})
    assert "evil" not in office.sent[0][2]


def test_reset_requests_and_guesses_are_limited(office):
    assert [_ask(office, "bob").status_code for _ in range(4)] == [200, 200, 200, 429]
    assert [_ask(office, f"user{i}").status_code for i in range(7)] == [200] * 6 + [429]
    guesses = [office.post("/auth/password-reset", json={"token": "x", "password": "password1"}).status_code
               for _ in range(51)]
    assert guesses[-2:] == [400, 429]


@pytest.mark.parametrize("missing", ["PRINTBRIDGE_SMTP_HOST", "PRINTBRIDGE_PUBLIC_URL"])
def test_without_email_people_are_sent_to_an_admin(make_client, missing):
    c = make_client(env={**MAIL, missing: ""})
    c.post("/api/users", json={"username": "bob", "email": "bob@example.com", "password": "bobpass123"})
    assert _ask(c, "bob").status_code == 409
    assert "ask an admin" in c.get("/forgot-password").text
    assert c.get("/api/client/info").json()["password_reset"] is False


def test_a_mail_server_that_is_down_does_not_break_the_request(make_client):
    c = make_client(env={**MAIL, "PRINTBRIDGE_SMTP_HOST": "127.0.0.1", "PRINTBRIDGE_SMTP_PORT": "9"})
    c.post("/api/users", json={"username": "bob", "email": "bob@example.com", "password": "bobpass123"})
    assert _ask(c, "bob").status_code == 200

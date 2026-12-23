"""Sending email, against a small mail server on this computer."""
import base64
import email
import os
import socketserver
import threading
from email.header import decode_header, make_header

import pytest


class FakeMailServer(socketserver.ThreadingTCPServer):
    """Speaks just enough SMTP. Refuses any address that starts with "bad"."""
    allow_reuse_address = daemon_threads = True

    def __init__(self):
        self.messages, self.logins = [], []
        super().__init__(("127.0.0.1", 0), Session)


class Session(socketserver.StreamRequestHandler):
    def handle(self):
        say = lambda line: self.wfile.write(line.encode() + b"\r\n")
        say("220 test")
        while line := self.rfile.readline().decode().strip():
            command = line.split(":")[0].split()[0].upper()
            if command == "EHLO":
                say("250-test")
                say("250 AUTH PLAIN")
            elif command == "AUTH":
                login = base64.b64decode(line.split()[2]).decode().split("\0")[1:]
                self.server.logins.append(login)
                say("235 ok" if login[1] == "right" else "535 no")
            elif command == "RCPT":
                say("550 no such person" if "<bad" in line else "250 ok")
            elif command == "DATA":
                say("354 go on")
                data = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    data += part
                self.server.messages.append(email.message_from_bytes(data))
                say("250 ok")
            elif command == "QUIT":
                return say("221 bye")
            else:
                say("250 ok")


@pytest.fixture
def mailer(client):
    return client.main.mailer


@pytest.fixture
def mail_server():
    server = FakeMailServer()
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def smtp(mailer, mail_server, monkeypatch):
    server = mail_server
    for name, value in {"HOST": "127.0.0.1", "PORT": server.server_address[1], "SECURITY": "none",
                        "USERNAME": "printers@example.com", "PASSWORD": "right"}.items():
        monkeypatch.setenv(f"PRINTBRIDGE_SMTP_{name}", str(value))
    monkeypatch.delenv("PRINTBRIDGE_SMTP_FROM", raising=False)
    return server


def test_each_address_gets_its_own_message(mailer, smtp):
    assert mailer.is_configured()
    mailer.send(["a@example.com", "b@example.com"], "Printer offline", "Café printer\n")
    assert [m["To"] for m in smtp.messages] == ["a@example.com", "b@example.com"]
    assert smtp.messages[0]["From"] == "printers@example.com"
    assert smtp.messages[0].get_payload(decode=True).decode().strip() == "Café printer"
    assert smtp.logins == [["printers@example.com", "right"]]


def test_a_refused_address_does_not_stop_the_others(mailer, smtp):
    with pytest.raises(mailer.MailError, match="bad@example.com: the mail server refused the address"):
        mailer.send(["bad@example.com", "x@example.com\nBcc: y@example.com", "b@example.com"], "S", "B")
    assert [m["To"] for m in smtp.messages] == ["b@example.com"]


def test_problems_are_explained_without_the_password(mailer, smtp, monkeypatch):
    monkeypatch.setenv("PRINTBRIDGE_SMTP_PASSWORD", "wrong-secret")
    with pytest.raises(mailer.MailError, match="refused the username or password") as failed:
        mailer.send(["a@example.com"], "S", "B")
    assert "wrong-secret" not in str(failed.value) and "wrong-secret" not in str(mailer.status())
    monkeypatch.setenv("PRINTBRIDGE_SMTP_SECURITY", "starttls")  # which this server doesn't offer
    with pytest.raises(mailer.MailError, match="PRINTBRIDGE_SMTP_SECURITY"):
        mailer.send(["a@example.com"], "S", "B")
    assert smtp.messages == []
    monkeypatch.setenv("PRINTBRIDGE_SMTP_PORT", "abc")
    with pytest.raises(mailer.MailError, match="must be a number"):
        mailer.send(["a@example.com"], "S", "B")


def test_nothing_is_sent_without_settings(mailer, monkeypatch):
    for name in ("HOST", "FROM", "USERNAME"):
        monkeypatch.delenv(f"PRINTBRIDGE_SMTP_{name}", raising=False)
    assert mailer.status() == {"state": "off"}
    with pytest.raises(mailer.MailError, match="isn't set up"):
        mailer.send(["a@example.com"], "S", "B")
    monkeypatch.setenv("PRINTBRIDGE_SMTP_HOST", "mail.example.com")
    assert mailer.status() == {"state": "no_sender"}


@pytest.mark.parametrize("url, used", [
    ("http://192.168.1.10:8000/", "http://192.168.1.10:8000"), ("https://print.example.com", "https://print.example.com"),
    ("192.168.1.10:8000", None), ("javascript:alert(1)", None), ("http://[", None), ("", None)])
def test_only_a_web_address_is_used_for_links(mailer, monkeypatch, url, used):
    monkeypatch.setenv("PRINTBRIDGE_PUBLIC_URL", url)
    assert mailer.public_url() == used


GOOD = {"host": "127.0.0.1", "security": "none", "username": "printers@example.com", "password": "right"}


def test_set_up_in_the_console(secured, mail_server):
    admin, user_client = secured
    mail = {**GOOD, "port": mail_server.server_address[1]}
    answer = admin.put("/api/settings/mail", json=mail)
    assert answer.status_code == 200, answer.text
    assert answer.json()["mail"]["sender"] == "printers@example.com" and answer.json()["mail"]["state"] == "no_links"
    assert admin.post("/api/email/test", json={"to": "a@example.com"}).status_code == 200
    assert mail_server.logins == [["printers@example.com", "right"]]

    # The password never comes back, and isn't in the database.
    mailer = admin.main.mailer
    assert "right" not in str(answer.json()["mail"]) and answer.json()["mail"]["password_saved"]
    assert mailer.PASSWORD_FILE.read_text() == "right"
    assert "right" not in str(admin.main.settings.load())
    if os.name == "posix":
        assert mailer.PASSWORD_FILE.stat().st_mode & 0o777 == 0o600

    for call in (user_client().get("/api/settings"), user_client().put("/api/settings/mail", json=mail)):
        assert call.status_code == 403

    # Without a password, only details that don't decide where it goes can change.
    kept = {**mail, "password": "", "sender": "other@example.com"}
    assert admin.put("/api/settings/mail", json=kept).status_code == 200
    for change in ({"host": "evil.example.com"}, {"port": 26}, {"security": "starttls"}, {"username": "x"}):
        refused = admin.put("/api/settings/mail", json={**kept, **change})
        assert refused.status_code == 422 and "password again" in refused.json()["detail"], change
    assert mailer.public_config()["host"] == "127.0.0.1" and mailer.public_config()["sender"] == "other@example.com"

    assert admin.delete("/api/settings/mail").json()["mail"]["state"] == "off"
    assert not mailer.PASSWORD_FILE.exists()


@pytest.mark.parametrize("change", [{"host": "smtp.example.com:587"}, {"host": "http://x/"}, {"host": ""},
                                    {"sender": "nobody"}, {"password": ""}, {"port": 0}, {"security": "tls"},
                                    {"username": "name", "sender": ""}])
def test_wrong_mail_settings_are_refused(secured, change):
    assert secured[0].put("/api/settings/mail", json={**GOOD, **change}).status_code == 422
    assert not secured[0].main.mailer.is_configured() and not secured[0].main.mailer.PASSWORD_FILE.exists()


def test_environment_goes_before_the_console(secured, monkeypatch):
    admin, _ = secured
    admin.put("/api/settings/mail", json=GOOD)
    monkeypatch.setenv("PRINTBRIDGE_SMTP_HOST", "mail.example.com")
    monkeypatch.setenv("PRINTBRIDGE_SMTP_FROM", "env@example.com")
    monkeypatch.setenv("PRINTBRIDGE_PUBLIC_URL", "http://env.lan")
    admin.patch("/api/settings", json={"public_url": "http://console.lan"})
    current = admin.get("/api/settings").json()
    assert current["mail"]["host"] == "mail.example.com" and current["mail"]["sender"] == "env@example.com"
    assert current["public_url"] == "http://env.lan"
    assert "on the server" in admin.put("/api/settings/mail", json=GOOD).json()["detail"]
    assert "PRINTBRIDGE_SMTP_" in admin.get("/").text


def test_a_lost_password_file_is_explained(secured):
    admin, _ = secured
    admin.put("/api/settings/mail", json=GOOD)
    admin.main.mailer.PASSWORD_FILE.unlink()
    assert "Enter it again" in admin.post("/api/email/test", json={"to": "a@example.com"}).json()["detail"]


def test_organization_and_logo_are_in_emails(mailer, smtp, client):
    client.main.settings.save({"organization_name": "Café <b>School</b>"})
    client.main.settings.save_logo(b"\x89PNG\r\n\x1a\nlogo")
    mailer.send(["a@example.com"], "S", "Open <this>:\nhttp://print.lan/reset#a_b-c\n")
    [message] = smtp.messages
    assert str(make_header(decode_header(message["From"]))) == "Café <b>School</b> <printers@example.com>"
    plain, page, logo = [p.get_payload(decode=True) for p in message.walk() if not p.is_multipart()]
    assert "http://print.lan/reset#a_b-c" in plain.decode()
    assert '<a href="http://print.lan/reset#a_b-c">' in page.decode()
    assert "&lt;this&gt;" in page.decode() and "<b>" not in page.decode()
    assert logo == b"\x89PNG\r\n\x1a\nlogo"

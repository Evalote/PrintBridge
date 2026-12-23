"""Sending email, against a small mail server on this computer."""
import base64
import email
import socketserver
import threading

import pytest

from app import mailer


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
def smtp(monkeypatch):
    server = FakeMailServer()
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    for name, value in {"HOST": "127.0.0.1", "PORT": server.server_address[1], "SECURITY": "none",
                        "USERNAME": "printers@example.com", "PASSWORD": "right"}.items():
        monkeypatch.setenv(f"PRINTBRIDGE_SMTP_{name}", str(value))
    monkeypatch.delenv("PRINTBRIDGE_SMTP_FROM", raising=False)
    yield server
    server.shutdown()
    server.server_close()


def test_each_address_gets_its_own_message(smtp):
    assert mailer.is_configured()
    mailer.send(["a@example.com", "b@example.com"], "Printer offline", "Café printer\n")
    assert [m["To"] for m in smtp.messages] == ["a@example.com", "b@example.com"]
    assert smtp.messages[0]["From"] == "printers@example.com"
    assert smtp.messages[0].get_payload(decode=True).decode().strip() == "Café printer"
    assert smtp.logins == [["printers@example.com", "right"]]


def test_a_refused_address_does_not_stop_the_others(smtp):
    with pytest.raises(mailer.MailError, match="bad@example.com: the mail server refused the address"):
        mailer.send(["bad@example.com", "x@example.com\nBcc: y@example.com", "b@example.com"], "S", "B")
    assert [m["To"] for m in smtp.messages] == ["b@example.com"]


def test_problems_are_explained_without_the_password(smtp, monkeypatch):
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


def test_nothing_is_sent_without_settings(monkeypatch):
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
def test_only_a_web_address_is_used_for_links(monkeypatch, url, used):
    monkeypatch.setenv("PRINTBRIDGE_PUBLIC_URL", url)
    assert mailer.public_url() == used

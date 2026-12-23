"""
Outgoing email, for password resets and notifications.

The settings are environment variables only: the password is a secret, so it
doesn't go in the database. They are read when they are needed. Without
PRINTBRIDGE_SMTP_HOST and a sender address, the server sends no email.
"""

import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from urllib.parse import urlsplit

TIMEOUT = 15
DEFAULT_PORTS = {"starttls": 587, "ssl": 465, "none": 25}


class MailError(Exception):
    """An email couldn't be sent. The message can be shown to an admin."""


def _setting(name: str) -> str:
    return os.environ.get(f"PRINTBRIDGE_{name}", "").strip()


def _sender() -> str:
    # Most mail services use the email address as the username.
    username = _setting("SMTP_USERNAME")
    return _setting("SMTP_FROM") or (username if "@" in username else "")


def _security() -> str:
    return _setting("SMTP_SECURITY").lower() or ("ssl" if _setting("SMTP_PORT") == "465" else "starttls")


def is_configured() -> bool:
    return bool(_setting("SMTP_HOST") and _sender())


def public_url() -> str | None:
    """This server's address for links in emails, without a slash at the end. It
    has to be set: the address in a web request can be made up by whoever sends
    it, and a password reset link must not lead to their server."""
    url = _setting("PUBLIC_URL").rstrip("/")
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return url if parts.scheme in ("http", "https") and parts.netloc else None


def can_send_links() -> bool:
    return is_configured() and public_url() is not None


def status() -> dict:
    """What the console shows. Never contains the password."""
    if not is_configured():
        return {"state": "no_sender" if _setting("SMTP_HOST") else "off"}
    return {"state": "on" if public_url() else "no_links", "host": _setting("SMTP_HOST"), "sender": _sender()}


def _connect() -> smtplib.SMTP:
    host, security = _setting("SMTP_HOST"), _security()
    if security not in DEFAULT_PORTS:
        raise MailError("PRINTBRIDGE_SMTP_SECURITY must be starttls, ssl or none")
    try:
        port = int(_setting("SMTP_PORT") or DEFAULT_PORTS[security])
    except ValueError:
        raise MailError("PRINTBRIDGE_SMTP_PORT must be a number") from None

    if security == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(host, port, timeout=TIMEOUT)
    try:
        if security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if _setting("SMTP_USERNAME"):
            # Not stripped: a password may start or end with a space.
            smtp.login(_setting("SMTP_USERNAME"), os.environ.get("PRINTBRIDGE_SMTP_PASSWORD", ""))
    except BaseException:
        smtp.close()
        raise
    return smtp


def _explain(error: Exception) -> str:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "the mail server refused the username or password"
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return "the mail server doesn't support this kind of connection or sign-in. Check PRINTBRIDGE_SMTP_SECURITY"
    if isinstance(error, ssl.SSLError):
        return f"the secure connection to the mail server failed ({error.reason or error})"
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "the mail server refused the address"
    if isinstance(error, TimeoutError):
        return "the mail server didn't answer"
    return f"{error}" or type(error).__name__


def send(to: list[str], subject: str, body: str):
    """Send a plain text email to each address separately, so they don't see each
    other. Waits until the mail server has taken them, and works outside a web
    request. Raises MailError if any of them failed, after trying the others."""
    if not is_configured():
        raise MailError("This server isn't set up to send email")
    if not to:
        return
    failed = {}
    try:
        with _connect() as smtp:
            for address in to:
                try:
                    message = EmailMessage()
                    message["Subject"] = subject
                    message["From"] = _sender()
                    message["To"] = address
                    message["Date"] = formatdate()
                    message["Message-ID"] = make_msgid(domain=parseaddr(_sender())[1].rpartition("@")[2] or None)
                    message["Auto-Submitted"] = "auto-generated"
                    message.set_content(body)
                    smtp.send_message(message)
                except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused, ValueError) as e:
                    failed[address] = _explain(e)
                    smtp.rset()
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"Couldn't send email: {_explain(e)}") from e
    if failed:
        raise MailError("Couldn't send email to " + "; ".join(f"{a}: {reason}" for a, reason in failed.items()))

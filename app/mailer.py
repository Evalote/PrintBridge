"""
Outgoing email, for password resets and notifications.

An admin fills in the mail server on the System settings page, or whoever runs
the server sets PRINTBRIDGE_SMTP_* variables. If PRINTBRIDGE_SMTP_HOST is set,
only the variables count and the page can't change them.

The password from the page is in a file of its own that only this program's user
can read. So it isn't in the database, and a copy of the database doesn't give
it away. It is only ever sent to the mail server it was entered for.
"""

import os
import re
import smtplib
import ssl
import struct
from dataclasses import dataclass, field
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

from . import database as db
from . import settings

TIMEOUT = 15
DEFAULT_PORTS = {"starttls": 587, "ssl": 465, "none": 25}
PASSWORD_FILE = db.DATA_DIR / "mail_password"
LOGO_ID = "logo@printbridge"
# static/logo.svg as a PNG, because mail programs don't show SVG. For servers without a name or logo of their own.
DEFAULT_LOGO = Path(__file__).parent / "static" / "email-logo.png"
WIDE_LOGO = 2  # at least this many times as wide as high

# Names of printers and organizations are free text: autoescape keeps them out of the HTML.
_templates = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True)


class MailError(Exception):
    """An email couldn't be sent. The message can be shown to an admin."""


def _env(name: str) -> str:
    return os.environ.get(f"PRINTBRIDGE_{name}", "").strip()


def set_by_environment() -> bool:
    return bool(_env("SMTP_HOST"))


def _config() -> dict | None:
    """The mail server's settings without the password, or None."""
    if not set_by_environment():
        return settings.get("mail")
    username = _env("SMTP_USERNAME")
    return {
        "host": _env("SMTP_HOST"),
        "port": _env("SMTP_PORT"),
        "security": _env("SMTP_SECURITY").lower() or ("ssl" if _env("SMTP_PORT") == "465" else "starttls"),
        "username": username,
        # Most mail services use the email address as the username.
        "sender": _env("SMTP_FROM") or (username if "@" in username else ""),
    }


# ---------- Settings from the console ----------

def _saved_password() -> str | None:
    try:
        return PASSWORD_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _save_password(password: str):
    new = PASSWORD_FILE.with_name(PASSWORD_FILE.name + ".new")
    new.unlink(missing_ok=True)
    # Private from the start, not only after a chmod.
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as f:
        f.write(password)
    os.replace(new, PASSWORD_FILE)


def save_config(host: str, port: int | None, security: str, username: str, password: str, sender: str):
    """An empty password keeps the saved one, but only for the same server and
    account: otherwise whoever gets into the console could have the password sent
    to a server of their own. Raises ValueError."""
    if set_by_environment():
        raise ValueError("Email is set up with PRINTBRIDGE_SMTP_ variables on the server. Change it there")
    host = host.strip()
    if host.count(":") == 1:
        raise ValueError("Enter only the server's name, such as smtp.example.com. The port has its own field")
    if not re.fullmatch(r"[\w.:-]+", host):
        raise ValueError("Enter the mail server's name, such as smtp.example.com")
    new = {"host": host, "port": port or DEFAULT_PORTS[security], "security": security,
           "username": username.strip(), "sender": sender}
    if new["username"] and not password:
        if _saved_password() is None:
            raise ValueError("Enter the password")
        old = settings.get("mail") or {}
        if any(old.get(key) != new[key] for key in ("host", "port", "security", "username")):
            raise ValueError("Enter the password again, because the server, port, encryption or username changed")
    if not new["username"]:
        PASSWORD_FILE.unlink(missing_ok=True)
    elif password:
        _save_password(password)
    settings.save({"mail": new})


def remove_config():
    settings.save({"mail": None})
    PASSWORD_FILE.unlink(missing_ok=True)


def public_config() -> dict:
    """What the console shows. Never contains the password."""
    config = _config() or {"host": "", "port": "", "security": "starttls", "username": "", "sender": ""}
    return {**config, **status(), "set_by_environment": set_by_environment(),
            "password_saved": not set_by_environment() and _saved_password() is not None}


# ---------- Status ----------

def is_configured() -> bool:
    config = _config()
    return bool(config and config["host"] and config["sender"])


def web_address(url: str) -> str | None:
    """The address without a slash at the end, or None if it can't start a link."""
    url = url.strip().rstrip("/")
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    good = parts.scheme in ("http", "https") and parts.netloc and not re.search(r"[\s?#]", url)
    return url if good else None


def public_url() -> str | None:
    """This server's address for links in emails, without a slash at the end. It
    has to be set: the address in a web request can be made up by whoever sends
    it, and a password reset link must not lead to their server."""
    return web_address(_env("PUBLIC_URL") or settings.get("public_url"))


def can_send_links() -> bool:
    return is_configured() and public_url() is not None


def status() -> dict:
    """"off", "no_sender", "no_links" (it works, but without links) or "on"."""
    if not is_configured():
        return {"state": "no_sender" if _config() else "off"}
    return {"state": "on" if public_url() else "no_links"}


# ---------- Sending ----------

def _connect() -> smtplib.SMTP:
    config = _config()
    host, security = config["host"], config["security"]
    if security not in DEFAULT_PORTS:
        raise MailError("PRINTBRIDGE_SMTP_SECURITY must be starttls, ssl or none")
    try:
        port = int(config["port"] or DEFAULT_PORTS[security])
    except ValueError:
        raise MailError("PRINTBRIDGE_SMTP_PORT must be a number") from None
    # Not stripped: a password may start or end with a space.
    password = os.environ.get("PRINTBRIDGE_SMTP_PASSWORD", "") if set_by_environment() else _saved_password()
    if config["username"] and password is None:
        raise MailError("The mail password is missing on the server. Enter it again on the System settings page")

    if security == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(host, port, timeout=TIMEOUT)
    try:
        if security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if config["username"]:
            smtp.login(config["username"], password)
    except BaseException:
        smtp.close()
        raise
    return smtp


def _explain(error: Exception) -> str:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "the mail server refused the username or password"
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return ("the mail server doesn't support this kind of connection or sign-in. Check "
                + ("PRINTBRIDGE_SMTP_SECURITY" if set_by_environment() else "the encryption setting"))
    if isinstance(error, ssl.SSLError):
        return f"the secure connection to the mail server failed ({error.reason or error})"
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "the mail server refused the address"
    if isinstance(error, TimeoutError):
        return "the mail server didn't answer"
    return f"{error}" or type(error).__name__


@dataclass
class Item:
    """Something an email is about, such as a printer, with a red badge."""
    title: str
    badge: str
    details: list[tuple[str, str]]


@dataclass
class Email:
    """What an email says. Each one goes out as plain text and as a page
    (templates/email.html), so they all look alike."""
    heading: str
    text: str
    items: list[Item] = field(default_factory=list)
    button: tuple[str, str] | None = None  # what it says, and the address it opens
    note: str = ""
    show_link: bool = False  # also show the button's address, for when the button doesn't work

    def plain(self) -> str:
        parts = [self.text]
        for item in self.items:
            parts.append("\n".join([f"- {item.title}: {item.badge}"] + [f"  {label}: {value}" for label, value in item.details]))
        if self.button:
            parts.append(f"{self.button[0]}:\n{self.button[1]}")
        if self.note:
            parts.append(self.note)
        return "\n\n".join(parts) + "\n"


def _logo_layout(png: bytes) -> dict:
    """How large to show a logo. Outlook ignores CSS sizes, so it needs exact ones."""
    # A PNG starts with its size. Anything unreadable or odd is shown as a square.
    width, height = struct.unpack(">II", png[16:24]) if len(png) >= 24 else (1, 1)
    shape = width / height if width and height else 1
    if shape >= WIDE_LOGO:
        scale = min(1, 220 / (44 * shape))
        return {"width": round(44 * shape * scale), "height": max(1, round(44 * scale)), "radius": 0, "wide": True}
    return {"width": max(1, round(56 * shape)), "height": 56, "radius": 10, "wide": False}


def compose(to: str, subject: str, email: Email, sender: str, organization: str, logo: bytes | None) -> EmailMessage:
    name, address = parseaddr(sender)
    brand = organization or "PrintBridge"
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender if name else Address(brand, addr_spec=address)
    message["To"] = to
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=address.rpartition("@")[2] or None)
    message["Auto-Submitted"] = "auto-generated"
    footer = f"{organization} · Sent by PrintBridge" if organization else "Sent by PrintBridge"
    message.set_content(f"{email.plain()}\n{footer}\n")

    layout = None
    show_name = True
    if logo:
        layout = _logo_layout(logo)
        # A wide logo nearly always contains the name already.
        show_name = bool(organization) and not layout["wide"]
    elif not organization:
        logo, layout = DEFAULT_LOGO.read_bytes(), {"width": 63, "height": 28, "radius": 0}
    page = _templates.get_template("email.html").render(
        subject=subject, email=email, brand=brand, footer=footer, show_name=show_name,
        logo=layout and {**layout, "cid": LOGO_ID})
    message.add_alternative(page, subtype="html")
    if logo:
        message.get_payload()[1].add_related(logo, "image", "png", cid=f"<{LOGO_ID}>")
    return message


def send(to: list[str], subject: str, email: Email):
    """Send an email to each address separately, so they don't see each
    other. Waits until the mail server has taken them, and works outside a web
    request. Raises MailError if any of them failed, after trying the others."""
    if not is_configured():
        raise MailError("This server isn't set up to send email")
    if not to:
        return
    failed = {}
    sender, organization, logo = _config()["sender"], settings.get("organization_name"), settings.logo()
    try:
        with _connect() as smtp:
            for address in to:
                try:
                    smtp.send_message(compose(address, subject, email, sender, organization, logo))
                except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused, ValueError) as e:
                    failed[address] = _explain(e)
                    smtp.rset()
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"Couldn't send email: {_explain(e)}") from e
    if failed:
        raise MailError("Couldn't send email to " + "; ".join(f"{a}: {reason}" for a, reason in failed.items()))

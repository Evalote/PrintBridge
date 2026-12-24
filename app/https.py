"""
HTTPS without a separate web server.

An admin turns it on under System settings. The server then makes its own
certificate, because public ones can't be had for an address like 192.168.1.10.
Browsers warn about such a certificate until a computer trusts it; PrintBridge's
own programs remember it by themselves.

HTTP and HTTPS share one port: the first byte of a connection shows which it is.
So nothing changes in Docker or a firewall, and http:// addresses that are
already in use keep working. This needs the server to be started by serve.py,
which uses `Listener` below.

Two files in the data folder, both private:
- https_ca.pem: what computers trust, valid for ten years, and its key. It can
  only vouch for private addresses and the names it was made for, so a stolen
  copy can't be used to imitate other websites.
- https_server.pem: what this server shows, signed by the first and renewed by
  the server itself. Browsers don't accept ones that are valid for long.
"""

import asyncio
import datetime
import ipaddress
import logging
import os
import re
import ssl
import threading
import time
from asyncio.sslproto import SSLProtocol
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse
from uvicorn.protocols.http.auto import AutoHTTPProtocol

from . import database as db
from . import private_files
from . import settings

logger = logging.getLogger("uvicorn.error")

CA_FILE = db.DATA_DIR / "https_ca.pem"
SERVER_FILE = db.DATA_DIR / "https_server.pem"

DAY = datetime.timedelta(days=1)
CA_DAYS, SERVER_DAYS = 3650, 397
RENEW_DAYS = 60  # before it ends
CHECK_SECONDS = 3600

LOCAL_NAMES = ("localhost",)
LOCAL_IPS = ("127.0.0.1", "::1")
# What the server's certificate authority may vouch for besides the names it is made for.
PRIVATE_NETWORKS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "127.0.0.0/8",
    "fc00::/7", "fe80::/10", "::1/128")]
PRIVATE_DOMAINS = ["localhost", "local", "lan", "internal", "home.arpa"]

# True once `Listener` is in use. Without it nothing answers HTTPS here.
available = False

_lock = threading.Lock()
_context: ssl.SSLContext | None = None
_loaded = None  # which files _context was made from, and when they were written
_next_check = 0.0


class NeedsNewCertificate(ValueError):
    """The certificate that computers already trust can't cover these addresses."""


# ---------- Making certificates ----------

def clean_addresses(text: str) -> list[str]:
    """Names and IP addresses from what someone typed. Whole web addresses are fine too."""
    found = []
    for part in filter(None, re.split(r"[\s,;]+", text.lower())):
        try:
            host = str(ipaddress.ip_address(part.strip("[]")))
        except ValueError:
            try:
                host = (urlsplit(part if "://" in part else f"//{part}").hostname or "").rstrip(".")
            except ValueError:
                host = ""
            try:
                host = str(ipaddress.ip_address(host))
            except ValueError:
                label = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
                if not re.fullmatch(rf"({label}\.)*(?!\d+$){label}", host) or len(host) > 253:
                    raise ValueError(f"\"{part[:100]}\" is not a name or IP address. Example: 192.168.1.10") from None
        if host not in found and host not in LOCAL_NAMES + LOCAL_IPS:
            found.append(host)
    if not found:
        raise ValueError("Enter the address that other computers use to reach this server")
    if len(found) > 20:
        raise ValueError("Enter at most 20 addresses")
    return found


def _is_ip(address: str) -> bool:
    try:
        ipaddress.ip_address(address)
        return True
    except ValueError:
        return False


def _outside(addresses: list[str]) -> list[x509.GeneralName]:
    """The addresses that aren't private, for which the authority needs its own permission."""
    names = []
    for address in addresses:
        if _is_ip(address):
            ip = ipaddress.ip_address(address)
            if not any(ip in network for network in PRIVATE_NETWORKS):
                names.append(x509.IPAddress(ipaddress.ip_network(ip)))
        elif not any(address == d or address.endswith(f".{d}") for d in PRIVATE_DOMAINS):
            names.append(x509.DNSName(address))
    return names


def _certificate(subject: str, key, issuer: x509.Name | None, issuer_key, days: int, is_ca: bool):
    """What both kinds of certificate have in common."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
    now = datetime.datetime.now(datetime.timezone.utc)
    return (
        x509.CertificateBuilder().subject_name(name).issuer_name(issuer or name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - DAY)  # for computers whose clock is a little behind
        .not_valid_after(now + days * DAY)
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=0 if is_ca else None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=not is_ca, key_cert_sign=is_ca, crl_sign=is_ca, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False, encipher_only=False,
            decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    )


def _pem(key, *certificates) -> str:
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return b"".join([private, *(c.public_bytes(serialization.Encoding.PEM) for c in certificates)]).decode()


def _new_authority(addresses: list[str]):
    key = ec.generate_private_key(ec.SECP256R1())
    permitted = [x509.IPAddress(n) for n in PRIVATE_NETWORKS] + [x509.DNSName(d) for d in PRIVATE_DOMAINS]
    # The address in the name tells it apart in a computer's list of certificates.
    certificate = (
        _certificate(f"PrintBridge server {addresses[0]}"[:64], key, None, key, CA_DAYS, True)
        .add_extension(x509.NameConstraints(permitted + _outside(addresses), None), critical=True)
        .sign(key, hashes.SHA256()))
    private_files.write(CA_FILE, _pem(key, certificate))
    return key, certificate


def _authority():
    """The key and certificate in https_ca.pem, or None."""
    text = private_files.read(CA_FILE)
    if not text:
        return None
    return (serialization.load_pem_private_key(text.encode(), None),
            x509.load_pem_x509_certificate(text.encode()))


def _issue(authority, addresses: list[str]):
    """Makes and saves the certificate this server shows."""
    ca_key, ca = authority
    key = ec.generate_private_key(ec.SECP256R1())
    days = min(SERVER_DAYS, (ca.not_valid_after_utc - datetime.datetime.now(datetime.timezone.utc)).days)
    names = [x509.IPAddress(ipaddress.ip_address(a)) if _is_ip(a) else x509.DNSName(a)
             for a in [*addresses, *LOCAL_NAMES, *LOCAL_IPS]]
    certificate = (
        _certificate("PrintBridge server", key, ca.subject, ca_key, days, False)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .sign(ca_key, hashes.SHA256()))
    private_files.write(SERVER_FILE, _pem(key, certificate, ca))


def turn_on(addresses: list[str], replace: bool = False):
    """Also changes the addresses later. Computers go on trusting the server
    then, unless `replace` was needed."""
    with _lock:
        authority = _authority()
        if authority:
            allowed = authority[1].extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees
            if any(name not in allowed for name in _outside(addresses)):
                if not replace:
                    raise NeedsNewCertificate(
                        "The current certificate can't cover this name. A new certificate is needed, "
                        "and every computer has to trust that one again.")
                authority = None
        _issue(authority or _new_authority(addresses), addresses)
        _refresh()


# ---------- The certificate in use ----------

def set_by_environment() -> tuple[Path, Path] | None:
    """An admin's own certificate, for example from their company or Let's Encrypt."""
    certificate = os.environ.get("PRINTBRIDGE_HTTPS_CERTIFICATE", "").strip()
    key = os.environ.get("PRINTBRIDGE_HTTPS_KEY", "").strip()
    return (Path(certificate), Path(key or certificate)) if certificate else None


def _own_certificates() -> list[x509.Certificate]:
    """This server's certificate and the authority that signed it, or nothing."""
    text = private_files.read(SERVER_FILE)
    return x509.load_pem_x509_certificates(text.encode()) if text else []


def _addresses(certificate: x509.Certificate) -> list[str]:
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return [str(n.value) for n in names if str(n.value) not in LOCAL_NAMES + LOCAL_IPS]


def _renew_if_needed():
    own = _own_certificates()
    if own and own[0].not_valid_after_utc - datetime.datetime.now(datetime.timezone.utc) < RENEW_DAYS * DAY:
        authority = _authority()
        if not authority:
            raise ValueError(f"{CA_FILE} is missing, so the certificate can't be renewed")
        _issue(authority, _addresses(own[0]))


def _refresh():
    """Loads the certificate if it's new, for example because Let's Encrypt renewed it."""
    global _context, _loaded, _next_check
    _next_check = time.time() + CHECK_SECONDS
    files = set_by_environment()
    if not files:
        try:
            _renew_if_needed()
        except (ValueError, OSError) as e:
            logger.warning("The HTTPS certificate couldn't be renewed: %s", e)
        files = (SERVER_FILE, SERVER_FILE)
        if not SERVER_FILE.exists():
            _context = _loaded = None
            return
    found = [(str(f), f.stat().st_mtime_ns) for f in files]
    if found != _loaded:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # With an empty password, a protected key is an error instead of a question in the terminal.
        context.load_cert_chain(files[0], files[1], password="")
        _context, _loaded = context, found


def context() -> ssl.SSLContext | None:
    if time.time() >= _next_check:
        with _lock:
            if time.time() >= _next_check:
                try:
                    _refresh()
                except (OSError, ValueError) as e:  # the one from before stays in use
                    logger.error("The HTTPS certificate can't be used: %s", e)
    return _context


def is_on() -> bool:
    return available and context() is not None


def client_certificate() -> str | None:
    """What computers have to trust, if this server made its own. Not a secret."""
    if not is_on() or set_by_environment():
        return None
    return _own_certificates()[-1].public_bytes(serialization.Encoding.PEM).decode()


def status() -> dict:
    """What the console shows."""
    result = {"available": available, "on": is_on(), "set_by_environment": bool(set_by_environment()),
              "addresses": [], "fingerprint": "", "required": bool(settings.get("https_port"))}
    if result["on"] and not result["set_by_environment"]:
        server, authority = _own_certificates()
        result["addresses"] = _addresses(server)
        result["fingerprint"] = authority.fingerprint(hashes.SHA256()).hex(":").upper()
    return result


# ---------- Answering both on one port ----------

class Listener(asyncio.Protocol):
    """Stands in front of uvicorn's own protocol until the first bytes arrive.
    HTTPS always starts with 0x16, which no HTTP request does."""

    WAIT_SECONDS = 10

    def __init__(self, config, server_state, app_state, _loop=None):
        self._loop = _loop or asyncio.get_running_loop()
        self._http = AutoHTTPProtocol(config=config, server_state=server_state, app_state=app_state, _loop=self._loop)
        self._connections = server_state.connections
        self._transport = self._timeout = None

    def connection_made(self, transport):
        self._transport = transport
        self._connections.add(self)  # so that uvicorn calls shutdown() when it stops
        self._timeout = self._loop.call_later(self.WAIT_SECONDS, transport.close)

    def shutdown(self):
        self._transport.close()

    def _done(self):
        self._timeout.cancel()
        self._connections.discard(self)

    def connection_lost(self, exc):
        self._done()

    def data_received(self, data):
        self._done()
        tls = context() if data[0] == 0x16 else None
        if not tls:
            self._transport.set_protocol(self._http)
            self._http.connection_made(self._transport)
            self._http.data_received(data)
            return
        secure = SSLProtocol(self._loop, self._http, tls, None, server_side=True,
                             ssl_handshake_timeout=self.WAIT_SECONDS)
        self._transport.set_protocol(secure)
        secure.connection_made(self._transport)
        while data:
            buffer = secure.get_buffer(len(data))
            size = min(len(buffer), len(data))
            buffer[:size] = data[:size]
            secure.buffer_updated(size)
            data = data[size:]


# ---------- What changes for pages opened with HTTPS ----------

class Sessions:
    """Sign-in cookies. The one from an HTTPS page has its own name and is never
    sent without encryption. With a shared name, signing in on the http://
    address would fail after someone had used the https:// one: browsers
    don't let a plain page replace a secure cookie."""

    def __init__(self, app, **options):
        self.plain = SessionMiddleware(app, **options)
        self.secure = SessionMiddleware(app, session_cookie="secure_session", https_only=True, **options)

    async def __call__(self, scope, receive, send):
        await (self.secure if scope.get("scheme") == "https" else self.plain)(scope, receive, send)


# Older programs know only http:// addresses, and the certificate has to be
# available to computers that don't trust it yet.
STAYS_ON_HTTP = ("/api/", "/static/", "/branding/", "/certificate.crt")


class AlwaysHttps:
    """Sends browsers on to HTTPS, once an admin has chosen that. Not on the
    server itself, where nothing crosses the network: that is also the way back
    in if something is wrong with the certificate."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http" and scope["scheme"] == "http" and scope["method"] in ("GET", "HEAD")
                and not scope["path"].startswith(STAYS_ON_HTTP)):
            url = Request(scope).url
            port = settings.get("https_port")
            if (port and is_on() and url.hostname
                    and not re.fullmatch(r"localhost|.*\.localhost|127\..*|::1", url.hostname)):
                url = url.replace(scheme="https", port=None if port == 443 else port)
                return await RedirectResponse(url, status_code=307)(scope, receive, send)
        await self.app(scope, receive, send)

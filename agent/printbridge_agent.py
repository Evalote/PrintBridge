#!/usr/bin/env python3
"""
PrintBridge agent — redeems a pairing code against a PrintBridge server and
actually installs the assigned printer(s) on this machine's print system.

This is real, not simulated: on Linux/macOS it calls CUPS's `lpadmin` (the
same command Windows' own printer settings and macOS's "Add Printer" dialog
use under the hood). On Windows it calls the built-in Add-Printer PowerShell
cmdlet. Both need to be run with sufficient privileges — see README.

Usage:
    python3 printbridge_agent.py --server http://192.168.1.10:8000 --code ABC123
"""

import argparse
import contextlib
import hashlib
import http.client
import os
import platform
import re
import shutil
import socket as socket_module
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import json
from datetime import datetime
from pathlib import Path

# Keep equal to __version__ in app/__init__.py (a test checks this).
__version__ = "0.2.0"

# True in the downloadable program, which carries its own copy of Python.
PACKAGED = getattr(sys, "frozen", False)

# Keeps Windows tools from flashing a console window when the desktop app runs this.
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Where Linux distributions keep the list of trusted HTTPS certificate issuers.
CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian, Ubuntu, Arch
    "/etc/pki/tls/certs/ca-bundle.crt",  # Fedora, Red Hat, Rocky
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",  # newer Fedora
    "/etc/ssl/ca-bundle.pem",  # openSUSE
)


def prepare_packaged_program():
    """Undo what the downloadable program's wrapper changes for its own use, so
    the system's printing tools load the system's libraries and not ours."""
    if platform.system() == "Windows":
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        return
    original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is None:
        os.environ.pop("LD_LIBRARY_PATH", None)
    else:
        os.environ["LD_LIBRARY_PATH"] = original
    # The bundled Python doesn't know this distribution's certificate folder.
    if "SSL_CERT_FILE" not in os.environ:
        bundle = next((path for path in CA_BUNDLES if os.path.isfile(path)), None)
        if bundle:
            os.environ["SSL_CERT_FILE"] = bundle


def owns_console() -> bool:
    """True if the program was double-clicked on Windows, or opened its own
    Administrator window, so that the window closes as soon as it ends."""
    if not (PACKAGED and platform.system() == "Windows" and sys.stdin and sys.stdin.isatty()):
        return False
    import ctypes
    # The packaged program is two processes; a terminal would be a third.
    return ctypes.windll.kernel32.GetConsoleProcessList((ctypes.c_uint * 4)(), 4) <= 2


class KeyRefused(Exception):
    """The server no longer accepts this computer's key."""


def key_file() -> Path:
    """Where this computer's keys are kept: a system folder when running with
    administrator rights, otherwise the user's own settings folder."""
    system = platform.system()
    if system == "Windows":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "PrintBridge" / "agent.json"
    if os.geteuid() == 0:
        if system == "Darwin":
            return Path("/Library/Application Support/PrintBridge/agent.json")
        return Path("/var/lib/printbridge-agent/agent.json")
    config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config) / "printbridge" / "agent.json"


def read_keys() -> dict:
    """{server address: key}"""
    try:
        keys = json.loads(key_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return keys if isinstance(keys, dict) else {}


def load_key(server: str) -> str | None:
    return read_keys().get(server.rstrip("/"))


def _restrict_windows_folder(folder: Path):
    """Let only Administrators and SYSTEM open the folder. The numbers are
    those accounts' fixed IDs, so this works in every Windows language."""
    for args in (["/setowner", "*S-1-5-32-544"],
                 ["/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"]):
        subprocess.run(["icacls", str(folder), *args], check=True, capture_output=True, timeout=15,
                       creationflags=HIDDEN)


def write_private_json(path: Path, content: dict):
    """Replaces the file in one step, readable by this user only."""
    temp = path.with_suffix(".tmp")
    temp.unlink(missing_ok=True)
    # 0o600 from the moment it exists: only this user can read it.
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(content, f)
    os.replace(temp, path)


def _write_beside_keys(path: Path, content: dict):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if platform.system() == "Windows":
        _restrict_windows_folder(path.parent)
    write_private_json(path, content)


def save_key(server: str, key: str):
    """Remember the key for this server. Keys are stored per server address,
    so one server is never sent another server's key."""
    try:
        _write_beside_keys(key_file(), {**read_keys(), server.rstrip("/"): key})
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  Couldn't save this computer's key to {key_file()}: {e}")
        print("  Pairing still works, but this computer will be listed as new next time.")


# ---------- HTTPS ----------
#
# A PrintBridge server can make its own certificate, which no computer trusts
# from the start. A server that was reached over http:// so far is switched to
# HTTPS without a question: that can only be safer than before. For an https://
# address someone has to approve the certificate. From then on the server has to
# show that same one.

class UntrustedCertificate(Exception):
    """The server made its own certificate, and nobody approved it here yet."""

    def __init__(self, server: str, certificate: str, changed: bool):
        super().__init__("This server's certificate has changed" if changed
                         else "This server uses a certificate it made itself")
        self.server, self.certificate, self.changed = server, certificate, changed
        self.fingerprint = fingerprint(certificate)


def fingerprint(certificate: str) -> str:
    """The same as in the console, under System settings."""
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate)).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def same_fingerprint(one: str, other: str) -> bool:
    return re.sub(r"[^0-9A-F]", "", one.upper()) == re.sub(r"[^0-9A-F]", "", other.upper())


def https_address(server: str) -> str:
    """A server answers HTTPS on the port it uses for HTTP, so 80 has to be written out."""
    parts = urllib.parse.urlsplit(server.rstrip("/"))
    if parts.scheme != "http":
        return server.rstrip("/")
    return f"https://{parts.netloc if parts.port else parts.netloc.rstrip(':') + ':80'}{parts.path}"


def tls_context(certificate: str | None = None) -> ssl.SSLContext:
    """Trusts only the given certificate, or without one what this computer trusts."""
    if not certificate:
        return ssl.create_default_context()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # It belongs to this one server, so it may be reached by any name or address.
    context.check_hostname = False
    context.load_verify_locations(cadata=certificate)
    return context


def certificates_file() -> Path:
    return key_file().with_name("certificates.json")


_certificates: dict = {}  # approved while this program runs, also if they can't be saved


def load_certificate(server: str) -> str | None:
    """The certificate approved for this server, if it made its own."""
    server = server.rstrip("/")
    if server in _certificates:
        return _certificates[server]
    try:
        return json.loads(certificates_file().read_text(encoding="utf-8")).get(server)
    except (OSError, ValueError, AttributeError):
        return None


def save_certificate(server: str, certificate: str | None):
    server = server.rstrip("/")
    if load_certificate(server) == certificate:
        return
    _certificates[server] = certificate
    try:
        saved = json.loads(certificates_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    try:
        _write_beside_keys(certificates_file(), {**(saved if isinstance(saved, dict) else {}), server: certificate})
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  Couldn't save the server's certificate to {certificates_file()}: {e}")


def confirmed_file() -> Path:
    return key_file().with_name("confirmed.json")


def _confirmed() -> dict:
    try:
        saved = json.loads(confirmed_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def confirm_server(server: str):
    """Someone at this computer just used this server, so its certificate counts
    as known to a person and not only to the scheduled task."""
    server = server.rstrip("/")
    certificate = load_certificate(server)
    if not certificate or _confirmed().get(server) == certificate:
        return
    try:
        _write_beside_keys(confirmed_file(), {**_confirmed(), server: certificate})
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  Couldn't save {confirmed_file()}: {e}")


def is_confirmed(server: str) -> bool:
    """Over HTTPS, with a certificate that this computer trusts anyway or that was
    there when someone used the server. The scheduled task switches a server from
    http:// to HTTPS by itself, and then takes whatever certificate it is given."""
    server = server.rstrip("/")
    if not server.lower().startswith("https://"):
        return False
    certificate = load_certificate(server)
    return certificate is None or _confirmed().get(server) == certificate


def open_url(request: urllib.request.Request, server: str, timeout: float):
    context = tls_context(load_certificate(server)) if server.lower().startswith("https://") else None
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def server_info(server: str, context: ssl.SSLContext | None = None, timeout: float = 5) -> tuple[dict, str]:
    """What a PrintBridge server says about itself, and the address it finally came
    from. Raises OSError, HTTPException or ValueError."""
    path = "/api/client/info"
    with urllib.request.urlopen(server.rstrip("/") + path, timeout=timeout, context=context) as response:
        info, final = json.loads(response.read()), response.geturl()
    if not isinstance(info, dict) or info.get("app") != "PrintBridge":
        raise ValueError("not a PrintBridge server")
    return info, final.removesuffix(path) if final.endswith(path) else server.rstrip("/")


def _wrong_certificate(error: OSError) -> bool:
    return isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError)


def find_server(server: str, saved: str | None) -> tuple[str, str | None, dict]:
    """The address to use, its certificate if it needs one, and what the server
    says about itself. Prefers HTTPS. `saved` is the certificate approved before.
    Raises UntrustedCertificate or what server_info raises."""
    server = server.rstrip("/")
    if not server.lower().startswith("https://"):
        info, server = server_info(server)  # a proxy may have sent us on to https://
        if not info.get("https") or server.startswith("https://"):
            return server, None, info
        secure, offered = https_address(server), info.get("certificate")
        if saved and offered and offered != saved:
            raise UntrustedCertificate(secure, offered, changed=True)
        try:
            return secure, offered, server_info(secure, tls_context(offered))[0]
        except (OSError, http.client.HTTPException, ValueError):
            return server, None, info  # something between us and the server only passes on HTTP

    for certificate in ([saved] if saved else []) + [None]:
        try:
            info, server = server_info(server, tls_context(certificate))
            return server, certificate, info
        except OSError as e:
            if not _wrong_certificate(e):
                raise
            refused = e
    # Only to ask which certificate it is. Nothing is sent, and nothing else is believed.
    unchecked = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    unchecked.check_hostname, unchecked.verify_mode = False, ssl.CERT_NONE
    try:
        offered = server_info(server, unchecked)[0]["certificate"]
        server_info(server, tls_context(offered))
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        raise refused from None
    raise UntrustedCertificate(server, offered, changed=bool(saved))


def secure_server(server: str, approve=lambda untrusted: False) -> str:
    """The address to use from now on: with HTTPS if the server offers it. Its
    certificate is remembered and this computer's key kept. Raises
    UntrustedCertificate if approve(...) doesn't agree to a certificate."""
    server = server.rstrip("/")
    try:
        address, certificate, _ = find_server(server, load_certificate(https_address(server)))
    except UntrustedCertificate as e:
        if not approve(e):
            raise
        address, certificate = e.server, e.certificate
    except (OSError, http.client.HTTPException, ValueError):
        return server  # off, or older than this: what comes next says so
    if address.startswith("https://"):
        save_certificate(address, certificate)
        keys = read_keys()
        # Paired before the server had HTTPS.
        old = [s for s in keys if s != address and https_address(s) == address]
        if old:
            key = keys.get(address) or keys[old[0]]
            try:
                _write_beside_keys(key_file(), {**{s: k for s, k in keys.items() if s not in old}, address: key})
            except (OSError, subprocess.SubprocessError) as e:
                print(f"  Couldn't save this computer's key to {key_file()}: {e}")
    return address


def post_json(server: str, path: str, payload: dict, timeout: int = 10, key: str | None = None) -> dict | None:
    """POST JSON to the server. Returns the parsed response, or None on failure
    (prints a message but doesn't exit — used for job reporting, where one
    failed request shouldn't kill a long-running watch loop)."""
    url = server.rstrip("/") + path
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    if key:
        # "unredirected": never pass the key on if the server redirects elsewhere.
        req.add_unredirected_header("Authorization", f"Bearer {key}")
    try:
        with open_url(req, server, timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except json.JSONDecodeError:
            pass
        print(f"  Server rejected request to {path}: {detail}")
        if e.code == 401:
            raise KeyRefused from e
        return None
    except urllib.error.URLError as e:
        print(f"  Could not reach {server}: {e.reason}")
        return None


CUPS_COMPLETED_LINE_RE = re.compile(r"^(\S+)\s+(\S+)\s+(\d+)\s+(.+)$")


def get_completed_jobs_linux_mac(queue: str) -> list[dict]:
    """Real completed-job history via CUPS. Returns every completed job CUPS
    currently remembers for this queue — the server dedupes on report, so
    re-sending jobs it's already seen is harmless, not a bug."""
    if not shutil.which("lpstat"):
        return []

    try:
        result = subprocess.run(
            ["lpstat", "-l", "-W", "completed", "-o"],
            capture_output=True, text=True, timeout=10,
            # Otherwise the date is written the way this computer's language does.
            env={**os.environ, "LC_ALL": "C"},
        )
    except subprocess.TimeoutExpired:
        return []

    jobs = []
    current = None  # the job that the indented lines below it are about
    for line in result.stdout.splitlines():
        if line[:1].isspace():
            # CUPS also lists jobs that were canceled or failed while printing. One
            # canceled while it was still waiting can't be told apart from a printed one.
            if current in jobs and re.match(r"\s*Alerts:.*\bjob-(canceled|aborted)", line):
                jobs.remove(current)
            continue
        current = None
        m = CUPS_COMPLETED_LINE_RE.match(line.strip())
        if not m:
            continue
        queue_job, user, _size, date_str = m.groups()
        if "-" not in queue_job:
            continue
        job_queue, job_id = queue_job.rsplit("-", 1)
        if job_queue != queue:
            continue

        completed_at = None
        try:
            completed_at = datetime.strptime(date_str, "%a %b %d %H:%M:%S %Y").timestamp()
        except ValueError:
            pass  # fall back to server-assigned timestamp if CUPS's format ever differs

        current = {
            "external_job_id": queue_job,
            # lpstat doesn't expose the original document title, only who
            # printed it — using a placeholder here would be dishonest, so
            # this reflects exactly what's actually knowable.
            "job_name": f"Print job (by {user})",
            "pages": None,
            "completed_at": completed_at,
        }
        jobs.append(current)
    return jobs


# The event's own fields are used, not its message: the message is in the
# computer's language and can mention another printer. Param5 is the printer.
# Without PB_QUEUE, the jobs of every printer are listed.
WINDOWS_JOBS_PS = """
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$since = (Get-Date).AddSeconds(-[int]$env:PB_SECONDS)
$events = Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-PrintService/Operational'; Id=307; StartTime=$since}
@($events | Where-Object { -not $env:PB_QUEUE -or $_.Properties[4].Value -eq $env:PB_QUEUE } | ForEach-Object {
    [PSCustomObject]@{
        RecordId = $_.RecordId
        Queue = [string]$_.Properties[4].Value
        TimeCreated = ([DateTimeOffset]$_.TimeCreated).ToUnixTimeMilliseconds()
        Document = [string]$_.Properties[1].Value
        Pages = [int]$_.Properties[7].Value
    }
}) | ConvertTo-Json -Compress
"""


def windows_print_events(since_seconds: int, queue: str = "") -> list[dict]:
    """Completed-job history on Windows, via the Print Service event log
    (event ID 307 = a document finished printing). That log is OFF by default;
    enable it first with (as Administrator):
        wevtutil sl Microsoft-Windows-PrintService/Operational /e:true
    """
    try:
        result = subprocess.run(
            [windows_tool(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-Command", WINDOWS_JOBS_PS],
            capture_output=True, encoding="utf-8", errors="replace", timeout=30, creationflags=HIDDEN,
            env={**os.environ, "PB_QUEUE": queue, "PB_SECONDS": str(int(since_seconds))},
        )
        events = json.loads(result.stdout.strip() or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    return events if isinstance(events, list) else [events]


def windows_job(event: dict, queue: str) -> dict:
    return {
        "external_job_id": f"{queue}-evt{event['RecordId']}",
        "job_name": event["Document"] or "Print job",
        "pages": event["Pages"] or None,
        "completed_at": event["TimeCreated"] / 1000,
    }


def get_completed_jobs_windows(queue: str, since_seconds: int = 3600) -> list[dict]:
    return [windows_job(event, queue) for event in windows_print_events(since_seconds, queue)]


def get_completed_jobs(queue: str) -> list[dict]:
    system = platform.system()
    if system in ("Linux", "Darwin"):
        return get_completed_jobs_linux_mac(queue)
    elif system == "Windows":
        return get_completed_jobs_windows(queue)
    return []


def report_jobs(server: str, printer_id: int, key: str | None, jobs: list[dict]) -> int:
    reported = 0
    for job in jobs:
        result = post_json(server, "/api/print-jobs", {
            "printer_id": printer_id,
            **job,
        }, key=key)
        if result and result.get("recorded"):
            reported += 1
    return reported


def watch_jobs(server: str, watched: list[dict], interval: int, key: str | None):
    """watched = [{"printer_id": ..., "queue": ...}, ...]
    Runs until Ctrl+C. Each cycle, checks every watched printer's completed
    jobs and reports any the server hasn't seen yet."""
    print(f"\nWatching {len(watched)} printer(s) for completed print jobs (checking every {interval}s).")
    print("Press Ctrl+C to stop.\n")
    try:
        while True:
            for w in watched:
                jobs = get_completed_jobs(w["queue"])
                if jobs:
                    newly_reported = report_jobs(server, w["printer_id"], key, jobs)
                    if newly_reported:
                        print(f"  {w['queue']}: reported {newly_reported} new job(s)")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped watching.")
    except KeyRefused:
        print("\nStopped watching: the server no longer accepts this computer.")
        print("Run the agent again with a printer's quick code to pair it again.")
        sys.exit(1)


def redeem_code(server: str, code: str, device_name: str) -> dict:
    """Call the PrintBridge server's /api/pair endpoint. Real HTTP call, no mocking."""
    try:
        result = post_json(server, "/api/pair", {
            "code": code,
            "device_name": device_name,
            "os": platform.platform(),
        }, key=load_key(server))
    except KeyRefused:
        sys.exit(1)
    if result is None:
        sys.exit(1)
    if result.get("device_key"):
        save_key(server, result["device_key"])
    confirm_server(server)
    return result


def sanitize_queue_name(name: str) -> str:
    """CUPS/Windows printer names can't contain spaces or most punctuation."""
    return "".join(c if c.isalnum() else "_" for c in name).strip("_") or "printer"


def run_lpadmin(queue: str, uri: str, model: str) -> subprocess.CompletedProcess:
    command = ["lpadmin", "-p", queue, "-E", "-v", uri, "-m", model]
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 1, "", "no answer within 15 seconds")


# Label and receipt printers speak their own language and can't print what the
# standard drivers send. For some languages CUPS, the print system on Linux and
# Mac, brings a driver of its own. Must match PrinterKind in app/main.py.
LABEL_KINDS = {
    "zpl": ("ZPL", "drv:///sample.drv/zebra.ppd"),
    "epl": ("EPL2", "drv:///sample.drv/zebraep2.ppd"),
    "cpcl": ("CPCL", "drv:///sample.drv/zebracpl.ppd"),
    "label": (None, None),
}


def install_label_linux_or_mac(queue: str, uri: str, kind: str) -> str | None:
    language, model = LABEL_KINDS[kind]
    if model:
        result = run_lpadmin(queue, uri, model)
        if result.returncode == 0:
            print(f"  Installed '{queue}' using the {language} label driver that comes with CUPS.")
            print("  Set the label size and the printer's resolution (203 dpi unless changed) in its settings.")
            return queue
        print(f"  The {language} label driver couldn't be used ({result.stderr.strip()}).")
    result = run_lpadmin(queue, uri, "raw")
    if result.returncode != 0:
        print(f"  Failed: {result.stderr.strip()}")
        print("  (On Linux, adding printers usually needs your user in the 'lpadmin' group, or sudo.)")
        return None
    print(f"  Installed '{queue}' without a driver. Only programs that send the printer's own")
    print("  language can print on it. Ordinary documents won't come out right.")
    return queue


def install_linux_or_mac(name: str, uri: str, kind: str = "office") -> str | None:
    if not shutil.which("lpadmin"):
        print("  lpadmin not found. Install CUPS first:")
        print("    Linux (Debian/Ubuntu): sudo apt install cups cups-client")
        print("    macOS: CUPS ships with the OS — this shouldn't happen. Check your PATH.")
        return None

    queue = sanitize_queue_name(name)
    if kind in LABEL_KINDS:
        return install_label_linux_or_mac(queue, uri, kind)

    # Try driverless IPP Everywhere first — works for most printers made since
    # ~2015 and needs no vendor driver at all. It has to contact the printer
    # to ask about its capabilities, so give it a real but bounded timeout.
    print(f"  Trying driverless setup (IPP Everywhere) against {uri} ...")
    result = run_lpadmin(queue, uri, "everywhere")
    if result.returncode == 0:
        print(f"  Installed '{queue}' using driverless IPP Everywhere.")
        return queue

    print(f"  Driverless setup didn't succeed ({result.stderr.strip() or 'no response from printer'}).")
    print(f"  Falling back to a raw queue (works without contacting the printer, but won't do")
    print(f"  vendor-specific things like stapling or tray selection).")

    result = run_lpadmin(queue, uri, "raw")
    if result.returncode == 0:
        print(f"  Installed '{queue}' as a raw queue.")
        return queue

    print(f"  Failed: {result.stderr.strip()}")
    print(f"  (On Linux, adding printers usually needs your user in the 'lpadmin' group, or sudo.)")
    return None


class DriverError(Exception):
    """The vendor driver can't be used. The message is shown to the person, and
    the agent goes on to the standard driver."""


class PublisherNotApproved(DriverError):
    """The driver's signature is good, but Windows wants someone to approve its
    publisher first. Vendors who don't sign through Microsoft all hit this."""


MAX_PACKAGE_BYTES = 2 * 1024 ** 3
MAX_UNPACKED_BYTES = 4 * 1024 ** 3

# Windows' own error numbers for refusing a driver package.
DRIVER_STORE_ERRORS = {
    0x800B0109: "this computer doesn't trust its publisher",
    0xE000022F: "it isn't signed",
    0xE0000235: "64-bit Windows needs the 64-bit version of Python for this",
    0xE0000242: "its publisher hasn't been approved on this computer",
    0xE0000243: "this computer isn't set up to trust its publisher",
    0xE000024B: "a file in it was changed after it was signed",
}
PUBLISHER_NOT_APPROVED = (0xE0000242, 0xE0000243)

# Every value reaches PowerShell as an environment variable and never as script
# text: driver names contain spaces, brackets and quotes, and this runs elevated.
INSTALL_PRINTER_PS = """
$ErrorActionPreference = 'Stop'
try {
    Add-PrinterDriver -Name $env:PB_DRIVER
    if (-not (Get-PrinterPort -Name $env:PB_PORT -ErrorAction SilentlyContinue)) {
        Add-PrinterPort -Name $env:PB_PORT -PrinterHostAddress $env:PB_HOST -PortNumber ([int]$env:PB_TCP)
    }
    if (Get-Printer -Name $env:PB_QUEUE -ErrorAction SilentlyContinue) {
        Set-Printer -Name $env:PB_QUEUE -DriverName $env:PB_DRIVER -PortName $env:PB_PORT
    } else {
        Add-Printer -Name $env:PB_QUEUE -DriverName $env:PB_DRIVER -PortName $env:PB_PORT
    }
    exit 0
} catch {
    [Console]::Error.WriteLine("$($_.Exception.Message) [$($_.FullyQualifiedErrorId)]")
    exit 1
}
"""


def windows_arch() -> str:
    machine = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, "x86")


def is_windows_admin() -> bool:
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def windows_tool(name: str) -> str:
    """Full path of a program in System32, so an elevated run can't pick up a
    lookalike from PATH. 32-bit Python has to go through Sysnative to see it."""
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    native = root / "Sysnative" / name
    return str(native if native.exists() else root / "System32" / name)


def add_to_driver_store(inf: Path):
    """Adds a driver package to Windows without ever showing a prompt.

    pnputil isn't used because for an unsigned or altered package it can wait
    on a warning that someone could click through. In non-interactive mode
    Windows fails instead, so only packages it trusts are added."""
    import ctypes
    from ctypes import wintypes

    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    setupapi.SetupSetNonInteractiveMode.argtypes = [wintypes.BOOL]
    setupapi.SetupCopyOEMInfW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    setupapi.SetupCopyOEMInfW.restype = wintypes.BOOL

    setupapi.SetupSetNonInteractiveMode(True)
    source_is_a_folder = 1  # SPOST_PATH
    if not setupapi.SetupCopyOEMInfW(str(inf), str(inf.parent), source_is_a_folder, 0, None, 0, None, None):
        error = ctypes.get_last_error()  # signed, which is what FormatError needs
        code = error & 0xFFFFFFFF
        reason = DRIVER_STORE_ERRORS.get(code) or ctypes.FormatError(error).strip()
        kind = PublisherNotApproved if code in PUBLISHER_NOT_APPROVED else DriverError
        raise kind(f"Windows refused the driver package: {reason} (error 0x{code:08X})")


# Reads who signed a catalog, or adds/removes that signer in the computer's list
# of approved publishers. .NET is used directly because PowerShell's certificate
# commands don't load when the agent is started from PowerShell 7.
PUBLISHER_PS = """
$ErrorActionPreference = 'Stop'
try {
    $x509 = 'System.Security.Cryptography.X509Certificates'
    $signed = [System.Security.Cryptography.X509Certificates.X509Certificate]::CreateFromSignedFile($env:PB_CATALOG)
    $signer = New-Object "$x509.X509Certificate2" $signed
    $store = New-Object "$x509.X509Store" 'TrustedPublisher', 'LocalMachine'
    $store.Open('ReadWrite')
    if ($env:PB_ACTION -eq 'add') { $store.Add($signer) }
    if ($env:PB_ACTION -eq 'remove') { $store.Remove($signer) }
    $store.Close()
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    [Console]::Out.Write($signer.GetNameInfo('SimpleName', $false))
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def catalog_of(inf: Path) -> Path:
    """The signature file that a driver's .inf names."""
    data = inf.read_bytes()
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "latin-1", errors="replace")
    for name in re.findall(r'^[ \t]*CatalogFile[^=\r\n]*=[ \t]*"?([\w .()-]+)', text, re.MULTILINE | re.IGNORECASE):
        if (inf.parent / name.strip()).is_file():
            return inf.parent / name.strip()
    raise DriverError("the driver's signature file is missing from the package")


def publisher(catalog: Path, action: str = "read") -> str:
    result = run_windows(
        [windows_tool(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive",
         "-Command", PUBLISHER_PS],
        timeout=60, encoding="utf-8",
        env={**os.environ, "PB_CATALOG": str(catalog), "PB_ACTION": action},
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise DriverError(f"the driver's publisher couldn't be read or approved ({' '.join(result.stderr.split())})")
    return result.stdout.strip()


def ask_about_publisher(name: str) -> bool:
    """Asks in the terminal. The desktop app replaces this with a message box."""
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    print(f"  This driver is signed by: {name}")
    print("  Windows needs your approval to install a driver from this publisher.")
    return input("  Install it? [y/N] ").strip().lower() in ("y", "yes")


def publisher_is_approved(name: str, approved: str | None) -> bool:
    return approved == name if approved is not None else ask_about_publisher(name)


def add_driver(inf: Path, approved: str | None):
    """Adds the driver, asking about its publisher if Windows requires that.
    The approval covers this driver only: it is withdrawn right after."""
    try:
        return add_to_driver_store(inf)
    except PublisherNotApproved:
        catalog = catalog_of(inf)
        name = publisher(catalog)
    if not publisher_is_approved(name, approved):
        raise DriverError(f"its publisher, {name}, wasn't approved. To approve it, run the agent again and "
                          f'answer y, or add --trust-publisher "{name}"')
    publisher(catalog, "add")
    try:
        add_to_driver_store(inf)
    finally:
        publisher(catalog, "remove")


def raw_port(uri: str) -> tuple[str, int]:
    """The host and TCP port a vendor driver should print to.

    GUESS: vendor drivers send the printer's own language to a raw port, so an
    ipp:// address is turned into port 9100 on the same host. Most network
    printers listen there, but an admin can switch it off."""
    match = re.fullmatch(r"(socket|ipps?|https?)://([A-Za-z0-9._-]+)(?::(\d{1,5}))?(?:/.*)?", uri)
    if not match:
        raise DriverError(f"vendor drivers can't be used with the address '{uri}'")
    scheme, host, port = match.groups()
    return host, int(port) if scheme == "socket" and port else 9100


def set_up_windows_printer(queue: str, driver: str, host: str, tcp_port: int) -> subprocess.CompletedProcess:
    return run_windows(
        [windows_tool(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive",
         "-Command", INSTALL_PRINTER_PS],
        timeout=180,  # the first use of a driver can be slow
        env={**os.environ, "PB_DRIVER": driver, "PB_QUEUE": queue, "PB_HOST": host,
             "PB_TCP": str(tcp_port), "PB_PORT": f"PB_{host}_{tcp_port}"},
    )


def install_windows(name: str, uri: str) -> str | None:
    """Adds the printer with the driver that Windows itself brings. Doing it
    again updates the printer, for example after its address changed."""
    queue = sanitize_queue_name(name)
    try:
        host, tcp_port = raw_port(uri)
    except DriverError:
        print(f"  Could not parse a safe host from address '{uri}'.")
        return None
    try:
        result = set_up_windows_printer(queue, "Microsoft IPP Class Driver", host, tcp_port)
    except DriverError as e:
        print(f"  Failed: {e}. Restart the computer and try again.")
        return None
    if result.returncode == 0:
        print(f"  Installed '{queue}' using the Microsoft IPP Class Driver.")
        return queue

    print(f"  Failed: {' '.join(result.stderr.split())}")
    print("  (This usually needs to run as Administrator, and works best for IPP printers —")
    print("  older raw/socket printers on Windows need a matching OEM driver installed first.)")
    return None


def download_package(server: str, key: str | None, package: dict, dest: Path):
    """Downloads the driver package and checks its size and SHA-256.

    This catches damaged and mixed-up files. It isn't proof against someone
    altering traffic on a plain http:// network, because the checksum travels
    the same way: the driver's signature, checked by Windows, covers that."""
    size = package["size"]
    if size > MAX_PACKAGE_BYTES:
        raise DriverError("the driver package is too large")
    request = urllib.request.Request(f"{server.rstrip('/')}/api/agent/drivers/{int(package['id'])}")
    if key:
        request.add_unredirected_header("Authorization", f"Bearer {key}")
    digest, received = hashlib.sha256(), 0
    try:
        with open_url(request, server, timeout=60) as response, dest.open("wb") as out:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > size:
                    break
                digest.update(chunk)
                out.write(chunk)
    except OSError as e:  # URLError, HTTPError and timeouts are all OSErrors
        raise DriverError(f"the driver download failed ({e})")
    if received != size or digest.hexdigest() != package["sha256"]:
        raise DriverError("the downloaded driver doesn't match the server's checksum, so it was discarded")


def unpack_package(archive: Path, dest: Path):
    root = dest.resolve()
    try:
        with zipfile.ZipFile(archive) as zf:
            entries = zf.infolist()
            if sum(e.file_size for e in entries) > MAX_UNPACKED_BYTES:
                raise DriverError("the driver package is too large once unpacked")
            for entry in entries:
                if ".." in re.split(r"[\\/]", entry.filename) or not (root / entry.filename).resolve().is_relative_to(root):
                    raise DriverError("the driver package contains an unsafe file path")
            zf.extractall(root)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as e:
        raise DriverError(f"the driver package couldn't be unpacked ({e})")


def run_windows(command: list[str], timeout: int, **kwargs) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=timeout, creationflags=HIDDEN, **kwargs)
    except subprocess.TimeoutExpired:
        raise DriverError(f"Windows took more than {timeout // 60} minutes")
    except OSError as e:
        raise DriverError(f"a Windows tool couldn't be started ({e})")


def install_windows_vendor(name: str, uri: str, package: dict, server: str, key: str | None,
                           approved: str | None = None) -> str:
    """Installs the printer with its assigned vendor driver, or raises DriverError.

    Only the driver files are added, through Windows' own driver store. No setup
    program from the package is run. Windows checks the driver's signature when
    it is added, and refuses a package that is unsigned, altered or not trusted."""
    if package.get("problem"):
        raise DriverError(package["problem"])
    host, tcp_port = raw_port(uri)
    arch = windows_arch()
    inf = next((t["inf"] for t in package["targets"] if t["arch"] == arch), None)
    if not inf:
        raise DriverError(f"'{package['model']}' has no version for this computer's processor ({arch})")
    if not is_windows_admin():
        raise DriverError("installing a driver needs an Administrator window")

    queue = sanitize_queue_name(name)
    with tempfile.TemporaryDirectory(prefix="printbridge-", ignore_cleanup_errors=True) as tmp:
        archive, folder = Path(tmp) / "package.zip", Path(tmp) / "driver"
        print(f"  Downloading driver package {package['filename']} ...")
        download_package(server, key, package, archive)
        unpack_package(archive, folder)
        inf_path = (folder / inf).resolve()
        if not inf_path.is_relative_to(folder.resolve()) or not inf_path.is_file():
            raise DriverError("the driver's .inf file is missing from the package")

        print(f"  Adding '{package['model']}' to Windows ...")
        add_driver(inf_path, approved)

    result = set_up_windows_printer(queue, package["model"], host, tcp_port)
    if result.returncode != 0:
        raise DriverError(f"Windows couldn't set up the printer with this driver: {' '.join(result.stderr.split())}")
    print(f"  Installed '{queue}' using the vendor driver '{package['model']}'.")
    return queue


# Ports that Windows gives to printers plugged into the computer itself. They
# look like host names, so without this check they'd be taken for one.
LOCAL_PORT_RE = re.compile(r"(usb|lpt|com|dot4_)\d+:?", re.IGNORECASE)


def full_address(address: str, kind: str = "office") -> str:
    """Turns a plain "192.168.1.50" or "printer.lan:9100" into a full address.
    Without a port it becomes IPP, which most network printers understand. Many
    label and receipt printers don't, so for those it becomes port 9100."""
    address = address.strip()
    match = re.fullmatch(r"([A-Za-z0-9._-]+)(?::(\d{1,5}))?", address)
    if not match:
        return address
    host, port = match.groups()
    if kind in LABEL_KINDS and port is None:
        port = "9100"
    return f"ipp://{host}/ipp/print" if port in (None, "631") else f"socket://{host}:{port}"


def install_printer(printer: dict, server: str = "", key: str | None = None,
                    approved: str | None = None) -> str | None:
    name = printer["name"]
    kind = printer.get("kind") or "office"  # older servers don't send it
    uri = full_address(printer.get("printer_uri") or "", kind)
    print(f"\nInstalling: {name}")

    if not uri:
        print("  No address on file for this printer — ask your admin to add one in the")
        print("  PrintBridge console (Printers > Address).")
        return None
    if LOCAL_PORT_RE.fullmatch(printer["printer_uri"].strip()):
        print(f"  '{printer['printer_uri'].strip()}' is a port on one computer, not a network address.")
        print("  PrintBridge only manages network printers, not ones connected by USB.")
        return None

    system = platform.system()
    package = printer.get("driver_package")
    if system in ("Linux", "Darwin"):
        if package:
            print("  A vendor driver is assigned, but the agent only installs those on Windows so far.")
        return install_linux_or_mac(name, uri, kind)
    elif system == "Windows":
        if kind in LABEL_KINDS and not package:
            print("  Not installed: a label or receipt printer needs its maker's driver. Ask your admin to")
            print("  upload it and assign it to this printer in the PrintBridge console.")
            return None
        if package:
            try:
                return install_windows_vendor(name, uri, package, server, key, approved)
            except DriverError as e:
                if kind in LABEL_KINDS:
                    print(f"  Not installed: {e}.")
                    print("  The standard Windows driver isn't tried, because label and receipt printers")
                    print("  can't print what it sends.")
                    return None
                print(f"  Vendor driver not used: {e}.")
                print("  Trying the standard Windows driver instead. Features such as stapling or tray")
                print("  selection may be missing.")
        return install_windows(name, uri)
    else:
        print(f"  Unsupported OS: {system}")
        return None


class _Copy:
    """Keeps what is printed, and still shows it."""

    def __init__(self, shown):
        self.shown, self.kept = shown, ""

    def write(self, text: str) -> int:
        self.kept += text
        if self.shown:  # None in a program without a console window
            self.shown.write(text)
        return len(text)

    def flush(self):
        if self.shown:
            self.shown.flush()


def add_assigned_printers(server: str, key: str, unattended: bool = False) -> tuple[int, int]:
    """Adds the printers that an admin assigned to this computer, and tells the
    server how it went. Returns how many were added and how many failed.

    `unattended` is for the Windows app's scheduled task. Nobody is there to
    notice a wrong server then, so it only takes drivers from one that
    is_confirmed: otherwise someone on the network could answer in the server's
    place, with a driver that is properly signed but has a known security hole."""
    try:
        answer = post_json(server, "/api/agent/assigned", {}, key=key)
    except (OSError, http.client.HTTPException, ValueError) as e:
        print(f"  Could not reach {server}: {e}")
        return 0, 0
    added = failed = 0
    for printer in (answer or {}).get("printers", []):
        package = printer.get("driver_package")
        if unattended and package and not is_confirmed(server):
            package["problem"] = ("drivers are only installed automatically once the server uses HTTPS and a printer was "
                                  "added on this computer since then; add this one there with its quick code")
        output = _Copy(sys.stdout)
        with contextlib.redirect_stdout(output):
            try:
                ok = bool(install_printer(printer, server, key))
            except Exception as e:  # the next printer may still work
                print(f"  Failed: {e}")
                ok = False
        added, failed = added + ok, failed + (not ok)
        lines = [line.strip() for line in output.kept.splitlines() if line.strip()][1:]  # after "Installing: ..."
        note = [line for line in lines if line.startswith("Vendor driver not used")]
        with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
            # If this gets lost, the server hands the printer out again next time.
            post_json(server, f"/api/agent/assigned/{int(printer['id'])}",
                      {"ok": ok, "message": " ".join(note if ok else lines)[:1000]}, key=key)
    return added, failed


def ask(parser: argparse.ArgumentParser, option: str, question: str) -> str:
    """Ask for a missing setting, for people who start the program by
    double-clicking it. Scripts still get an error instead of a hang."""
    answer = input(question).strip() if sys.stdin and sys.stdin.isatty() else ""
    if not answer:
        parser.error(f"{option} is required")
    return answer


def certificate_is_approved(untrusted: UntrustedCertificate, approved: str | None) -> bool:
    if approved is not None:
        return same_fingerprint(untrusted.fingerprint, approved)
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    print(f"{untrusted}. Its SHA-256 fingerprint:\n  {untrusted.fingerprint}")
    print("Your admin can compare it with the one in the console, under System settings.")
    return input("Trust this server? [y/N] ").strip().lower() in ("y", "yes")


def run():
    parser = argparse.ArgumentParser(description="PrintBridge client: adds printers to this computer")
    parser.add_argument("--version", action="version", version=f"PrintBridge client {__version__}")
    parser.add_argument("--server", help="PrintBridge server URL, e.g. http://192.168.1.10:8000")
    parser.add_argument("--code", help="6-character quick code from the admin console")
    parser.add_argument("--assigned", action="store_true",
                         help="Instead of using a code, add the printers that an admin assigned to this computer")
    parser.add_argument("--device-name", default=socket_module.gethostname(), help="Name to register this device as")
    parser.add_argument("--trust-publisher", metavar="NAME",
                         help="Windows: install a vendor driver signed by exactly this publisher without asking")
    parser.add_argument("--trust-certificate", metavar="FINGERPRINT",
                         help="Use a server that made its own HTTPS certificate without asking, if it has this "
                              "SHA-256 fingerprint (shown in the console under System settings)")
    parser.add_argument("--watch-jobs", action="store_true",
                         help="After installing, keep running and report completed print jobs back to the server")
    parser.add_argument("--interval", type=int, default=30,
                         help="Seconds between job checks when using --watch-jobs (default: 30)")
    args = parser.parse_args()
    args.server = args.server or ask(parser, "--server", "Server address, e.g. http://192.168.1.10:8000: ")
    if not args.assigned:
        args.code = args.code or ask(parser, "--code", "Printer's quick code: ")

    typed = args.server
    try:
        args.server = secure_server(typed, lambda untrusted: certificate_is_approved(untrusted, args.trust_certificate))
    except UntrustedCertificate as e:
        sys.exit(f"{e}, and it wasn't approved. If the fingerprint is right, run this again with\n"
                 f"  --trust-certificate {e.fingerprint}")
    if args.server.startswith("https://") and typed.lower().startswith("http://"):
        print(f"This server offers HTTPS, so the connection is encrypted: {args.server}")

    if args.assigned:
        key = load_key(args.server)
        if not key:
            parser.error("this computer isn't paired with that server yet; add a first printer with --code")
        try:
            added, failed = add_assigned_printers(args.server, key)
        except KeyRefused:
            sys.exit(1)
        print(f"\nDone: {added} installed, {failed} failed." if added or failed else "No printers are waiting for this computer.")
        sys.exit(1 if failed else 0)

    print(f"Redeeming code {args.code} against {args.server} ...")
    result = redeem_code(args.server, args.code, args.device_name)
    printers = result.get("printers", [])
    key = result.get("device_key") or load_key(args.server)
    print(f"Server assigned {len(printers)} printer(s) to this device.")

    ok, failed = 0, 0
    watched = []
    for printer in printers:
        queue = install_printer(printer, args.server, key, args.trust_publisher)
        if queue:
            ok += 1
            watched.append({"printer_id": printer["id"], "queue": queue})
        else:
            failed += 1

    print(f"\nDone: {ok} installed, {failed} failed.")

    if args.watch_jobs:
        if not watched:
            print("Nothing installed successfully, so there's nothing to watch.")
        else:
            watch_jobs(args.server, watched, args.interval, key)
    elif failed:
        sys.exit(1)


def main():
    if PACKAGED:
        prepare_packaged_program()
    pause = owns_console()
    try:
        run()
    finally:
        if pause:
            input("\nPress Enter to close this window.")


if __name__ == "__main__":
    main()

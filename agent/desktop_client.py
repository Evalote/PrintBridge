"""
Everything the desktop app does besides drawing windows: remember the server,
sign in, list the printers on this computer and add one by quick code.

The app itself runs without administrator rights. Windows only lets an
administrator add a printer, so for that one step the app starts a second copy
of itself, for which Windows asks permission. That copy does the work with the
same code as the command line client and reports back over a local connection.
"""

import contextlib
import hashlib
import http.client
import http.cookiejar
import http.server
import json
import os
import platform
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import job_reports
import printbridge_agent as agent

CODE_LENGTH = 6


class ClientError(Exception):
    """Something went wrong. The message is shown to the person."""


class UntrustedServer(ClientError):
    """The server made its own HTTPS certificate, and the person has to say
    whether that is right. remember_certificate() is their yes."""

    def __init__(self, untrusted: agent.UntrustedCertificate):
        super().__init__(f"{untrusted}.")
        self.address, self.certificate = untrusted.server, untrusted.certificate
        self.fingerprint, self.changed = untrusted.fingerprint, untrusted.changed


class SignedOut(ClientError):
    """The server wants this person to sign in (again)."""


# ---------- The remembered server ----------

def settings_file() -> Path:
    if platform.system() == "Windows":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return base / "PrintBridge" / "desktop.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "printbridge" / "desktop.json"


def load_settings() -> dict:
    try:
        settings = json.loads(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def save_settings(**changes):
    """Only the server's address, its certificate and the last username go in here, never a password."""
    path = settings_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**load_settings(), **changes}), encoding="utf-8")
    except OSError as e:
        raise ClientError(f"Couldn't save the settings: {e}")


def known_certificates() -> dict:
    """{address: certificate} of servers that made their own."""
    certificates = load_settings().get("certificates")
    return certificates if isinstance(certificates, dict) else {}


def remember_certificate(address: str, certificate: str | None):
    if known_certificates().get(address) != certificate:
        save_settings(certificates={**known_certificates(), address: certificate})


# ---------- Talking to the server ----------

def possible_addresses(text: str) -> list[str]:
    """What someone may mean by "192.168.1.10:8000", "print.example.com" or a
    full address copied from the browser, in the order to try."""
    text = text.strip()
    scheme, separator, rest = text.partition("://")
    if not separator:
        scheme, rest = "", text
    try:
        parts = urllib.parse.urlsplit(f"//{rest}")
        host, port = parts.hostname, parts.port
    except ValueError:
        host = port = None
    if not host or not re.fullmatch(r"[A-Za-z0-9._:-]+", host) or scheme.lower() not in ("", "http", "https"):
        raise ClientError("That doesn't look like a server address. Example: 192.168.1.10:8000")
    host = f"[{host}]" if ":" in host else host
    if scheme:
        return [f"{scheme.lower()}://{host}" + (f":{port}" if port else "")]
    if port:
        return [f"http://{host}:{port}", f"https://{host}:{port}"]
    return [f"https://{host}", f"http://{host}:8000", f"http://{host}"]


class Server:
    """A PrintBridge server and, once signed in, this person's session. The
    session is only kept in memory, so closing the app signs them out."""

    def __init__(self, address: str, info: dict, certificate: str | None = None):
        self.address, self.certificate = address, certificate
        self.login_required = bool(info.get("login_required"))
        self.providers = [p for p in info.get("providers", []) if p in ("google", "microsoft")]
        self.password_reset = bool(info.get("password_reset"))
        self.sign_out()

    def sign_out(self):
        cookies = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self._opener = urllib.request.build_opener(
            cookies, urllib.request.HTTPSHandler(context=agent.tls_context(self.certificate)))

    def remember(self):
        save_settings(server=self.address)
        remember_certificate(self.address, self.certificate)

    def request(self, path: str, payload: dict | None = None):
        return _request(self._opener, self.address + path, payload)

    def sign_in(self, username: str, password: str):
        """`username` can be an email too. Servers up to 0.1.0 only know the field "email"."""
        self.request("/auth/login/local", {"username": username, "email": username, "password": password})

    def person(self) -> str:
        me = self.request("/api/client/me")
        return me.get("name") or me.get("username") or me.get("email") or ""

    def printers(self) -> list[dict]:
        return self.request("/api/printers")

    def assigned(self) -> list[int]:
        """The ids of the printers an admin assigned to this person. Servers up to 0.2.0 don't know this."""
        try:
            return self.request("/api/client/assigned")["printers"]
        except ClientError as e:
            if isinstance(e.__cause__, urllib.error.HTTPError) and e.__cause__.code == 404:
                return []
            raise


def _request(opener, url: str, payload: dict | None = None, timeout: float = 10):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())["detail"]
        except (ValueError, KeyError, TypeError, OSError):
            detail = None
        message = detail if isinstance(detail, str) else f"The server answered with error {e.code}."
        raise (SignedOut if e.code == 401 else ClientError)(message) from e
    except ValueError as e:
        raise ClientError("The server's answer wasn't understood.") from e
    except (OSError, http.client.HTTPException) as e:
        raise ClientError(f"The server can't be reached ({getattr(e, 'reason', None) or e}).") from e


def connect(text: str) -> Server:
    """Finds the PrintBridge server someone means, or raises ClientError. If it
    offers HTTPS, the address it returns uses that."""
    answered = False
    problem = None
    for address in possible_addresses(text):
        try:
            final, certificate, info = agent.find_server(address, known_certificates().get(agent.https_address(address)))
            parts = urllib.parse.urlsplit(final)
            return Server(f"{parts.scheme}://{parts.netloc}", info, certificate)
        except agent.UntrustedCertificate as e:
            raise UntrustedServer(e) from e
        except (urllib.error.HTTPError, ValueError):
            answered = True
        except (OSError, http.client.HTTPException) as e:
            problem = f"The server can't be reached ({getattr(e, 'reason', None) or e})."
    if answered:
        raise ClientError("Something answered there, but not a PrintBridge server that works with this app. "
                          "Check the address, or ask your admin to update the server.")
    raise ClientError(f"{problem} Check the address and that you're on the right network.")


class BrowserSignIn:
    """Signs in with Google or Microsoft in the person's own browser. The
    server hands the result to this computer only; see app/addons.py."""

    PAGE = ("<!doctype html><meta charset=utf-8><title>PrintBridge</title>"
            "<body style='font:16px system-ui;text-align:center;padding-top:20vh'>"
            "<h2>Back to PrintBridge</h2><p>You can close this tab and return to the app.").encode()

    def __init__(self, server: Server, provider: str):
        self.server, self.provider = server, provider
        self._cancelled = threading.Event()

    def cancel(self):
        self._cancelled.set()

    def run(self, timeout: float = 300, open_browser=webbrowser.open) -> bool:
        """True once signed in, False if it was cancelled."""
        codes: queue.Queue[str] = queue.Queue()
        page = self.PAGE

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 5

            def do_GET(self):
                code = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("code")
                self.send_response(200 if code else 404)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                if code:
                    self.wfile.write(page)
                    codes.put(code[0])

            def log_message(self, *args):
                pass

        verifier = secrets.token_urlsafe(32)
        challenge = hashlib.sha256(verifier.encode()).hexdigest()
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as listener:
            threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
            try:
                query = urllib.parse.urlencode({"port": listener.server_port, "challenge": challenge})
                open_browser(f"{self.server.address}/auth/desktop/{self.provider}?{query}")
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline and not self._cancelled.is_set():
                    try:
                        code = codes.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    try:
                        self.server.request("/auth/desktop-session", {"code": code, "verifier": verifier})
                        return True
                    except SignedOut:
                        continue  # not our code: any web page can call this address
            finally:
                listener.shutdown()
        if self._cancelled.is_set():
            return False
        raise ClientError("The sign-in in your browser wasn't finished in time. Try again.")


# ---------- Printers on this computer ----------

def _windows_printers() -> list[tuple[str, str]]:
    """(name, port) of every printer, from Windows itself."""
    import ctypes
    from ctypes import wintypes

    text, number, pointer = wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p

    class PrinterInfo(ctypes.Structure):  # PRINTER_INFO_2W
        _fields_ = [("server", text), ("name", text), ("share", text), ("port", text), ("driver", text),
                    ("comment", text), ("location", text), ("devmode", pointer), ("separator", text),
                    ("processor", text), ("datatype", text), ("parameters", text), ("security", pointer),
                    ("attributes", number), ("priority", number), ("default_priority", number),
                    ("start", number), ("until", number), ("status", number), ("jobs", number), ("ppm", number)]

    spooler = ctypes.WinDLL("winspool.drv", use_last_error=True)
    spooler.EnumPrintersW.argtypes = [number, text, number, pointer, number,
                                      ctypes.POINTER(number), ctypes.POINTER(number)]
    needed, count = number(0), number(0)
    size = 0
    for _ in range(3):  # a printer may be added between asking for the size and the list
        buffer = ctypes.create_string_buffer(max(size, 1))
        if spooler.EnumPrintersW(2, None, 2, buffer, size, ctypes.byref(needed), ctypes.byref(count)):
            entries = ctypes.cast(buffer, ctypes.POINTER(PrinterInfo))
            return [(entries[i].name or "", entries[i].port or "") for i in range(count.value)]
        if ctypes.get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
        size = needed.value
    raise ClientError(f"Windows couldn't list the printers ({ctypes.FormatError(ctypes.get_last_error()).strip()})")


def _cups_queues() -> list[str]:
    if not shutil.which("lpstat"):
        return []
    try:
        result = subprocess.run(["lpstat", "-e"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    return result.stdout.split()


def full_location(printer: dict) -> str:
    """Servers up to 0.2.0 only have "location", which is the room or area now."""
    return ", ".join(filter(None, (printer.get(field) for field in ("building", "floor", "location"))))


def added_printers(known: list[dict]) -> list[dict]:
    """The PrintBridge printers that are on this computer right now, also ones
    added with the command line client. `known` is the server's list, which has
    the proper names: the print system only holds a simplified one."""
    by_queue = {agent.sanitize_queue_name(p["name"]): p for p in known}
    if platform.system() == "Windows":
        # The client names every port it makes PB_..., so others are left out.
        queues = [name for name, port in _windows_printers() if port.startswith("PB_")]
    else:
        queues = [name for name in _cups_queues() if name in by_queue]
    printers = []
    for name in queues:
        match = by_queue.get(name)
        printers.append({
            "queue": name,
            "name": match["name"] if match else name.replace("_", " "),
            "location": full_location(match) if match else "",
        })
    return sorted(printers, key=lambda p: p["name"].lower())


def waiting_printers(known: list[dict], assigned: list[int], added: list[dict]) -> list[dict]:
    """The printers assigned to this person that aren't on this computer yet."""
    queues = {p["queue"] for p in added}
    return sorted(({"name": p["name"], "location": full_location(p), "quick_code": p.get("quick_code")} for p in known
                   if p["id"] in assigned and agent.sanitize_queue_name(p["name"]) not in queues),
                  key=lambda p: p["name"].lower())


# ---------- Adding a printer ----------

def clean_code(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", text.upper())[:CODE_LENGTH]


def check_code(code: str, known: list[dict]) -> dict:
    """The printer a code belongs to. Checked first, so nobody is asked for an
    administrator's password because of a typing mistake."""
    if len(code) != CODE_LENGTH:
        raise ClientError(f"A quick code has {CODE_LENGTH} characters.")
    printer = next((p for p in known if p.get("quick_code") == code), None)
    if not printer:
        raise ClientError("No printer has this code. Check it with whoever gave it to you.")
    # Not "used_up": this computer may be one of those that used it. The server knows.
    if printer.get("code_status") == "expired":
        raise ClientError("This quick code has expired. Ask your administrator for a new one.")
    # With a vendor driver assigned, or for a label printer, adding it again can
    # switch it to another driver.
    if not printer.get("driver_id") and printer.get("kind") not in agent.LABEL_KINDS:
        queue_name = agent.sanitize_queue_name(printer["name"])
        if any(p["queue"] == queue_name for p in added_printers(known)):
            raise ClientError(f"{printer['name']} is already on this computer.")
    return printer


class _Lines:
    """Passes on what the command line client prints, line by line."""

    def __init__(self, report):
        self.report, self.lines, self._rest = report, [], ""

    def write(self, text: str) -> int:
        *lines, self._rest = (self._rest + text).split("\n")
        for line in filter(None, (line.strip() for line in lines)):
            self.lines.append(line)
            self.report(line)
        return len(text)

    def flush(self):
        pass


def install(server: str, code: str, report=lambda line: None, fingerprint: str = "") -> dict:
    """Pairs this computer and installs the printer, right here. `fingerprint` is
    that of the certificate the person's app uses. Returns {"ok", "message", "log"}."""
    output = _Lines(report)
    with contextlib.redirect_stdout(output):
        try:
            server = agent.secure_server(server, lambda untrusted: untrusted.fingerprint == fingerprint)
            result = agent.redeem_code(server, code, socket.gethostname())
            key = result.get("device_key") or agent.load_key(server)
            failed = [p["name"] for p in result["printers"] if not agent.install_printer(p, server, key)]
        except SystemExit:  # the client has printed why
            reason = output.lines[-1] if output.lines else "The server refused this code."
            return {"ok": False, "message": re.sub(r"^Server rejected request to \S+: ", "", reason), "log": output.lines}
        except Exception as e:
            return {"ok": False, "message": f"Something went wrong: {e}", "log": output.lines}
    if failed:
        return {"ok": False, "message": f"{failed[0]} couldn't be added.", "log": output.lines}
    note = next((line for line in output.lines if line.startswith("Vendor driver not used")), None)
    names = " and ".join(p["name"] for p in result["printers"])
    return {"ok": True, "message": f"{names} is ready to use.", "note": note, "log": output.lines}


def add_printer(server: str, code: str, report=lambda line: None, program: list[str] | None = None,
                certificate: str | None = None) -> dict:
    """Adds a printer, with Windows' permission prompt where one is needed."""
    fingerprint = agent.fingerprint(certificate) if certificate else ""
    if platform.system() != "Windows":
        return install(server, code, report, fingerprint)
    token = secrets.token_urlsafe(24)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(0.5)
        port = str(listener.getsockname()[1])
        helper = _start_as_administrator((program or this_program()) + ["--add-printer", server, code, port, token]
                                         + ([fingerprint] if fingerprint else []))
        while True:
            running = helper.running()
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                if running:
                    continue
                raise ClientError("The part of PrintBridge that adds printers stopped unexpectedly. Try again.")
            result = _read_result(connection, token, report)
            if result:
                return result


def _read_result(connection: socket.socket, token: str, report) -> dict | None:
    """What the administrator copy says, or None if this isn't that copy."""
    connection.settimeout(5)  # until it has proved who it is
    with connection, connection.makefile("r", encoding="utf-8") as lines:
        try:
            if not secrets.compare_digest(lines.readline(200).strip().encode(), token.encode()):
                return None
        except OSError:
            return None
        connection.settimeout(None)  # a driver can take minutes, or wait for an answer
        try:
            for line in lines:
                message = json.loads(line)
                if "result" in message:
                    return message["result"]
                report(message["line"])
        except (OSError, ValueError, KeyError):
            pass
    raise ClientError("The part of PrintBridge that adds printers stopped unexpectedly. Try again.")


def this_program() -> list[str]:
    if agent.PACKAGED:
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve().parent / "printbridge_desktop.py")]


class _Helper:
    def __init__(self, handle):
        self._handle = handle

    def running(self) -> bool:
        import ctypes
        if not self._handle:
            return True  # Windows didn't let us follow it
        return ctypes.windll.kernel32.WaitForSingleObject(ctypes.c_void_p(self._handle), 0) == 258  # WAIT_TIMEOUT


def _start_as_administrator(command: list[str]) -> _Helper:
    import ctypes
    from ctypes import wintypes

    class ExecuteInfo(ctypes.Structure):  # SHELLEXECUTEINFOW
        _fields_ = [("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("window", wintypes.HWND),
                    ("verb", wintypes.LPCWSTR), ("file", wintypes.LPCWSTR), ("parameters", wintypes.LPCWSTR),
                    ("directory", wintypes.LPCWSTR), ("show", ctypes.c_int), ("instance", wintypes.HINSTANCE),
                    ("id_list", ctypes.c_void_p), ("class_name", wintypes.LPCWSTR), ("class_key", wintypes.HKEY),
                    ("hot_key", wintypes.DWORD), ("icon", wintypes.HANDLE), ("process", wintypes.HANDLE)]

    info = ExecuteInfo(size=ctypes.sizeof(ExecuteInfo), verb="runas", file=command[0],
                       parameters=subprocess.list2cmdline(command[1:]), show=1)
    info.mask = 0x40 | 0x100 | 0x400  # keep the process handle, wait for the prompt, no error windows
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == 1223:  # ERROR_CANCELLED
            raise ClientError("Nothing was added, because Windows needs an administrator's permission to add a printer.")
        raise ClientError(f"Windows couldn't start the installation ({ctypes.FormatError(error).strip()}).")
    return _Helper(info.process)


def _ask_about_publisher(name: str) -> bool:
    """Asked by the administrator copy itself, so no ordinary program can
    answer for the person."""
    import ctypes
    text = (f"This printer's driver is signed by:\n\n{name}\n\n"
            "Windows needs your approval to install a driver from this publisher. Install it?")
    question, no_is_default, in_front = 0x20 | 0x04, 0x100, 0x40000 | 0x10000
    return ctypes.windll.user32.MessageBoxW(None, text, "PrintBridge", question | no_is_default | in_front) == 6  # Yes


def run_as_helper(server: str, code: str, port: str, token: str, fingerprint: str = ""):
    """The administrator copy: adds the printer and reports to the app."""
    if agent.PACKAGED:
        agent.prepare_packaged_program()
    agent.ask_about_publisher = _ask_about_publisher
    with socket.create_connection(("127.0.0.1", int(port)), timeout=10) as connection:
        def send(message):
            # Finish the installation even if the app was closed meanwhile.
            with contextlib.suppress(OSError):
                connection.sendall(json.dumps(message).encode() + b"\n")

        connection.sendall(token.encode() + b"\n")
        result = install(server, code, lambda line: send({"line": line}), fingerprint)
        if result["ok"]:
            try:
                job_reports.set_up()
            except agent.DriverError as e:
                result["note"] = result["note"] or f"Its print jobs won't show on the dashboard: {e}."
        send({"result": result})

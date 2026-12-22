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
import os
import platform
import re
import shutil
import socket as socket_module
import subprocess
import sys
import time
import urllib.error
import urllib.request
import json
from datetime import datetime
from pathlib import Path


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


def _read_keys() -> dict:
    try:
        keys = json.loads(key_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return keys if isinstance(keys, dict) else {}


def load_key(server: str) -> str | None:
    return _read_keys().get(server.rstrip("/"))


def _restrict_windows_folder(folder: Path):
    """Let only Administrators and SYSTEM open the folder. The numbers are
    those accounts' fixed IDs, so this works in every Windows language."""
    for args in (["/setowner", "*S-1-5-32-544"],
                 ["/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"]):
        subprocess.run(["icacls", str(folder), *args], check=True, capture_output=True, timeout=15)


def save_key(server: str, key: str):
    """Remember the key for this server. Keys are stored per server address,
    so one server is never sent another server's key."""
    path = key_file()
    temp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if platform.system() == "Windows":
            _restrict_windows_folder(path.parent)
        keys = {**_read_keys(), server.rstrip("/"): key}
        temp.unlink(missing_ok=True)
        # 0o600 from the moment it exists: only this user can read it.
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(keys, f)
        os.replace(temp, path)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  Couldn't save this computer's key to {path}: {e}")
        print("  Pairing still works, but this computer will be listed as new next time.")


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
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            ["lpstat", "-W", "completed", "-o"],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        return []

    jobs = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        m = CUPS_COMPLETED_LINE_RE.match(line)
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

        jobs.append({
            "external_job_id": queue_job,
            # lpstat doesn't expose the original document title, only who
            # printed it — using a placeholder here would be dishonest, so
            # this reflects exactly what's actually knowable.
            "job_name": f"Print job (by {user})",
            "pages": None,
            "completed_at": completed_at,
        })
    return jobs


def get_completed_jobs_windows(queue: str, since_seconds: int = 3600) -> list[dict]:
    """Best-effort completed-job history on Windows, via the Print Service
    event log (event ID 307 = a document finished printing).

    IMPORTANT — untested: I don't have a Windows machine to verify this
    against, unlike the CUPS path above which was tested against a real
    completed job. The event log this reads from is also OFF by default;
    enable it first with (as Administrator):
        wevtutil sl Microsoft-Windows-PrintService/Operational /e:true
    If this comes back empty even after real print jobs completed, that log
    not being enabled is the first thing to check.
    """
    ps_script = f"""
$ErrorActionPreference = 'SilentlyContinue'
$since = (Get-Date).AddSeconds(-{since_seconds})
Get-WinEvent -FilterHashtable @{{LogName='Microsoft-Windows-PrintService/Operational'; Id=307; StartTime=$since}} |
    Where-Object {{ $_.Message -like "*{queue}*" }} |
    ForEach-Object {{
        [PSCustomObject]@{{
            RecordId = $_.RecordId
            TimeCreated = $_.TimeCreated.ToUniversalTime().ToString("o")
            Message = $_.Message
        }}
    }} | ConvertTo-Json -Compress
"""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, timeout=15,
        )
    except FileNotFoundError:
        return []

    output = result.stdout.strip()
    if not output:
        return []

    try:
        events = json.loads(output)
    except json.JSONDecodeError:
        return []
    if isinstance(events, dict):
        events = [events]

    jobs = []
    for ev in events:
        record_id = ev.get("RecordId")
        message = ev.get("Message", "")
        # Typical message: "Document 12, <name> owned by <user> ... printed
        # on <printer> ... pages printed: N"
        pages_match = re.search(r"pages printed:\s*(\d+)", message, re.IGNORECASE)
        name_match = re.search(r"Document \d+, (.+?) owned by", message)

        completed_at = None
        try:
            completed_at = datetime.fromisoformat(ev["TimeCreated"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError):
            pass

        jobs.append({
            "external_job_id": f"{queue}-evt{record_id}",
            "job_name": name_match.group(1) if name_match else "Print job",
            "pages": int(pages_match.group(1)) if pages_match else None,
            "completed_at": completed_at,
        })
    return jobs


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
    return result


def sanitize_queue_name(name: str) -> str:
    """CUPS/Windows printer names can't contain spaces or most punctuation."""
    return "".join(c if c.isalnum() else "_" for c in name).strip("_") or "printer"


def install_linux_or_mac(name: str, uri: str) -> str | None:
    if not shutil.which("lpadmin"):
        print("  lpadmin not found. Install CUPS first:")
        print("    Linux (Debian/Ubuntu): sudo apt install cups cups-client")
        print("    macOS: CUPS ships with the OS — this shouldn't happen. Check your PATH.")
        return None

    queue = sanitize_queue_name(name)

    # Try driverless IPP Everywhere first — works for most printers made since
    # ~2015 and needs no vendor driver at all. It has to contact the printer
    # to ask about its capabilities, so give it a real but bounded timeout.
    print(f"  Trying driverless setup (IPP Everywhere) against {uri} ...")
    result = subprocess.run(
        ["lpadmin", "-p", queue, "-E", "-v", uri, "-m", "everywhere"],
        capture_output=True, text=True, timeout=15,
    )
    if result.returncode == 0:
        print(f"  Installed '{queue}' using driverless IPP Everywhere.")
        return queue

    print(f"  Driverless setup didn't succeed ({result.stderr.strip() or 'no response from printer'}).")
    print(f"  Falling back to a raw queue (works without contacting the printer, but won't do")
    print(f"  vendor-specific things like stapling or tray selection).")

    result = subprocess.run(
        ["lpadmin", "-p", queue, "-E", "-v", uri, "-m", "raw"],
        capture_output=True, text=True, timeout=15,
    )
    if result.returncode == 0:
        print(f"  Installed '{queue}' as a raw queue.")
        return queue

    print(f"  Failed: {result.stderr.strip()}")
    print(f"  (On Linux, adding printers usually needs your user in the 'lpadmin' group, or sudo.)")
    return None


def install_windows(name: str, uri: str) -> str | None:
    queue = sanitize_queue_name(name)

    # Pull a host/IP out of the URI (ipp://host/... or socket://host:port)
    host = uri.split("://", 1)[-1].split("/")[0].split(":")[0]
    # `host` is interpolated into a PowerShell script that runs elevated, and it
    # comes from the server — so only allow hostname/IP characters. Without
    # this, a hostile or compromised server could run commands on the client.
    if not host or not re.fullmatch(r"[A-Za-z0-9._-]+", host):
        print(f"  Could not parse a safe host from address '{uri}'.")
        return None

    port_name = f"PB_{queue}"
    ps_script = f"""
$ErrorActionPreference = 'Stop'
try {{
    Add-PrinterPort -Name "{port_name}" -PrinterHostAddress "{host}" -ErrorAction SilentlyContinue
    Add-Printer -Name "{queue}" -PortName "{port_name}" -DriverName "Microsoft IPP Class Driver"
    Write-Output "OK"
}} catch {{
    Write-Output "FAILED: $_"
}}
"""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, timeout=20,
        )
    except FileNotFoundError:
        print("  PowerShell not found — this needs to run on Windows.")
        return None

    output = result.stdout.strip()
    if "OK" in output:
        print(f"  Installed '{queue}' using the Microsoft IPP Class Driver.")
        return queue

    print(f"  Failed: {output or result.stderr.strip()}")
    print(f"  (This usually needs to run as Administrator, and works best for IPP printers —")
    print(f"  older raw/socket printers on Windows need a matching OEM driver installed first.)")
    return None


def install_printer(printer: dict) -> str | None:
    name = printer["name"]
    uri = printer.get("printer_uri")
    print(f"\nInstalling: {name}")

    if not uri:
        print("  No address on file for this printer — ask your admin to add one in the")
        print("  PrintBridge console (Printers > Address).")
        return None

    system = platform.system()
    if system in ("Linux", "Darwin"):
        return install_linux_or_mac(name, uri)
    elif system == "Windows":
        return install_windows(name, uri)
    else:
        print(f"  Unsupported OS: {system}")
        return None


def main():
    parser = argparse.ArgumentParser(description="PrintBridge client agent")
    parser.add_argument("--server", required=True, help="PrintBridge server URL, e.g. http://192.168.1.10:8000")
    parser.add_argument("--code", required=True, help="6-character quick code from the admin console")
    parser.add_argument("--device-name", default=socket_module.gethostname(), help="Name to register this device as")
    parser.add_argument("--watch-jobs", action="store_true",
                         help="After installing, keep running and report completed print jobs back to the server")
    parser.add_argument("--interval", type=int, default=30,
                         help="Seconds between job checks when using --watch-jobs (default: 30)")
    args = parser.parse_args()

    print(f"Redeeming code {args.code} against {args.server} ...")
    result = redeem_code(args.server, args.code, args.device_name)
    printers = result.get("printers", [])
    key = result.get("device_key") or load_key(args.server)
    print(f"Server assigned {len(printers)} printer(s) to this device.")

    ok, failed = 0, 0
    watched = []
    for printer in printers:
        queue = install_printer(printer)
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


if __name__ == "__main__":
    main()

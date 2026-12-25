"""
Tells the server which documents were printed, for the Windows desktop app, and
adds printers that an admin assigned to this computer.

Adding a printer turns on Windows' print log and makes a scheduled task, which
starts this program every few minutes with --report-jobs. So jobs are counted
while the app is closed too, and whoever is signed in to Windows. The task runs
as SYSTEM, because only administrators and SYSTEM can read this computer's key.
"""

import http.client
import json
import os
import platform
import sys
import time
import urllib.request
from pathlib import Path

import printbridge_agent as agent

TASK = "PrintBridge print jobs"  # also in scripts/desktop_installer.iss
FIRST_LOOK_BACK = 3600  # seconds, the same as the command line client

SET_UP_PS = """
$ErrorActionPreference = 'Stop'
try {
    & "$env:SystemRoot\\System32\\wevtutil.exe" sl Microsoft-Windows-PrintService/Operational /e:true
    if ($LASTEXITCODE) { throw "the print log couldn't be turned on" }
    $minutes = New-TimeSpan -Minutes 5
    Register-ScheduledTask -Force -TaskName $env:PB_TASK `
        -Description 'Tells the PrintBridge server which documents were printed, and adds printers that an admin assigned to this computer.' `
        -Action (New-ScheduledTaskAction -Execute $env:PB_PROGRAM -Argument '--report-jobs') `
        -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval $minutes) `
        -Principal (New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount) `
        -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)) | Out-Null
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def can_run_as_system() -> bool:
    """Only the installed program may: a file that ordinary users can change
    must never be started with SYSTEM's rights."""
    if platform.system() != "Windows" or not agent.PACKAGED:
        return False
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files")).resolve()
    return Path(sys.executable).resolve().is_relative_to(program_files)


def set_up():
    """Needs administrator rights. Raises DriverError if Windows refuses."""
    if not can_run_as_system() or not agent.read_keys():
        return
    result = agent.run_windows(
        [agent.windows_tool(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive",
         "-Command", SET_UP_PS],
        timeout=120, env={**os.environ, "PB_TASK": TASK, "PB_PROGRAM": sys.executable})
    if result.returncode != 0:
        raise agent.DriverError(" ".join(result.stderr.split()) or "Windows didn't say why")


def progress_file() -> Path:
    return agent.key_file().with_name("jobs.json")


def _load_progress() -> dict:
    """{server: {"since": time of the last job dealt with, "queues": {name on this computer: printer id}}}"""
    try:
        progress = json.loads(progress_file().read_text(encoding="utf-8"))
        return {server: {"since": float(p["since"]), "queues": dict(p["queues"])} for server, p in progress.items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _update_queues(server: str, key: str, queues: dict):
    """Asks which printers this computer has. A printer that was renamed on the
    server keeps its old name on this computer, so known names are kept."""
    request = urllib.request.Request(f"{server}/api/agent/printers")
    request.add_unredirected_header("Authorization", f"Bearer {key}")
    with agent.open_url(request, server, timeout=10) as response:
        printers = {p["id"]: agent.sanitize_queue_name(p["name"]) for p in json.loads(response.read())}
    for queue in [q for q, printer_id in queues.items() if printer_id not in printers]:
        del queues[queue]
    queues.update({queue: printer_id for printer_id, queue in printers.items()})


def _report(server: str, key: str, mine: dict, events: list[dict]) -> bool:
    """Reports to one server. `mine` only moves past jobs that the server has,
    so a server that is off for a while gets them later."""
    new = [e for e in events if e["TimeCreated"] / 1000 > mine["since"]]
    if not new and mine["queues"]:
        return True
    try:
        _update_queues(server, key, mine["queues"])
        for event in new:
            queue = event["Queue"]
            if queue in mine["queues"]:
                job = {"printer_id": mine["queues"][queue], **agent.windows_job(event, queue)}
                if agent.post_json(server, "/api/print-jobs", job, key=key) is None:
                    return False
            mine["since"] = event["TimeCreated"] / 1000
    except (agent.KeyRefused, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as e:
        print(f"  {server}: {e}")
        return False
    return True


def report_new_jobs() -> bool:
    """One round, for every server this computer has a key for."""
    if not agent.read_keys():
        return True
    trusted = True
    for server in agent.read_keys():
        try:
            agent.secure_server(server)  # switches to HTTPS once the server offers it
        except agent.UntrustedCertificate as e:
            print(f"  {server}: {e}")
            trusted = False
    keys = agent.read_keys()
    now, before = time.time(), _load_progress()
    before = {**{agent.https_address(server): p for server, p in before.items()}, **before}
    progress = {}
    for server in keys:
        mine = before.get(server) or {"since": now - FIRST_LOOK_BACK, "queues": {}}
        mine["since"] = min(mine["since"], now)  # the clock may have been set back
        progress[server] = mine
    oldest = min(p["since"] for p in progress.values())
    events = sorted(agent.windows_print_events(int(now - oldest) + 60), key=lambda e: e["TimeCreated"])
    try:
        return all([_report(server, key, progress[server], events) for server, key in keys.items()]) and trusted
    finally:
        agent.write_private_json(progress_file(), progress)


def add_assigned_printers() -> bool:
    """For every server this computer has a key for. Only the installed program
    runs this, as SYSTEM, so nobody is asked anything. Printers are never removed."""
    all_added = True
    for server, key in agent.read_keys().items():
        try:
            _, failed = agent.add_assigned_printers(server, key, unattended=True)
            all_added = all_added and not failed
        except agent.KeyRefused:
            all_added = False
    return all_added


def run(option: str) -> int:
    """No window can be shown here, so problems only end up in the exit code,
    which Task Scheduler shows as the task's last result."""
    try:
        if agent.PACKAGED:
            agent.prepare_packaged_program()
        if option == "--report-jobs":
            # In this order, so that a slow driver doesn't hold up the reports.
            reported = report_new_jobs()
            return 0 if add_assigned_printers() and reported else 1
        set_up()
        return 0
    except Exception as e:
        print(f"  {e}")
        return 1

"""
Installs the Windows desktop app for real, adds a printer with it, prints a
page and waits for the job on the server, opens the app's window and removes it
again. The printer is a stand-in: a socket on this computer. Run as Administrator on a disposable machine:

    python scripts/e2e_desktop.py <setup.exe> <server.exe> <folder for a screenshot>

Running as an administrator means Windows shows no permission prompt, so that
prompt itself isn't tested.
"""
import ctypes
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import desktop_client as desktop  # noqa: E402
import job_reports  # noqa: E402
import printbridge_agent as agent  # noqa: E402

BASE = "http://127.0.0.1:8896"
APP = Path(os.environ["ProgramFiles"]) / "PrintBridge" / "PrintBridge.exe"
SHORTCUTS = [Path(os.environ["PUBLIC"]) / "Desktop" / "PrintBridge.lnk",
             Path(os.environ["ProgramData"]) / "Microsoft/Windows/Start Menu/Programs/PrintBridge.lnk"]


def wait_for(what, condition, seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if found := condition():
                return found
        except (OSError, desktop.ClientError):
            pass
        time.sleep(0.3)
    sys.exit(f"FAILED: {what}")


def post(path, payload):
    request = urllib.request.Request(BASE + path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(request))


def get(path):
    return json.load(urllib.request.urlopen(BASE + path))


def powershell(script):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=120)


def start_fake_printer():
    listener = socket.create_server(("127.0.0.1", 9100))

    def serve():
        while True:
            connection, _ = listener.accept()
            with connection:
                while connection.recv(65536):
                    pass
    threading.Thread(target=serve, daemon=True).start()


def has_task():
    return subprocess.run(["schtasks", "/query", "/tn", job_reports.TASK], capture_output=True).returncode == 0


def print_and_wait_for_the_job(count):
    """Waits for the scheduled task itself, which first runs after a minute."""
    printed = powershell("'Hello from PrintBridge' | Out-Printer -Name PB_Desktop")
    print(printed.stdout, printed.stderr)
    try:
        wait_for("the print job wasn't reported", lambda: get("/api/print-jobs/summary")["total"] >= count, 180)
    except SystemExit:
        print(powershell(
            f"Get-ScheduledTask '{job_reports.TASK}' | Get-ScheduledTaskInfo | Format-List; "
            "Get-PrintJob -PrinterName PB_Desktop | Format-List; "
            "Get-WinEvent -LogName Microsoft-Windows-PrintService/Operational -MaxEvents 15 | Format-List Id, Message; "
            "Get-Content $env:ProgramData\\PrintBridge\\jobs.json").stdout)
        raise
    jobs = get("/api/print-jobs")
    print("Reported:", jobs)
    assert len(jobs) == count and all(j["printer_name"] == "PB Desktop" for j in jobs), jobs


def check_assigned_printer():
    """The scheduled task adds a printer that a server assigned to this computer.
    The server is a pretend one, because assigning needs an add-on."""
    results = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def answer(self, content):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(content).encode())

        def do_GET(self):
            self.answer([] if self.path == "/api/agent/printers" else {"app": "PrintBridge"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/agent/assigned":
                return self.answer({"printers": [] if results else [
                    {"id": 1, "name": "PB Assigned", "printer_uri": "ipp://127.0.0.1/ipp/print", "driver_package": None}]})
            results.append((self.path, body))
            self.answer({})

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 8897), Handler) as listener:
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        agent.save_key("http://127.0.0.1:8897", "key")
        subprocess.run(["schtasks", "/run", "/tn", job_reports.TASK], check=True)
        # If the task was just running, the next time is within 5 minutes.
        wait_for("the assigned printer wasn't added", lambda: results, 400)
        listener.shutdown()
    print("Result:", results)
    assert results == [("/api/agent/assigned/1", {"ok": True, "message": ""})], results
    assert "PB_Assigned" in [name for name, _ in desktop._windows_printers()], "Windows doesn't list it"


def main(setup, server_program, pictures):
    subprocess.run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=180)
    assert APP.is_file(), "the app isn't in Program Files"
    assert all(s.is_file() for s in SHORTCUTS), "a shortcut is missing"
    print("OK: installed, with shortcuts on the desktop and in the Start menu")

    env = {**os.environ, "PRINTBRIDGE_DATA_DIR": tempfile.mkdtemp()}
    server = subprocess.Popen([server_program, "--host", "127.0.0.1", "--port", "8896"], env=env)
    app = None
    try:
        connected = wait_for("the server didn't start", lambda: desktop.connect(BASE))
        code = post("/api/printers", {"name": "PB Desktop", "location": "Lab",
                                      "printer_uri": "ipp://127.0.0.1/ipp/print"})["quick_code"]
        desktop.check_code(code, connected.printers())
        result = desktop.add_printer(BASE, code, lambda line: print(f"  {line}"), program=[str(APP)])
        assert result["ok"], result
        added = desktop.added_printers(connected.printers())
        assert {"queue": "PB_Desktop", "name": "PB Desktop", "location": "Lab"} in added, added
        print("OK: the installed app added a printer, and Windows lists it")

        assert has_task(), "the task that reports print jobs is missing"
        start_fake_printer()
        print_and_wait_for_the_job(1)
        print("OK: the scheduled task reported the print job, with the app closed")

        # A computer where the version without job reports added the printer.
        subprocess.run(["schtasks", "/delete", "/tn", job_reports.TASK, "/f"], check=True)
        subprocess.run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=180)
        assert has_task(), "updating didn't set up job reports"
        print_and_wait_for_the_job(2)
        print("OK: after an update, jobs of printers added earlier are reported, each once")

        check_assigned_printer()
        print("OK: the scheduled task added a printer that was assigned to this computer")

        refused = desktop.add_printer(BASE, "ZZZZZZ", program=[str(APP)])
        assert (refused["ok"], refused["message"]) == (False, "Invalid code"), refused
        print("OK: a wrong code is reported")

        post("/api/users", {"email": "alex@example.com", "password": "password1", "name": "Alex"})
        desktop.save_settings(server=BASE)
        app = subprocess.Popen([str(APP)])
        window = wait_for("the app's window didn't open",
                          lambda: ctypes.windll.user32.FindWindowW(None, "PrintBridge"))
        ctypes.windll.user32.SetForegroundWindow(window)
        time.sleep(4)
        assert app.poll() is None, "the app closed by itself"
        from PIL import ImageGrab
        Path(pictures).mkdir(exist_ok=True)
        ImageGrab.grab().save(Path(pictures) / "installed-app.png")
        print("OK: the installed app opens")
    finally:
        for process in filter(None, (app, server)):
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        subprocess.run(["powershell", "-NoProfile", "-Command", "Remove-Printer -Name PB_Desktop, PB_Assigned"], capture_output=True)

    subprocess.run([str(APP.parent / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True, timeout=120)
    wait_for("the app wasn't removed", lambda: not APP.exists() and not any(s.exists() for s in SHORTCUTS))
    assert not has_task(), "the task that reports print jobs was left behind"
    print("PASSED")


if __name__ == "__main__":
    main(*sys.argv[1:])

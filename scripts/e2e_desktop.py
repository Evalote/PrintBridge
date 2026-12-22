"""
Installs the Windows desktop app for real, adds a printer with it, opens its
window and removes it again. Run as Administrator on a disposable machine:

    python scripts/e2e_desktop.py <setup.exe> <server.exe> <folder for a screenshot>

Running as an administrator means Windows shows no permission prompt, so that
prompt itself isn't tested.
"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import desktop_client as desktop  # noqa: E402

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
        subprocess.run(["powershell", "-NoProfile", "-Command", "Remove-Printer -Name PB_Desktop"], capture_output=True)

    subprocess.run([str(APP.parent / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True, timeout=120)
    wait_for("the app wasn't removed", lambda: not APP.exists() and not any(s.exists() for s in SHORTCUTS))
    print("PASSED")


if __name__ == "__main__":
    main(*sys.argv[1:])

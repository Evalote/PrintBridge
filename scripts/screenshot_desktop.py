"""
Takes a picture of every screen of the desktop app, using a real server with
made-up data. No printer is added to this computer.

    python scripts/screenshot_desktop.py <light|dark> <folder>
"""
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent"), str(ROOT)]
MODE, FOLDER = sys.argv[1], Path(sys.argv[2])
os.environ["PRINTBRIDGE_DATA_DIR"] = tempfile.mkdtemp()
if MODE == "light":  # one of the two sets shows what a server with SSO looks like
    for name in ("GOOGLE", "MICROSOFT"):
        os.environ[f"{name}_CLIENT_ID"] = os.environ[f"{name}_CLIENT_SECRET"] = "made-up"

import customtkinter as ctk  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import ImageGrab  # noqa: E402

import desktop_client as desktop  # noqa: E402
import printbridge_desktop as ui  # noqa: E402
from app import auth, main as server  # noqa: E402

EMAIL, PASSWORD = "alex@example.com", "password1"
on_this_computer = ["Upstairs_Printer", "Warehouse_Labels"]


def add_printer(_address, _code, report, program=None):
    report("Installing: Front Desk LaserJet")
    time.sleep(1.5)
    if MODE == "dark":
        return {"ok": False, "message": "Front Desk LaserJet couldn't be added.", "log": [
            "Installing: Front Desk LaserJet", "Failed: the printer didn't answer.",
            "Check that it is switched on and connected to the network."]}
    on_this_computer.append("Front_Desk_LaserJet")
    return {"ok": True, "message": "Front Desk LaserJet is ready to use.", "log": []}


def start_server() -> tuple[str, str]:
    listener = socket.create_server(("127.0.0.1", 0))
    running = uvicorn.Server(uvicorn.Config(server.app, log_level="error"))
    threading.Thread(target=running.run, kwargs={"sockets": [listener]}, daemon=True).start()
    while not running.started:
        time.sleep(0.05)
    auth.create_local_user(EMAIL, "Alex Morgan", PASSWORD)
    admin = TestClient(server.app)
    admin.post("/auth/login/local", json={"email": EMAIL, "password": PASSWORD})
    codes = [admin.post("/api/printers", json={"name": name, "location": location}).json()["quick_code"]
             for name, location in (("Front Desk LaserJet", "Floor 1, Reception"),
                                    ("Upstairs Printer", "Main office"), ("Warehouse Labels", ""))]
    return f"127.0.0.1:{listener.getsockname()[1]}", codes[0]


def main():
    FOLDER.mkdir(exist_ok=True)
    settings = Path(tempfile.mkdtemp()) / "desktop.json"
    desktop.settings_file = lambda: settings
    desktop._windows_printers = lambda: [(name, "PB_x") for name in on_this_computer]
    desktop._cups_queues = lambda: on_this_computer
    desktop.add_printer = add_printer
    address, code = start_server()

    ctk.set_appearance_mode(MODE)
    ctk.set_widget_scaling(1.5)
    ctk.set_window_scaling(1.5)
    app = ui.App()
    app.geometry("440x620+20+10")

    def wait(seconds):
        end = time.time() + seconds
        while time.time() < end:
            app.update()
            time.sleep(0.01)

    def picture(name):
        wait(1)
        x, y = app.winfo_rootx(), app.winfo_rooty()
        top = app.winfo_y()  # with the title bar
        ImageGrab.grab((app.winfo_x(), top, x + app.winfo_width() + 8, y + app.winfo_height() + 8)).save(
            FOLDER / f"{MODE}-{name}.png")

    app.lift()
    app.attributes("-topmost", True)
    wait(1)
    app.attributes("-topmost", False)
    picture("1-first-time")
    app.view.address.insert(0, address)
    app.view.connect()
    wait(2)
    app.view.email.insert(0, EMAIL)
    picture("2-sign-in")
    app.view.password.insert(0, "wrong")
    app.view.sign_in()
    wait(1)
    picture("3-wrong-password")
    app.view.password.insert(0, PASSWORD)
    app.view.sign_in()
    wait(1)
    picture("4-printers")
    app.view.open_dialog()
    dialog = next(w for w in app.view.winfo_children() if isinstance(w, ui.AddPrinter))
    wait(1)
    dialog.code.insert(0, code)
    picture("5-add-a-printer")
    dialog.add()
    picture("6-adding")
    wait(1.5)
    picture("7-result")
    dialog.close()
    picture("8-printers-after")
    os._exit(0)  # the server's thread never ends


if __name__ == "__main__":
    main()

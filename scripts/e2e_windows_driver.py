"""
End-to-end test of vendor driver installation on real Windows: a real server,
the real agent, the real Windows driver store and print spooler. The printer is
a stand-in, a socket on this computer that records what it is sent.

Run as Administrator on a disposable machine only: it trusts a throwaway root
certificate. Sign the test driver first:
    powershell -File scripts/sign_test_driver.ps1 -Folder <copy of tests/windows_driver>
    python scripts/e2e_windows_driver.py <that copy>
To test the downloadable programs instead of the source code, add their paths:
    python scripts/e2e_windows_driver.py <that copy> <server.exe> <agent.exe>
"""

import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
MODEL = "PrintBridge Test Driver (One)"
PUBLISHER = "PrintBridge throwaway test"


def package(folder: Path, change: dict[str, bytes | None] | None = None) -> bytes:
    """Zips the driver. `change` replaces a file's contents, or drops it if None."""
    files = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} | (change or {})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in files.items():
            if data is not None:
                zf.writestr(f"Driver/{name}", data)
    return buffer.getvalue()


def powershell(script: str) -> str:
    result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                            capture_output=True, text=True, timeout=120)
    return result.stdout.strip()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_printer(received: list[bytes]) -> int:
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            connection, _ = listener.accept()
            with connection:
                while data := connection.recv(65536):
                    received.append(data)

    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1]


def main():
    folder = Path(sys.argv[1])
    server_command = [sys.executable, "-m", "app.serve"]
    agent_command = [sys.executable, str(ROOT / "agent" / "printbridge_agent.py")]
    if len(sys.argv) == 4:
        server_command, agent_command = [sys.argv[2]], [sys.argv[3]]
    received: list[bytes] = []
    printer_port, server_port = fake_printer(received), free_port()
    base = f"http://127.0.0.1:{server_port}"
    data_dir = tempfile.mkdtemp()
    server = subprocess.Popen(
        [*server_command, "--host", "127.0.0.1", "--port", str(server_port)],
        cwd=ROOT, env={**os.environ, "PRINTBRIDGE_DATA_DIR": data_dir})

    def add_and_run(name: str, content: bytes, *options: str, kind: str = "zip", printer_kind: str = "office") -> str:
        driver = httpx.post(f"{base}/api/drivers", data={"vendor": "Test"}, timeout=60,
                            files={"file": (f"{name}.{kind}", content)}).json()
        assert MODEL in driver["windows_models"], driver
        known = {p["name"]: p for p in httpx.get(f"{base}/api/printers").json()}
        printer = known.get(name) or httpx.post(f"{base}/api/printers", json={
            "name": name, "printer_uri": f"socket://127.0.0.1:{printer_port}", "kind": printer_kind}).json()
        httpx.post(f"{base}/api/printers/{printer['id']}/driver",
                   json={"driver_id": driver["id"], "driver_model": MODEL}).raise_for_status()
        result = subprocess.run(
            [*agent_command, "--server", base, "--code", printer["quick_code"], *options],
            capture_output=True, text=True, timeout=600)
        print(f"----- {name}\n{result.stdout}{result.stderr}", flush=True)
        return result.stdout

    def driver_of(queue: str) -> str:
        return powershell(f"(Get-Printer -Name '{queue}').DriverName")

    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{base}/api/printers", timeout=2)
                break
            except OSError:
                time.sleep(0.5)

        out = add_and_run("Unknown", package(folder))
        assert "doesn't trust its publisher" in out, "a package from an unknown publisher was accepted"
        # Now it has a certificate Windows can verify, like a vendor that signs its
        # own drivers, but nobody has approved the publisher yet.
        subprocess.run(["certutil", "-addstore", "Root", f"{folder}.cer"], check=True, capture_output=True)
        out = add_and_run("Unapproved", package(folder))
        assert f"publisher, {PUBLISHER}, wasn't approved" in out, "an unapproved publisher was accepted"
        approve = ("--trust-publisher", PUBLISHER)

        gpd = (folder / "pbtest.gpd").read_bytes()
        out = add_and_run("Changed", package(folder, {"pbtest.gpd": gpd + b"\r\n*% changed\r\n"}), *approve)
        assert "changed after it was signed" in out, "a changed package was accepted"
        out = add_and_run("Unsigned", package(folder, {"pbtest.cat": None}), *approve)
        assert "it isn't signed" in out, "an unsigned package was accepted"
        assert MODEL not in {driver_of(q) for q in ("Unknown", "Unapproved", "Changed", "Unsigned")}
        print("OK: unknown-publisher, changed and unsigned packages are refused without a prompt")
        print("Fallback queue driver:", repr(driver_of("Changed")))

        # A label printer can't print what the standard driver sends, so it gets none.
        out = add_and_run("Label", package(folder, {"pbtest.cat": None}), *approve, printer_kind="zpl")
        assert "Not installed:" in out and "it isn't signed" in out and "0 installed, 1 failed" in out
        assert driver_of("Label") == "", "a label printer was added with the standard driver"
        out = add_and_run("Label", package(folder), *approve, printer_kind="zpl")
        assert "using the vendor driver" in out and driver_of("Label") == MODEL
        print("OK: a label printer is only added with its own driver")

        # Vendors often ship files compressed, with the last letter replaced by "_".
        small = folder.parent / "pbtest.gp_"
        subprocess.run(["makecab", str(folder / "pbtest.gpd"), str(small)], check=True, capture_output=True)
        compressed = package(folder, {"pbtest.gpd": None, "pbtest.gp_": small.read_bytes()})
        out = add_and_run("Signed", compressed, *approve)
        assert "using the vendor driver" in out
        assert driver_of("Signed") == MODEL, driver_of("Signed")
        store = subprocess.run(["certutil", "-store", "TrustedPublisher"], capture_output=True, text=True).stdout
        assert PUBLISHER not in store, "the approval was left behind"
        print("OK: printer installed with the vendor driver, from compressed files, and the approval was withdrawn")

        out = add_and_run("Signed", package(folder))
        assert "using the vendor driver" in out
        print("OK: running it again updates the same printer")

        # The refused attempt above left this printer on the standard driver.
        before = driver_of("Unapproved")
        assert before == "Microsoft IPP Class Driver", before
        out = add_and_run("Unapproved", package(folder), *approve)
        assert "using the vendor driver" in out
        assert driver_of("Unapproved") == MODEL, driver_of("Unapproved")
        print("OK: approving the publisher later moves the printer from the standard driver to the vendor's")

        # The standard driver: adding the printer again follows a changed address.
        sys.path.insert(0, str(ROOT / "agent"))
        import printbridge_agent as agent
        for port in (9100, printer_port):
            assert agent.install_windows("Standard", f"socket://127.0.0.1:{port}") == "Standard"
            assert powershell("(Get-Printer -Name Standard).PortName") == f"PB_127.0.0.1_{port}"
        print("OK: adding a printer with the standard driver again updates its address")

        subprocess.run(["wevtutil", "sl", "Microsoft-Windows-PrintService/Operational", "/e:true"], check=True)
        archive = folder.parent / "driver.7z"
        subprocess.run([str(ROOT / "vendor" / "7zip" / "7z.exe"), "a", str(archive), str(folder)],
                       check=True, stdout=subprocess.DEVNULL)
        out = add_and_run("From 7z", archive.read_bytes(), *approve, kind="7z")
        assert "using the vendor driver" in out
        print("OK: a driver uploaded as .7z keeps its signature and installs")

        powershell("'Hello from PrintBridge' | Out-Printer -Name 'Signed'")
        for _ in range(60):
            if received:
                break
            time.sleep(0.5)
        assert b"".join(received).startswith(b"\x1bE"), received[:1]
        print(f"OK: the test printer received {sum(map(len, received))} bytes made by the vendor driver")

        for _ in range(30):
            jobs = agent.get_completed_jobs_windows("Signed")
            if jobs:
                break
            time.sleep(1)
        print("Job history:", jobs)
        assert len(jobs) == 1 and jobs[0]["pages"] == 1 and abs(jobs[0]["completed_at"] - time.time()) < 300, jobs
        assert agent.get_completed_jobs_windows("Sign") == [], "another printer's jobs were counted"
        print("OK: the finished print job is found in Windows' print log")
    except AssertionError:
        # What Windows itself recorded, to explain a failure.
        print(powershell(
            "Get-PrinterDriver | Format-Table Name, MajorVersion; "
            "Get-WinEvent -LogName Microsoft-Windows-PrintService/Admin -MaxEvents 15 | Format-List Id, Message; "
            "Get-Content $env:windir\\INF\\setupapi.dev.log -Tail 60"))
        raise
    finally:
        server.terminate()


if __name__ == "__main__":
    main()

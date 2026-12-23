"""Temporary: what do Windows' own drivers send to a network label printer?"""
import ctypes, os, socket, subprocess, sys, threading, time
from ctypes import wintypes
sys.path.insert(0, "agent")
import printbridge_agent as agent

class DOC(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("out", wintypes.LPWSTR), ("type", wintypes.LPWSTR)]

def raw(queue, data):
    w = ctypes.WinDLL("winspool.drv", use_last_error=True)
    h, n = wintypes.HANDLE(), wintypes.DWORD()
    w.WritePrinter.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD, ctypes.c_void_p]
    for f in ("StartPagePrinter", "EndPagePrinter", "EndDocPrinter", "ClosePrinter"):
        getattr(w, f).argtypes = [wintypes.HANDLE]
    w.StartDocPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
    w.OpenPrinterW(queue, ctypes.byref(h), None)
    doc = DOC("label", None, "RAW")
    w.StartDocPrinterW(h, 1, ctypes.byref(doc))
    w.StartPagePrinter(h)
    w.WritePrinter(h, data, len(data), ctypes.byref(n))
    w.EndPagePrinter(h); w.EndDocPrinter(h); w.ClosePrinter(h)

CASES = [('Zebra 8', 'ZDesigner ZD410-203dpi ZPL', 'd/msdownload/update/driver/drvs/2022/07/3ed5b1a5-b86f-41c7-88f5-031723641be0_67debb9a8daf9debe7babcbca72892c93c89c2cb.cab'), ('Zebra 5', 'ZDesigner 105SLPlus-203dpi ZPL', 'c/msdownload/update/driver/drvs/2020/08/3adaaaed-6e4e-4b79-8b59-350e3b5db7af_09776a294a625284fba20fe0d9889bfe7e441dc5.cab'), ('TSC', 'TSC TX600', 'c/msdownload/update/driver/drvs/2019/02/2e4fd4cd-5716-4de7-85fe-9a6c5f3890d6_afcd51b6610284ffcc5c4e1a1f441f749aa86771.cab'), ('SATO', 'SATO CG408', 'c/msdownload/update/driver/drvs/2026/02/53bb681d-fb16-44fc-acdf-24c2a72dc3df_ad4d85d61561c70eb9ef95813e11ac67d3a1b970.cab'), ('Brother TD', 'Brother TD-4550DNWB', 'd/msdownload/update/driver/drvs/2023/08/b3ecabf1-ca79-4285-825b-6b9cbb7eb15f_cb0efd38c77ac62f037c04781e8b5fc3a6b30491.cab'), ('Star', 'Star POP10', 'd/msdownload/update/driver/drvs/2016/02/20837681_25690c452d86d97f9a7dbaf8708f14e637b4b2a0.cab')]

import tempfile, urllib.request
import httpx
CDN = "https://catalog.s.download.windowsupdate.com/"
ZPL = b"^XA^FO50,50^A0N,40,40^FDHello^FS^XZ\r\n"

def ps(script):
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=90)
        return (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return "TIMEOUT"

def printer():
    got = []
    listener = socket.create_server(("127.0.0.1", 0))
    def handle(c):
        box = [b""]; got.append(box)
        c.settimeout(20)
        with c:
            try:
                while d := c.recv(65536):
                    box[0] += d
            except OSError:
                pass
    def serve():
        while True:
            threading.Thread(target=handle, args=(listener.accept()[0],), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1], got

def show(got, what):
    for _ in range(40):
        if any(b[0] for b in got): break
        time.sleep(0.5)
    time.sleep(2)
    print(f"== {what}: {[(len(b[0]), b[0][:120], b[0][-40:]) for b in got]}", flush=True)
    got.clear()

port, got = printer(); agent.install_windows("StdRaw", f"socket://127.0.0.1:{port}"); raw("StdRaw", ZPL); show(got, "standard driver, app sends ZPL")
port, got = printer(); agent.set_up_windows_printer("Gen", "Generic / Text Only", "127.0.0.1", port); ps("'Hello label' | Out-Printer -Name Gen"); show(got, "Generic / Text Only, normal print")
env = {**os.environ, "PRINTBRIDGE_DATA_DIR": tempfile.mkdtemp()}
server = subprocess.Popen([sys.executable, "-m", "app.serve", "--host", "127.0.0.1", "--port", "8123"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
base = "http://127.0.0.1:8123"
time.sleep(5)
for name, model, path in CASES:
    print("#####", name, flush=True)
    try:
        cab = urllib.request.urlopen(CDN + path, timeout=60).read()
        d = httpx.post(f"{base}/api/drivers", files={"file": (name + ".cab", cab)}, timeout=120).json()
        port, got = printer()
        p = httpx.post(f"{base}/api/printers", json={"name": name, "printer_uri": f"socket://127.0.0.1:{port}"}).json()
        httpx.post(f"{base}/api/printers/{p['id']}/driver", json={"driver_id": d["id"], "driver_model": model}).raise_for_status()
        t = time.time()
        r = subprocess.run([sys.executable, "agent/printbridge_agent.py", "--server", base, "--code", p["quick_code"]], capture_output=True, text=True, timeout=300)
        print(d.get("name"), "|", round(time.time() - t), "s\n", r.stdout[-900:], r.stderr[-300:])
        queue = agent.sanitize_queue_name(name)
        print("driver now:", ps(f"$p = Get-Printer -Name '{queue}'; $p.DriverName + ' / ' + $p.PortName"))
        ps(f"'Hello label' | Out-Printer -Name '{queue}'"); show(got, name + ", normal print")
        port2, got2 = printer()
        agent.set_up_windows_printer(queue + "2", model, "127.0.0.1", port2)
        raw(queue + "2", ZPL); show(got2, name + ", app sends ZPL")
    except Exception as e:
        print("ERROR", repr(e), flush=True)
server.terminate()

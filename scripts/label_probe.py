"""Temporary: what do Windows' own drivers send to a network label printer?"""
import ctypes, os, socket, subprocess, sys, threading, time
from ctypes import wintypes
sys.path.insert(0, "agent")
import printbridge_agent as agent

got = []
listener = socket.create_server(("127.0.0.1", 0))
def serve():
    while True:
        c, _ = listener.accept()
        c.settimeout(10)
        data = b""
        try:
            while d := c.recv(65536):
                data += d
        except OSError:
            pass
        got.append(data)
threading.Thread(target=serve, daemon=True).start()
port = listener.getsockname()[1]

def ps(script):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=120)
    return (r.stdout + r.stderr).strip()

def show(what):
    for _ in range(50):
        if got: break
        time.sleep(0.5)
    time.sleep(3)
    print(f"== {what}: {[(len(d), d[:200]) for d in got]}", flush=True)
    got.clear()

class DOC(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("out", wintypes.LPWSTR), ("type", wintypes.LPWSTR)]

def raw(queue, data):
    w = ctypes.WinDLL("winspool.drv", use_last_error=True)
    h, n = wintypes.HANDLE(), wintypes.DWORD()
    w.WritePrinter.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD, ctypes.c_void_p]
    for f in ("StartPagePrinter", "EndPagePrinter", "EndDocPrinter", "ClosePrinter"):
        getattr(w, f).argtypes = [wintypes.HANDLE]
    w.StartDocPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
    print("open", w.OpenPrinterW(queue, ctypes.byref(h), None))
    doc = DOC("label", None, "RAW")
    print("startdoc", w.StartDocPrinterW(h, 1, ctypes.byref(doc)), ctypes.get_last_error())
    w.StartPagePrinter(h)
    print("write", w.WritePrinter(h, data, len(data), ctypes.byref(n)), n.value)
    w.EndPagePrinter(h); w.EndDocPrinter(h); w.ClosePrinter(h)

ZPL = b"^XA^FO50,50^A0N,40,40^FDHello^FS^XZ\r\n"
print("installed:", agent.install_windows("Standard", f"socket://127.0.0.1:{port}"))
print(ps("'Hello label' | Out-Printer -Name Standard")); show("standard driver, normal print")
raw("Standard", ZPL); show("standard driver, app sends ZPL")
r = agent.set_up_windows_printer("Generic", "Generic / Text Only", "127.0.0.1", port)
print("generic:", r.returncode, r.stderr)
print(ps("'Hello label' | Out-Printer -Name Generic")); show("Generic / Text Only, normal print")
raw("Generic", ZPL); show("Generic / Text Only, app sends ZPL")
print(ps("Get-Printer | Format-Table Name,DriverName,PortName,PrinterStatus; Get-PrintJob -PrinterName Standard; Get-PrinterPort | Format-Table Name,Description"))
for uri in ("usb://Zebra/ZD421", "USB001", "lpd://10.0.0.5/q"):
    print(uri, "->", agent.install_windows("U", agent.full_address(uri)))

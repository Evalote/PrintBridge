# PrintBridge agent

A real command-line client agent. It redeems a pairing code against your
PrintBridge server and actually installs the assigned printer(s) on this
machine — this is the piece that replaces the old `/device` web page, which
could only *simulate* pairing because a browser has no access to install
printer drivers.

## How installation actually works

For each printer the server hands back, the agent tries two real strategies,
in order:

1. **Driverless IPP Everywhere** — the modern, no-driver-needed way most
   printers made since ~2015 support. The agent contacts the printer directly
   to ask about its capabilities. Fast and full-featured when it works.
2. **Raw queue fallback** — if the printer can't be reached or doesn't speak
   IPP (older printers, or the address is just a raw socket), the agent
   registers a basic queue instead. This always works but skips
   printer-specific features like stapling or tray selection — you'd need
   the actual OEM driver installed for that, which is a future step (see
   note at the bottom).

On **Linux and macOS** this is done with `lpadmin`, the same command-line
tool macOS's own "Add Printer" dialog uses internally. On **Windows** it uses
the built-in `Add-Printer` PowerShell cmdlet. Both require the printer's
network address to be set in the admin console (Printers page → Address).

## Requirements

- Python 3.8+
- **Linux**: CUPS installed (`sudo apt install cups cups-client` on
  Debian/Ubuntu; usually already installed on desktop distros). Your user
  needs to be in the `lpadmin` group, or you'll need `sudo`.
- **macOS**: nothing extra — CUPS ships with the OS.
- **Windows**: run from an Administrator PowerShell/terminal.

## Usage

```bash
python3 printbridge_agent.py --server http://<your-server-ip>:8000 --code ABCDEF
```

- `--server` — wherever your PrintBridge server is running (the admin
  console's address)
- `--code` — a printer's permanent quick code, copied from the admin console
- `--device-name` — optional; defaults to this machine's hostname

Example output on success:

```
Redeeming code ABCDEF against http://192.168.1.10:8000 ...
Server assigned 1 printer(s) to this device.

Installing: Brother HL-L2350DW — Warehouse
  Trying driverless setup (IPP Everywhere) against socket://192.168.1.103:9100 ...
  Driverless setup didn't succeed (IPP Everywhere driver requires an IPP connection.).
  Falling back to a raw queue...
  Installed 'Brother_HL_L2350DW___Warehouse' as a raw queue.

Done: 1 installed, 0 failed.
```

Verify it actually landed in your OS's printer list:
- **Linux**: `lpstat -p`
- **macOS**: System Settings → Printers & Scanners, or `lpstat -p`
- **Windows**: Settings → Bluetooth & devices → Printers & scanners

## Known limitations (by design, for this stage)

- **No vendor OEM driver installation yet.** This pass gets you a real,
  working print queue via IPP Everywhere or raw sockets — good enough for
  plain printing on most modern hardware. Installing an actual downloaded
  OEM driver package (the `.exe`/`.ppd`/`.dmg` files from the Drivers page)
  is a bigger next step: it means silently running the manufacturer's own
  installer or importing their PPD, which differs per vendor and per OS.
- No authentication — anyone with a code can run this against your server.
- This is a script you run manually, not a background service. A real
  product would install this as a persistent agent that runs automatically
  and stays in sync — that's a good "next" after this.

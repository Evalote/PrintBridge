# PrintBridge agent

A real command-line client agent. Its downloadable version is called the
**PrintBridge client**. It redeems a pairing code against your
PrintBridge server and actually installs the assigned printer(s) on this
machine. The server's `/device` page can only test pairing, because a browser
can't install printers.

## The desktop app

`printbridge_desktop.py` is the same client with a window. On Windows, use the
installer from the [downloads](../docs/DOWNLOADS.md). To run it from this folder:

```bash
pip install -r requirements-desktop.txt
python agent/printbridge_desktop.py
```

- **First start:** type the server's address. It is remembered for this user.
- **Every start:** sign in with a PrintBridge account. If the server has an add-on
  with another way to sign in, the app offers that too. Closing the app signs you
  out. A server without accounts needs no sign-in.
- **Your printers:** the PrintBridge printers on this computer, also ones added with
  the command line client.
- **Assigned to you:** printers an admin chose for you, with an Add button. Only on
  servers with an add-on that assigns printers.
- **Add a printer:** type a quick code. The app itself has no administrator
  rights: it starts a second copy for this step, and Windows asks for permission.
  If the driver's publisher needs approval, a box asks about it.

The app never removes printers or drivers. Signing
in protects the app, not the pairing: anyone with a quick code can still use the
command line client, which needs no account. On Linux it adds printers with your
own rights, so you need to be in the `lpadmin` group. It is untested on macOS.

### Print jobs on Windows

Adding a printer with the installed app also turns on Windows' print log and
creates a scheduled task, "PrintBridge print jobs". Every 5 minutes it tells the
server about finished jobs, whether the app is open or not.

- **What is sent:** the printer, the time, the number of pages and the document's
  name. Windows usually logs only "Print Document" as the name, unless the policy
  "Allow job name in event logs" is on.
- **What isn't:** the document itself, and jobs on printers that weren't added
  with PrintBridge.
- If the server can't be reached, jobs are reported later, as long as Windows'
  log still has them.
- The server has to be as new as the app. Updating the app also starts the
  reports for printers that are already there.
- If an admin revoked the computer, remove the printer in Windows and add it
  again to resume the reports.
- Uninstalling the app removes the task. The print log stays on. To turn it off:
  `wevtutil sl Microsoft-Windows-PrintService/Operational /e:false`

On Linux the app doesn't report jobs; use the command line client's `--watch-jobs`.

### Printers assigned to a computer

If the server has an add-on for it, an admin can assign a printer to a computer.
The scheduled task above then adds it, without anyone at the computer. Without
that task, run the client yourself:

```bash
python3 printbridge_agent.py --server http://<your-server-ip>:8000 --assigned
```

- The computer needs one printer added with a quick code first.
- Nobody is there to notice a wrong server, so the task skips makers' drivers
  until the server uses HTTPS and someone has added a printer with a quick code on
  this computer since. Office printers then get the standard Windows driver, and
  label and receipt printers aren't added.
- A driver whose publisher needs approval isn't installed this way.
- Printers are only added, never removed.

## How installation actually works

On **Linux and macOS** the agent uses CUPS's `lpadmin` and tries two
strategies, in order:

1. **Driverless IPP Everywhere** — the modern, no-driver-needed way most
   printers made since ~2015 support. The agent contacts the printer directly
   to ask about its capabilities. Fast and full-featured when it works.
2. **Raw queue fallback** — if the printer can't be reached or doesn't speak
   IPP (older printers, or the address is just a raw socket), the agent
   registers a basic queue instead. This doesn't need
   to contact the printer, but skips printer-specific features like stapling or tray selection — you'd need
   the actual OEM driver installed for that, which the agent only
   does on Windows so far (see the note at the bottom).

On **Windows** it runs the `Add-PrinterPort` and `Add-Printer` PowerShell
cmdlets with the "Microsoft IPP Class Driver". If the admin assigned a
vendor driver, it tries that first. Older printers that don't speak IPP need
one.

**Label and receipt printers** are different, because they can't print what the
standard drivers send. If the admin chose such a type, Windows only uses the
assigned vendor driver, and Linux uses the label driver that comes with CUPS.
See [`docs/VENDOR_DRIVERS.md`](../docs/VENDOR_DRIVERS.md#label-and-receipt-printers).

Some vendors sign their drivers themselves. The agent then shows the
publisher's name and asks `Install it? [y/N]`. If you answer no, it uses the
standard driver. Run it again later to switch the same printer over.

Both need the printer's network address to be set in the admin console
(Printers page → Address). A plain IP address works too.

## Requirements

- Python 3.10+, or the [downloadable program](../docs/DOWNLOADS.md), which
  doesn't need it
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
- `--code` — a printer's quick code, copied from the admin console
- Without `--server` or `--code`, the agent asks for them
- `--version` — show the agent's version and stop
- `--assigned` — instead of `--code`: add the printers an admin assigned to this computer
- `--device-name` — optional; defaults to this machine's hostname
- `--trust-publisher NAME` — optional, Windows only; approve this driver
  publisher without being asked, for example `"Brother Industries, Ltd."`
- `--trust-certificate FINGERPRINT` — optional; use a server that made its own HTTPS
  certificate without being asked (see [`HTTPS.md`](../docs/HTTPS.md))
- `--watch-jobs` — optional; keep running after installation and report
  completed print jobs to the server, until you press Ctrl+C
- `--interval` — optional; seconds between job checks (default 30)

Reporting jobs with this command on Windows needs the print log turned on,
once, from an Administrator terminal (the desktop app does this itself):

```
wevtutil sl Microsoft-Windows-PrintService/Operational /e:true
```

Example output on Linux or macOS:

```
Redeeming code ABCDEF against http://192.168.1.10:8000 ...
Server assigned 1 printer(s) to this device.

Installing: Brother HL-L2350DW — Warehouse
  Trying driverless setup (IPP Everywhere) against socket://192.168.1.103:9100 ...
  Driverless setup didn't succeed (IPP Everywhere driver requires an IPP connection.).
  Falling back to a raw queue (works without contacting the printer, but won't do
  vendor-specific things like stapling or tray selection).
  Installed 'Brother_HL_L2350DW___Warehouse' as a raw queue.

Done: 1 installed, 0 failed.
```

Verify it actually landed in your OS's printer list:
- **Linux**: `lpstat -p`
- **macOS**: System Settings → Printers & Scanners, or `lpstat -p`
- **Windows**: Settings → Bluetooth & devices → Printers & scanners

## This computer's key

The first time it pairs, the server gives this computer its own secret key,
which the agent sends when it reports print jobs or downloads a driver. Pairing with another printer
later reuses the key, so the computer appears only once on the Devices page.

The key is saved where only you or an administrator can read it:

- **Linux**: `/var/lib/printbridge-agent/agent.json` with `sudo`, otherwise
  `~/.config/printbridge/agent.json`
- **macOS**: `/Library/Application Support/PrintBridge/agent.json` with `sudo`,
  otherwise `~/.config/printbridge/agent.json`
- **Windows**: `C:\ProgramData\PrintBridge\agent.json`

If the server says the key is no longer valid, run the agent again with a quick
code. Computers paired before keys existed need to do this once, with this
version of the agent. Over plain `http://`, someone watching the network can
copy the key. The agent switches to HTTPS by itself once an admin [turns it on](../docs/HTTPS.md).

## Known limitations (by design, for this stage)

- **Vendor drivers install on Windows only.** If the printer has a driver
  package assigned in the admin console, the Windows agent installs it, and
  goes back to the standard driver if it can't. Setup programs
  are never run. On Linux
  and macOS an assigned driver is ignored for now. See
  [`docs/VENDOR_DRIVERS.md`](../docs/VENDOR_DRIVERS.md).
- Anyone with a quick code can pair a computer. An admin can cut one off with
  **Revoke** on the Devices page.
- Job reports don't include the page count on Linux and macOS.
- On Linux and macOS, a job canceled before it started printing is still counted.
- The key file's permissions on Windows haven't been tested on a real machine.
- The command line client is a program you run yourself, not a background service.
  Only the Windows app reports jobs in the background.

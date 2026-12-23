# PrintBridge — early prototype

Self-hosted print management. A server keeps a registry of printers and
drivers and gives each printer a permanent quick code. A command-line agent
(`agent/printbridge_agent.py`) redeems a code and installs that printer on the
device it runs on.

**Status:** an early prototype, not ready for production. Sign-in, roles and
the core pairing flow work and are covered by automated tests. The agent
installs vendor drivers on Windows only. Read
[Known limitations](#known-limitations) before putting it on a shared network.

## What's here

- `app/main.py` — FastAPI app: pages, API routes and permission checks
- `app/database.py` — SQLite schema and automatic column upgrades
- `app/auth.py` — accounts, passwords and roles
- `app/addons.py` — loads optional add-ons, such as another way to sign in
- `app/driver_inspect.py` — zip unpacking and driver version detection
- `app/templates/` — admin console, sign-in page and pairing test page
- `agent/printbridge_agent.py` — the client agent (see [`agent/README.md`](agent/README.md))
- `agent/printbridge_desktop.py` — the desktop app, for people who prefer a window
- `tests/` — automated test suite

## A note on `/device` vs the agent

The `/device` web page still exists and is useful for quickly testing that
pairing/codes work, but a browser can't install printer drivers — that's an
OS-level operation browsers are deliberately sandboxed away from. Real
installation happens through `agent/printbridge_agent.py`, which runs
natively on the machine and calls into the OS's actual print system (CUPS on
Linux/macOS, PowerShell's `Add-Printer` on Windows).

## Download

Ready-to-run programs for Windows and Linux are attached to each
[release](https://github.com/Evalote/PrintBridge/releases), once the first one is
published. They don't need Python. [`docs/DOWNLOADS.md`](docs/DOWNLOADS.md) says
which file to choose. The rest of this page runs PrintBridge from its source code.

## Run the server

You need Python 3.10 or newer. The first start needs internet access to
install libraries.

**Easiest way — double-click the launcher for your OS:**
- **Windows**: double-click `run.bat`
- **Mac**: double-click `run.command`. If macOS blocks it, run `bash run.command` in Terminal instead
- **Linux**: double-click `run.sh`, or run `./run.sh` in a terminal

The first time you run it, it'll take a minute to set itself up (creating a
private environment and installing a few libraries) — you'll see text
scrolling in a terminal window. Every time after that, it starts in a couple
of seconds. It also opens your browser to the admin console automatically.
Closing that terminal window (or pressing Ctrl+C in it) stops the server.

**Manual way, if you'd rather run the commands yourself:**

```bash
cd PrintBridge
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --reload
```

Then open **http://127.0.0.1:8000/** for the admin console.

**Testing from another machine on your network** (a real client-server test
instead of everything on one machine): the launchers and the command above
listen on all network interfaces, so `http://<this-machine's-LAN-IP>:8000/`
works from any other device on the same network, unless a firewall blocks port
8000.

**Docker:** `docker compose up -d --build` builds the image and keeps the
database and uploads in `./data`. See [`TRUENAS.md`](TRUENAS.md) for running
it on TrueNAS SCALE, or [`docs/TEST_VM.md`](docs/TEST_VM.md) for a ready-made
Proxmox test VM with virtual printers.

## Turn on sign-in first

A new server is **open to everyone who can reach it** until a sign-in method
exists. Before you share its address:

1. Open the **Users** page and create a local account. The first account is
   always an admin, whatever role you pick.
2. Sign in with it. From now on the console requires sign-in.
3. Set `SESSION_SECRET_KEY` to a long random value, so people stay signed in
   when the server restarts. This command makes one:
   ```bash
   python3 -c "import secrets; print(secrets.token_hex(32))"
   ```

There are two roles. An **admin** can change everything. A **user** can view
printers (including their quick codes), drivers, devices and job counts, but
can't change anything or see the Users page. Role changes and account removals
take effect immediately, even for someone who is signed in.

### If no admin can sign in

This happens when the only admin forgot their password, or when the server used
Google or Microsoft sign-in. That was part of version 0.1.0 and isn't in the
versions after it. The server stays closed until an admin can sign in again.

On the computer that runs the server, give an admin a new password. Use the email
the admin already has, or a new one. The command asks for the password:

- **Docker:** `docker exec -it printbridge python -m app.serve --set-admin you@example.com`
- **Downloaded server:** open a terminal in its folder and add
  `--set-admin you@example.com` after the program's name
- **From source:** `venv/bin/python -m app.serve --set-admin you@example.com`
  (Windows: `venv\Scripts\python` instead of `venv/bin/python`)

If you start the server with your own `PRINTBRIDGE_DATA_DIR` or `--data-dir`,
use the same one here. Everyone else who used Google or Microsoft needs a new
account, which an admin creates on the Users page after removing the old one.
Printers, quick codes and connected computers aren't affected.

## Configuration

All settings are environment variables, and all are optional.

| Variable | Purpose |
|---|---|
| `PRINTBRIDGE_DATA_DIR` | Folder for the database and uploads. Default: `app/`, or `/data` in Docker |
| `SESSION_SECRET_KEY` | Signs the sign-in cookie. Default: random at each start |
| `PRINTBRIDGE_ADDONS` | Python modules of add-ons to load, separated by commas (see `app/addons.py`). Default: none |

## Try the core flow, including real installation

1. On the admin console's Printers page, add a printer with a real address on
   your network — an IPP URL (`ipp://<ip>/ipp/print`) for a modern printer,
   or `socket://<ip>:9100` for an older one. A new server starts with no
   printers.
2. Copy that printer's quick code (click the code chip).
3. On the machine you want to add it to, run:
   ```bash
   python3 agent/printbridge_agent.py --server http://<this-machine's-ip>:8000 --code <CODE>
   ```
   On Windows, use `python` instead of `python3`, in an Administrator
   terminal.
4. Check the output. It says which method it used and whether it succeeded.
5. Confirm it's really there: `lpstat -p` (Linux/macOS) or Settings →
   Printers & scanners (Windows).
6. The admin console's Devices page should also update within a few
   seconds.
7. Try pairing a second (or third) device with the *same* code — it should
   work every time. Codes are permanent and shared, not single-use, so the
   same code can onboard an entire team onto a printer.
8. If a code needs to be revoked (e.g. it leaked, or the printer's being
   retired), click **Regenerate** next to that printer — the old code stops
   working immediately and a new one takes its place.
9. Try uploading a file on the Drivers page. It's stored in the `uploads`
   folder of the data directory and listed in the drivers table. A `.zip`
   holding a Windows driver's `.inf` file is installed by the agent once it's
   assigned to a printer; other files are only stored. See
   [`docs/VENDOR_DRIVERS.md`](docs/VENDOR_DRIVERS.md).
10. To see print jobs on the dashboard, run the agent with `--watch-jobs`
    (see [`agent/README.md`](agent/README.md)).

## Driver version detection and assignment

If you leave the Version field blank when uploading a driver, the server
inspects the file. A `.zip` is unpacked first, and the most likely installer
or driver file inside it is inspected instead.

- **`.ppd` files** — reads the real `*FileVersion` field from the PPD header
  (the same format CUPS and macOS use for driver definitions).
- **`.exe` / `.msi` / `.dll`** — reads the file's embedded Windows version
  resource (`ProductVersion`), the same info you'd see in the file's
  Properties → Details tab in Windows Explorer. If there isn't one, this
  falls through to the next method. It hasn't been tested against a real
  vendor installer.
- **Anything else** — falls back to spotting a version-shaped number in the
  filename itself (e.g. `hp_upd_7.2.0.exe` → `7.2.0`), so treat it as a
  guess.

The Drivers table shows which method found it, under the version.

Each printer on the Printers page has a **Driver** dropdown listing every
uploaded driver — pick one to associate it with that printer, or "No driver
assigned" to clear it. On Windows the agent installs the assigned driver
(see [`docs/VENDOR_DRIVERS.md`](docs/VENDOR_DRIVERS.md)); on Linux and macOS
the assignment is only a record for now.

## Known limitations

**Security**

- Quick codes never expire and can be reused. Anyone who has one can pair
  until an admin regenerates it.
- Pairing (`POST /api/pair`) needs only a quick code. It gives the computer its
  own key, which job reports (`POST /api/print-jobs`) and driver downloads must
  carry. An admin can
  revoke a computer on the Devices page.
- Wrong guesses are limited over any 5 minutes: 10 passwords per account from
  one address, 50 sign-ins per address, and 30 quick codes per address. Good
  sign-ins and valid codes don't count. Behind a reverse proxy, start uvicorn
  with `--forwarded-allow-ips <proxy address>`, or everyone appears to share
  the proxy's address and its limits.
- The server speaks plain HTTP. Put it behind an HTTPS reverse proxy for
  anything beyond a trusted test network, and don't expose it to the internet.

**Features**

- The agent installs assigned vendor drivers on Windows only. See
  [`docs/VENDOR_DRIVERS.md`](docs/VENDOR_DRIVERS.md).
- People sign in with a PrintBridge account. Google and Microsoft sign-in are
  planned as an optional add-on for businesses.
- A printer's status always reads "online". The server doesn't check it.
- Storage is SQLite and local files, on one server.

## Development

`make setup && make test` installs everything and runs the test suite (Linux
and macOS). See [`CONTRIBUTING.md`](CONTRIBUTING.md) for how to report bugs and
send changes, and [`docs/ROADMAP.md`](docs/ROADMAP.md) for what's planned.

## License

Copyright 2026 the PrintBridge authors. Licensed under the
[Apache License 2.0](LICENSE).

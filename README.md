# PrintBridge — early prototype

A minimal, runnable skeleton of the print management concept: a print server
with a printer/driver registry and quick-code pairing, plus a **real**
command-line agent (`agent/printbridge_agent.py`) that actually installs
printers on a device's OS — not a simulation.

This is deliberately thin — no real SSO, no OEM driver installation yet
(see `agent/README.md`), no real print job routing. It's here so you can
click through the actual mechanics (codes, pairing, real installation) and
find rough edges before more is built.

## What's here

- `app/main.py` — FastAPI app: printers, drivers, quick codes, pairing, devices
- `app/database.py` — SQLite schema + seed data
- `app/auth.py` — real SSO (Google/Microsoft) login — see `SSO_SETUP.md` to configure it
- `app/templates/admin.html` — server-side console (manage printers/drivers, generate codes)
- `app/templates/device.html` — a simple pairing test page (see note below)
- `app/static/style.css` — shared styling
- `agent/printbridge_agent.py` — **the real client agent** — run this on a
  device to actually install a printer (see `agent/README.md`)

## A note on `/device` vs the agent

The `/device` web page still exists and is useful for quickly testing that
pairing/codes work, but a browser can't install printer drivers — that's an
OS-level operation browsers are deliberately sandboxed away from. Real
installation happens through `agent/printbridge_agent.py`, which runs
natively on the machine and calls into the OS's actual print system (CUPS on
Linux/macOS, PowerShell's `Add-Printer` on Windows).

## Run the server

**Easiest way — double-click the launcher for your OS:**
- **Windows**: double-click `run.bat`
- **Mac**: double-click `run.command` (first time, right-click → Open, since it's from an unidentified developer)
- **Linux**: double-click `run.sh`, or run `./run.sh` in a terminal

The first time you run it, it'll take a minute to set itself up (creating a
private environment and installing a few libraries) — you'll see text
scrolling in a terminal window. Every time after that, it starts in a couple
of seconds. It also opens your browser to the admin console automatically.
Closing that terminal window (or pressing Ctrl+C in it) stops the server.

**Manual way, if you'd rather run the commands yourself:**

```bash
cd printbridge
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --reload
```

Then open **http://127.0.0.1:8000/** for the admin console.

**Testing from another machine on your network** (a real client-server test
instead of everything on one machine): the server binds to all network
interfaces by default, so `http://<this-machine's-LAN-IP>:8000/` works from
any other device on the same network — no config needed. Want to host the
server on a separate box entirely, like a home server? See
[`TRUENAS.md`](TRUENAS.md) — it walks through publishing this to GitHub so a
`.github/workflows` action auto-builds a Docker image you can just point
TrueNAS (or any Docker host) at, no build step needed on the NAS itself.

## Try the core flow, including real installation

1. On the admin page's Printers tab, add a printer with a real address on
   your network — an IPP URL (`ipp://<ip>/ipp/print`) for a modern printer,
   or `socket://<ip>:9100` for an older one. (The seeded example printers
   use fake IPs, so real installation against them will just fall back to a
   raw queue — add one with a printer you actually have access to, to see
   the full IPP Everywhere path work.)
2. Copy that printer's quick code (click the code chip).
3. On the machine you want to add it to, run:
   ```bash
   python3 agent/printbridge_agent.py --server http://<this-machine's-ip>:8000 --code <CODE>
   ```
4. Check the output — it'll tell you whether it used driverless IPP
   Everywhere or fell back to a raw queue, and whether it succeeded.
5. Confirm it's really there: `lpstat -p` (Linux/macOS) or Settings →
   Printers & scanners (Windows).
6. The admin page's "Paired devices" table should also update within a few
   seconds — same pairing mechanism as before, just followed by a real
   install instead of a simulated one.
7. Try pairing a second (or third) device with the *same* code — it should
   work every time. Codes are permanent and shared, not single-use, so the
   same code can onboard an entire team onto a printer.
8. If a code needs to be revoked (e.g. it leaked, or the printer's being
   retired), click **Regenerate** next to that printer — the old code stops
   working immediately and a new one takes its place.
9. Try uploading any file on the Drivers tab of the admin page — it's stored
   under `app/uploads/` and listed in the drivers table. (Note: uploading a
   driver here doesn't install it yet — see `agent/README.md` for why that's
   the next step, not this one.)

## Driver version detection and assignment

Uploading a driver on the Drivers tab now really inspects the file if you
leave the Version field blank:

- **`.ppd` files** — reads the real `*FileVersion` field from the PPD header
  (the same format CUPS and macOS use for driver definitions).
- **`.exe` / `.msi` / `.dll`** — reads the file's embedded Windows version
  resource (`ProductVersion`), the same info you'd see in the file's
  Properties → Details tab in Windows Explorer. Not every installer embeds
  one — if it doesn't, this falls through to the next method.
- **Anything else** — falls back to spotting a version-shaped number in the
  filename itself (e.g. `hp_upd_7.2.0.exe` → `7.2.0`), which works for most
  real-world vendor installers since they're almost always named that way.

The Drivers table's "Detected via" column tells you which method actually
found it, so you're never guessing whether a version is real or made up.

Each printer on the Printers tab now has a **Driver** dropdown listing every
uploaded driver — pick one to associate it with that printer, or "No driver
assigned" to clear it. This is purely a management/bookkeeping association
for now (see the limitation above about the agent not installing OEM drivers
yet), but it's real state stored server-side, not cosmetic.

## Known limitations (by design, for this stage)

- Real SSO login (Google Workspace / Microsoft 365) is implemented — see
  `SSO_SETUP.md` to configure it. Until you set it up (or create a local
  account), the admin console stays open with no login required.
- Two account roles now exist: **admin** (full access) and **user**
  (read-only — can view printers, drivers, devices, and job stats, but
  can't add/edit/delete anything or manage other accounts). The very first
  account ever created always becomes admin, so you can never end up with
  zero admins. Local accounts (email/password, no SSO needed) work
  independently of Google/Microsoft being configured — manage them from the
  Users tab.
- Role changes and account removals take effect immediately, even for someone
  who is already logged in. A newly promoted admin may need to refresh the page
  to see the admin controls.
- Driver version detection and printer-driver assignment work for real (see
  below) — but the agent still doesn't *install* the uploaded OEM driver package
  itself (running the vendor's installer, importing a PPD into CUPS). It currently
  installs printers via driverless IPP Everywhere or a raw queue instead. See
  `agent/README.md` for what real OEM installation would involve.
- Codes are permanent and reusable by design (easy to onboard a team), but that also
  means anyone who has the code can pair indefinitely until it's regenerated.
- Wrong guesses are limited over any 5 minutes: 10 passwords per account from
  one address, 50 sign-ins per address, and 30 quick codes per address. Good
  sign-ins and valid codes don't count. Behind a reverse proxy, start uvicorn
  with `--forwarded-allow-ips <proxy address>`, or everyone appears to share
  the proxy's address and its limits.
- SQLite + local file storage only; not meant for multi-user/production use yet.
- No tests yet — this is for manual click-through and bug-finding.

## Bug reports / notes while testing

Jot down anything that breaks, feels wrong, or is missing here as you go:

-
-
-

## Development
`make setup && make test` — see `CLAUDE.md` and `docs/` for architecture, testing workflow and roadmap.

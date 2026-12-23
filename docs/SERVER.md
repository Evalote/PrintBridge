# Running the server

The details behind the [README](../README.md): other ways to start the server,
its settings, security limits and what it reads from driver files.

## Ways to run it

- **Downloaded program:** see [`DOWNLOADS.md`](DOWNLOADS.md). Nothing else to install.
- **Docker:** see [below](#docker). Best for a server that is always on.
- **From the source code:** see [below](#from-the-source-code).

Whichever you choose, the console is at `http://127.0.0.1:8000/` on the same
computer. Other computers on the network use `http://<server's-IP>:8000/`,
unless a firewall blocks port 8000.

### Docker

```bash
docker run -d --name printbridge --restart unless-stopped -p 8000:8000 -v printbridge-data:/data ghcr.io/evalote/printbridge:latest
```

The database and uploaded drivers are kept in the `printbridge-data` volume. To
build the image yourself, run `docker compose up -d --build` in the source
folder: that keeps them in `./data` instead.

See [`TRUENAS.md`](../TRUENAS.md) for TrueNAS SCALE, and
[`TEST_VM.md`](TEST_VM.md) for a ready-made Proxmox test VM with virtual printers.

### From the source code

You need Python 3.10 or newer. The first start needs internet access to install
libraries and takes about a minute.

- **Windows:** double-click `run.bat`
- **Mac:** double-click `run.command`. If macOS blocks it, run `bash run.command` in Terminal
- **Linux:** double-click `run.sh`, or run `./run.sh` in a terminal

It opens the console in your browser. Closing the terminal window, or pressing
Ctrl+C in it, stops the server. To run the commands yourself:

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python scripts/get_7zip.py      # opens .7z and .exe driver packages
uvicorn app.main:app --host 0.0.0.0 --reload
```

## Accounts and roles

A new server is **open to everyone who can reach it** until the first account
exists. That account is always an admin, whatever role you pick.

An **admin** can change everything. A **user** can view printers (including their
quick codes), drivers, devices and job counts, but can't change anything or see
the Users page. Role changes and account removals take effect immediately, even
for someone who is signed in.

To keep people signed in when the server restarts, set `SESSION_SECRET_KEY` to a
long random value. This command makes one:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

## If no admin can sign in

This happens when the only admin forgot their password, or when the server used
Google or Microsoft sign-in. That was part of version 0.1.0 and isn't in the
versions after it. The server stays closed until an admin can sign in again.

On the computer that runs the server, give an admin a new password. Use the email
the admin already has, or a new one. The command asks for the password. It isn't
in version 0.1.0 itself, only in the versions after it:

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
| `PRINTBRIDGE_CHECK_SECONDS` | Seconds between checks of whether printers are online, at least 10. Default: 60. `0` turns the automatic check off |
| `PRINTBRIDGE_ADDONS` | Python modules of add-ons to load, separated by commas (see `app/addons.py`). Default: none |

## Is a printer online?

Once a minute, the server opens a connection to each printer and closes it again
without sending anything. **Check now** on the Printers page does the same right away.

- **Online:** the printer answered. That doesn't mean it has paper or toner.
- **Offline:** it didn't answer. It may be switched off, or a firewall may keep
  the server from reaching it.
- **Unknown:** it has no address, the server can't find its name, or it
  hasn't been checked yet. Names that end in `.local` often don't work when the
  server runs in Docker, so use the printer's IP address.

With one of the usual printer ports, or none, in the address, the server also
tries ports 9100, 631 and 80, because a printer that is busy printing may refuse
the first one. With any other port, it tries only that one.

## Security limits

- Quick codes never expire and can be reused. Anyone who has one can pair
  until an admin regenerates it.
- Pairing (`POST /api/pair`) needs only a quick code. It gives the computer its
  own key, which job reports (`POST /api/print-jobs`) and driver downloads must
  carry. An admin can revoke a computer on the Devices page.
- Wrong guesses are limited over any 5 minutes: 10 passwords per account from
  one address, 50 sign-ins per address, and 30 quick codes per address. Good
  sign-ins and valid codes don't count. Behind a reverse proxy, start uvicorn
  with `--forwarded-allow-ips <proxy address>`, or everyone appears to share
  the proxy's address and its limits.
- The server speaks plain HTTP. Put it behind an HTTPS reverse proxy for
  anything beyond a trusted test network, and don't expose it to the internet.

## Other limits

- Storage is SQLite and local files, on one server.

## Driver details and assignment

If you leave the name, vendor or version blank when uploading a driver, the
server reads them from the package:

- **Windows drivers** — from the driver's `.inf` file.
- **`.ppd` files** — the version comes from the `*FileVersion` field in the
  file, the same format CUPS and macOS use for driver definitions.
- **Anything else** — a version-shaped number in the filename (e.g.
  `driver_7.2.0.pkg` → `7.2.0`), so treat it as a guess.

You can change all three later with the pencil button.

The Drivers table shows which method found it, under the version.

Each printer on the Printers page has a **Driver** dropdown listing every
uploaded driver — pick one to associate it with that printer, or "No driver
assigned" to clear it. On Windows the agent installs the assigned driver
(see [`VENDOR_DRIVERS.md`](VENDOR_DRIVERS.md)); on Linux and macOS
the assignment is only a record for now.

## The `/device` page

The server also has a `/device` web page. It only tests that a quick code works:
a browser isn't allowed to install printers, so the app or the
[command line client](../agent/README.md) does that.

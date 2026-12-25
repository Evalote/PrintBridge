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
python -m app.serve
```

## Accounts and roles

A new server is **open to everyone who can reach it** until the first account
exists. That account is always an admin, whatever role you pick.

A server without printers and computers opens with a **setup guide** for admins:
create that account, add a printer, set up one computer. It disappears once all
three are done, or when you press **Close setup guide**. Servers that were already
in use don't show it.

An **admin** can change everything. A **user** can view printers (including their
quick codes), drivers, devices and job counts, but can't change anything or see
the Users page. Role changes and account removals take effect immediately, even
for someone who is signed in.

An account needs only a **username** and a **password**. An **email address** is
optional: it is where password reset links go, and it works for signing in too.
Accounts made before usernames existed keep signing in with their email. The
pencil button on the Users page changes a username, name, email or password.

Everyone can change their own password in the console: click your name at the
bottom of the menu, or at the top in a narrow window. It asks for the current
password. A new password signs that person out everywhere else.

People stay signed in when the server restarts. For this, the server keeps a key
in the file `session_key` in the data folder. Someone with that file and the
database could sign in as anyone, so keep copies of the data folder private. To
sign everyone out at once, stop the server, delete the file and start it again.
If you set `SESSION_SECRET_KEY`, it is used instead of the file.

## Outgoing email

Set this up in the console, under **System settings**. People who forget their
password can then get a link by email that lets them choose a new one. The link
works once, for one hour. Without it, an admin sets a new password for them on
the Users page.

The same page decides about emails when a printer goes offline: whether to send
them, to whom, and how long the printer must be silent first. Without changes,
every admin with an email address gets one after three minutes. Only a printer
that used to answer counts. Printers that drop out together share one email, and
there is no second email until the printer has been back online. This needs the
[automatic check](#is-a-printer-online), so not `PRINTBRIDGE_CHECK_SECONDS=0`.

1. Create an account first, if there is none. Until then the settings are locked.
2. Find the "SMTP" settings on your email provider's help pages. Many want an
   "app password" instead of your normal one.
3. Fill them in under **Outgoing email** and press **Save**, then **Send test email**.
   If it fails, the reason appears there.
4. Under **Organization**, check the server address. Links in emails start with
   it. It starts as the address an admin first opened the console with, unless
   that was `localhost`, which other computers can't use. Reset links are off
   while it's empty.

Every email shows the name and logo from **Organization**, or PrintBridge's own
without them. A square logo has the name next to it. A wide one, at least twice
as wide as high, stands alone, because it usually contains the name.

The mail password is kept in the file `mail_password` in the data folder, which
only the server's own user can read (on Windows, the folder's permissions decide). It isn't encrypted, because the server has
to be able to use it, so keep copies of the data folder private. The console
never shows it. If you change the mail server, port, encryption or username, you
have to enter the password again.

### Setting it up with variables instead

For servers that are set up by a script. If `PRINTBRIDGE_SMTP_HOST` is set, the
mail server can't be changed in the console and what was saved there isn't used.

| Variable | Example | Purpose |
|---|---|---|
| `PRINTBRIDGE_SMTP_HOST` | `smtp.example.com` | The mail server |
| `PRINTBRIDGE_SMTP_USERNAME` | `printers@example.com` | Leave out if it needs no sign-in |
| `PRINTBRIDGE_SMTP_PASSWORD` | | Its password. Never stored or shown |
| `PRINTBRIDGE_SMTP_FROM` | `printers@example.com` | The sender. Default: the username, if that is an email address |
| `PRINTBRIDGE_SMTP_SECURITY` | `starttls` | `starttls` (default), `ssl`, or `none` for a mail server on your own network |
| `PRINTBRIDGE_SMTP_PORT` | `587` | Default: 587 for `starttls`, 465 for `ssl`, 25 for `none` |
| `PRINTBRIDGE_PUBLIC_URL` | `http://192.168.1.10:8000` | This server's address. Works on its own too, and goes before the one in the console |

With Docker, put them in a file such as `printbridge.env`, one `NAME=value` per
line without quotes, and add `--env-file printbridge.env` to the `docker run`
command. Keep that file private. On TrueNAS, add them as environment variables
of the app. Then restart the server.

## Other system settings

- **Organization:** a name and logo for the sign-in page and emails. Anyone who
  can open the sign-in page can see them.
- **Sign-in and security:** the minimum password length (8 to 64 characters, for
  new passwords only) and when people have to sign in again: 8 hours to 30 days
  after they signed in, or never. The default is 14 days. With "Never", a browser
  still forgets someone who hasn't opened the console for 400 days.
- **Secure connection (HTTPS):** see [`HTTPS.md`](HTTPS.md).
- **Date and time:** one time zone and format for everyone. The default format is
  the international standard (ISO 8601), such as 2026-12-31 14:30. Until you
  select a time zone, the console uses the one of each person's browser.
- **Software updates:** once a day, when an admin has the console open, the server
  asks GitHub for the number of the newest release. It sends nothing about your
  server, and never downloads or installs anything. Without internet access
  nothing happens. You can turn it off.

## If no admin can sign in

This happens when the only admin forgot their password and can't get a
[reset link](#outgoing-email), or when the server used
Google or Microsoft sign-in. That was part of version 0.1.0 and isn't in the
versions after it. The server stays closed until an admin can sign in again.

On the computer that runs the server, give an admin a new password. Use the username
or email the admin already has, or a new username. The command asks for the password. It isn't
in version 0.1.0 itself, only in the versions after it:

- **Docker:** `docker exec -it printbridge python -m app.serve --set-admin billy`
- **Downloaded server:** open a terminal in its folder and add
  `--set-admin billy` after the program's name
- **From source:** `venv/bin/python -m app.serve --set-admin billy`
  (Windows: `venv\Scripts\python` instead of `venv/bin/python`)

If you start the server with your own `PRINTBRIDGE_DATA_DIR` or `--data-dir`,
use the same one here. Everyone else who used Google or Microsoft needs a new
account, which an admin creates on the Users page after removing the old one.
Printers, quick codes and connected computers aren't affected.

## Configuration

These are environment variables, and all are optional. Everything else is in the
console, under [System settings](#other-system-settings).

| Variable | Purpose |
|---|---|
| `PRINTBRIDGE_DATA_DIR` | Folder for the database and uploads. Default: `app/`, or `/data` in Docker |
| `SESSION_SECRET_KEY` | Signs the sign-in cookie. Default: a random key, kept in the file `session_key` in the data folder |
| `PRINTBRIDGE_CHECK_SECONDS` | Seconds between checks of whether printers are online, at least 10. Default: 60. `0` turns the automatic check off |
| `PRINTBRIDGE_ADDONS` | Python modules of add-ons to load, separated by commas (see `app/addons.py`). Default: none |
| `PRINTBRIDGE_HTTPS_CERTIFICATE`, `PRINTBRIDGE_HTTPS_KEY` | [Your own certificate](HTTPS.md#your-own-certificate). Default: off, or one the server makes |
| `PRINTBRIDGE_SMTP_*`, `PRINTBRIDGE_PUBLIC_URL` | [Outgoing email](#outgoing-email). Default: off |

## Finding printers on the network

**Find printers on your network**, on the Printers page, searches for printers
so that nobody has to look up their addresses. Only admins can use it. It adds
nothing until you select printers and press **Add**.

- **Which network:** the field starts with a guess, from the address your browser
  has the console open on, the printers you already have, and the server's own
  network. `192.168.1.0/24` covers every address that starts with 192.168.1. You
  can also enter one address, a range such as `192.168.1.10-60`, or several with
  commas between them. The limit is 1,024 addresses at a time, on private
  networks only (IPv4).
- **How it works:** the server tries ports 9100 and 631 on each address, then asks
  what answered for its model, name and location (IPP, and SNMP with the
  community "public"). Nothing is sent to port 9100, so nothing prints.
- **In Docker** it works without extra settings, as long as the container can
  reach the printers. If the field starts empty, enter your network yourself.
- **"It didn't say what it is":** something uses the printing port but answered no
  questions. It can be an older printer, or another program: Prometheus also uses
  port 9100, for example.
- **A printer is missing:** it may be off, on another network, behind a firewall, or
  use an unusual port. Add it yourself with its address. Printers connected by USB are never found.
- On a company network, tell whoever watches over it before you search. Security systems
  can report a computer that contacts many addresses at once.

## Importing a printer list

**Import a printer list**, on the Printers page, adds many printers at once from an
Excel workbook (.xlsx) or a CSV file. Only admins can use it. You see everything
first, can correct it, and nothing is added until you press **Add**.

- **Download template** gives you an Excel file with the right columns, and lists to
  choose the type and driver from.
- **Your own list** works too, if it has headings in its first rows. Only **Name** is
  required. Building, Floor, Room or area, Address, Type and Driver are optional,
  and common other names, such as "IP address" or "Hostname", are understood. Other
  columns are ignored. In a workbook, the first sheet with a Name column is used.
- **Drivers** are matched by the name on the Drivers page, or by the driver's name in
  Windows. Upload them first, or assign them later.
- **From a Windows print server:** this PowerShell command makes a list that you can
  import: `Get-Printer | Export-Csv printers.csv -NoTypeInformation -Encoding UTF8`.
  Verify the addresses, because it writes the names of Windows' printer ports there.
- **Printers that you already have** are skipped, not changed. Each new printer gets a
  new quick code, also when the list has codes in it.
- **Limits:** 1,000 printers and 10 MB per file. Old .xls files and files with a
  password must be saved as .xlsx first.

## Is a printer online?

Once a minute, the server opens a connection to each printer and closes it again
without sending anything. **Check now** on the Printers page does the same right away.

- **Online:** the printer answered. That doesn't mean it has paper or toner.
- **Offline:** it didn't answer. It may be switched off, or a firewall may keep
  the server from reaching it.
- **Unknown:** it has no address, the server has never found its name, or it
  hasn't been checked yet. Names that end in `.local` often don't work when the
  server runs in Docker, so use the printer's IP address.

With one of the usual printer ports, or none, in the address, the server also
tries ports 9100, 631 and 80, because a printer that is busy printing may refuse
the first one. With any other port, it tries only that one.

## Security limits

- Quick codes can be reused and don't expire, unless an admin sets limits: on
  the Printers page, **Set limits** below a code sets an end date, a maximum
  number of computers, or both. Anyone who has the code can pair until
  it reaches a limit or an admin regenerates it.
  - The code works through the whole of its last day, in the time zone from the
    System settings page (or of the admin's browser, if none is selected).
  - A computer that already has the printer can add it again without being
    counted twice. One whose access was revoked counts as a new computer.
  - Computers that already have the printer keep it and can still print.
  - A regenerated code keeps the limits and counts from 0 again. An end date
    that has passed is removed.
- Pairing (`POST /api/pair`) needs only a quick code. It gives the computer its
  own key, which job reports (`POST /api/print-jobs`), driver downloads and the list of
  its own printers need. An admin can revoke a computer on the Devices page.
- Wrong guesses are limited over any 5 minutes: 10 passwords per account from
  one address, 50 sign-ins per address, and 30 quick codes per address. Reset emails are limited to 3 per account and
  10 per address in 15 minutes. Good
  sign-ins and valid codes don't count. Behind a reverse proxy, start the server
  with `--forwarded-allow-ips <proxy address>`, or everyone appears to share
  the proxy's address and its limits.
- Until you [turn on HTTPS](HTTPS.md), passwords cross the network unencrypted.
  Don't expose the server to the internet, with or without it.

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

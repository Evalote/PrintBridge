# PrintBridge — project guide for Claude Code

Open-source, DirectPrint.io-style print management. A server hosts printers + reusable
6-char quick codes; a client **agent** redeems a code and installs the printer on the
device; admins manage everything in a web console with local accounts + roles.
Explain commands for newcomers, prefer one-word entry points
(`make test`), and send copy-paste-safe files rather than long multi-line blocks.

## Commands
- `make setup` — venv + deps · `make test` — full suite (~10 s, offline) · `make run` — dev server :8000
- `make e2e-cups` — real agent → real CUPS (needs cups; runs on the test VM, see docs/TEST_VM.md)
- Tests must stay green before any commit. Add a regression test with every bug fix.

## Layout
- `app/main.py` FastAPI routes + auth dependencies · `app/auth.py` accounts + roles · `app/mailer.py` outgoing email (password resets, notifications), all with the look of `app/templates/email.html` · `app/settings.py` what admins set on the System settings page, with the defaults · `app/updates.py` new version notice · `app/addons.py` loads optional add-ons (`PRINTBRIDGE_ADDONS`)
- `app/database.py` SQLite schema, `init_db()` (+ forward-only column migration) · `app/driver_inspect.py` zip/driver/version detection · `app/driver_package.py` reads Windows `.inf` files · `app/driver_upload.py` turns .7z/.rar/.cab/.exe uploads and folders into a .zip · `app/inno_setup.py` gets at the archive inside Inno Setup programs (Epson) · `app/https.py` certificates the server makes itself, and HTTP and HTTPS on one port · `app/private_files.py` secrets kept in the data folder · `app/rate_limit.py` failed-attempt limits · `app/printer_status.py` checks in a background thread whether printers are online (tests turn it off with `PRINTBRIDGE_CHECK_SECONDS=0`) · `app/printer_search.py` finds printers on the network (port scan, then IPP and SNMP questions) · `app/print_test_page.py` prints the test page (IPP, port 9100, label languages) · `app/printer_alerts.py` emails admins about printers that went offline
- `app/templates/*.html`, `app/static/` — Jinja admin UI (vanilla JS, 4 s auto-refresh). `_macros.html` holds shared pieces, `_settings.html` and `static/settings.js` the System settings page, `_setup.html` and `static/setup.js` the setup guide a new server opens with (`setup_guide` in `app/settings.py`), `style.css` the light and dark colors, `icons.svg` the icons (no CDN: the console must work offline)
- `app/serve.py` — starts the server without the uvicorn command; entry point of the downloadable server, Docker and the run scripts. HTTPS only works when started this way
- `agent/printbridge_agent.py` — stdlib-only client CLI (CUPS `lpadmin` / Windows PowerShell)
- `agent/printbridge_desktop.py` desktop app windows (customtkinter) · `agent/desktop_client.py` everything behind them; both use the agent to install printers · `agent/job_reports.py` reports print jobs from a Windows scheduled task, and adds printers assigned to the computer
- `tests/` pytest suite · `Dockerfile`, `.github/workflows/`

## Invariants — don't break these
- `/api/pair`, `/api/client/info`, `/device`, `/login`, `/forgot-password`, `/reset-password`, `/branding/logo.png`, `/certificate.crt`, `/auth/*` are intentionally unauthenticated (agent has no human login). FastAPI's `/docs`, `/redoc` and `/openapi.json` are also public. Everything else: reads `require_login`, writes `require_admin`.
- `POST /api/print-jobs`, `GET /api/agent/printers` and `GET /api/agent/drivers/{id}` need the computer's own key (`require_device`). `/api/pair` gives it out once and only its hash is stored: never return `key_hash`, and use `require_device` for any other agent route.
- Login is enforced only once an auth method exists (a sign-in add-on OR ≥1 user row of any provider OR leftover SSO env vars from 0.1.0); before that console is open. First account ever is forced admin. Never allow removing/demoting the last admin, or the last one who can still sign in (`check_admin_remains`). `serve.py --set-admin` is the way back in.
- Local accounts sign in with a username or an email; `users.email` and `users.username` can both be NULL (not at once). Usernames never contain `@`. A session holds the account's `session_stamp`, which `store_password` changes, so a new password signs everyone else out.
- Links in emails start with `mailer.public_url()` (`PRINTBRIDGE_PUBLIC_URL` or the console setting), never with the address in the request (it can be forged). While it's empty, an admin's browser saves the address it has open (`setDefaultAddress` in `settings.js`), except localhost. The answer to a reset request must not show whether the account exists.
- Return accounts only through `auth.public_user`; never `password_hash` or the other secret columns. GitHub tokens come from env only. Never commit, log, or paste secrets.
- The key that signs sign-in cookies is `SESSION_SECRET_KEY`, or else the file `session_key` in the data folder, made on the first start (`app/private_files.py`). Never put it in the database, and no route returns it.
- The mail password comes from env, or from the console (owner's request, 2026-12). Then it is in the file `mail_password` in the data folder, never in the database, and no route returns it. Changing the mail server, port, encryption or username must ask for it again, so it can't be sent to someone else's server. `PRINTBRIDGE_SMTP_HOST` in env turns off the console's mail settings.
- `http://` addresses must keep working for programs, also with HTTPS on: only browser pages are redirected (`AlwaysHttps`), and there is no off switch for HTTPS because clients that moved to it would lose the server. The keys in `https_ca.pem` and `https_server.pem` never leave the data folder, and the authority keeps its name constraints.
- The agent moves from http:// to https:// without asking, but asks about a certificate for an address typed as https://, and never replaces an approved certificate silently (`find_server`). It must send nothing over a connection whose certificate it hasn't checked.
- Routes that change settings use `require_settings_admin`: an open server (no accounts yet) must not let anyone prepare a wrong address for reset links.
- Password and quick-code guesses are limited (`app/rate_limit.py`): any new route that accepts a quick code or password must use a limiter too.
- Never put names or other free text in an inline `on...=""` handler, even escaped: pass an id and look the name up. Elsewhere in HTML, use `escapeHtml`.
- The desktop app runs without administrator rights. Only its `--add-printer` copy is elevated, and that copy itself asks about driver publishers. The app forgets the session when it closes and never stores a password. It never removes printers or drivers (owner's decision). Its scheduled task runs as SYSTEM, so only the copy in Program Files may be used for it (`can_run_as_system`).
- Printers can be assigned to people and computers only by an add-on (`printer_assignments` and `console_scripts` in `app/addons.py`, `ADDON_HTML` in `admin.html`). Computers add theirs unattended, as SYSTEM: never hand any out on a server without accounts, and never take a driver over plain HTTP then (`add_assigned_printers` in the agent).
- Two printers can't have names that become the same queue name on a computer (`queue_name` in `app/main.py` must match the agent's `sanitize_queue_name`).
- Label and receipt printers (`printers.kind` other than `office`) never fall back to the standard Windows driver: it sends PDF, which they can't print. `PrinterKind` in `app/main.py` must match the agent's `LABEL_KINDS`.
- Never send anything to port 9100 to find out what a device is: a printer prints it. Only a test page that an admin asked for goes there (`app/print_test_page.py`), and it is never sent twice by itself. What found devices say about themselves is untrusted text.
- PrintBridge manages network printers only. Don't add support for USB printers (owner's decision, 2026-12).
- Quick codes are permanent and reusable (alphabet `0123456789ACDEFGHJKMNPQRTUVWXY`) unless an admin sets an end date or a maximum number of computers. `/api/pair` counts a computer and checks the maximum in one SQL statement; a computer that already has the printer is not counted, so it can retry a failed install.
- Job dedupe: `UNIQUE(printer_id, device_id, external_job_id)` + `INSERT OR IGNORE`; each computer numbers its own jobs. A re-paired computer re-sends old jobs as a new device, so `report_print_job` also matches on name and finish time.
- Google/Microsoft sign-in is not in this repository (owner's decision, 2026-12): it lives in a private add-on and is parked. Don't add it back or advertise it here. `app/addons.py`, `auth.start_session` and the `users` table are what the add-on relies on; keep them working. An add-on must never join accounts by email: an email claim isn't proof of identity.
- Uploaded filenames and zip members are untrusted (traversal fixed + tested; keep it so). Anything from the server that reaches a shell in the agent must be validated. Vendor setup programs are never run: 7-Zip opens them in a separate, limited process (`app/driver_upload.py`; keep `scripts/get_7zip.py` on the newest version); Windows drivers go in through `SetupCopyOEMInf` with prompts off, so untrusted ones are refused (`docs/VENDOR_DRIVERS.md`).
- Starlette 1.x: `templates.TemplateResponse(request, "x.html", ctx)`.
- `__version__` is in both `app/__init__.py` and the agent; keep them equal. Running the Downloads workflow with "Create a draft release" ticked makes a draft; publishing it is the owner's decision (`docs/RELEASING.md`).
- DB lives in `PRINTBRIDGE_DATA_DIR` (`/data` in Docker). Schema changes must keep an existing volume working (see `_add_missing_columns`).

## Gotchas
- Config is read at import time → tests re-import the app per test (`tests/conftest.py`).
- `navigator.clipboard` needs HTTPS; copy button has an `execCommand` fallback for plain-HTTP LAN.
- Image must be lowercase: `ghcr.io/evalote/printbridge:latest`; the GHCR *package* must be set Public separately from the repo.
- Windows agent: needs elevated PowerShell. Job reader needs `wevtutil sl Microsoft-Windows-PrintService/Operational /e:true`.

## More
`README.md` is for people who aren't technical: keep it short and plain, and put details in `docs/SERVER.md` (running, settings, security limits) · `docs/HTTPS.md` · `docs/RELEASING.md` (versions, downloads) · `docs/DOWNLOADS.md` (also the release notes) · `docs/HANDOFF.md` (history, status, what's verified vs not) · `docs/ROADMAP.md` · `docs/TESTING.md` (test workflow) · `docs/TEST_VM.md` (Proxmox test VM) · `docs/CONNECTIONS.md` (optional tools) · `CONTRIBUTING.md` · `TRUENAS.md`

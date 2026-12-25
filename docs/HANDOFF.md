# PrintBridge — history and status

## What it is / why
Printing across mixed environments is painful. PrintBridge = a self-hosted server + client agent so
users add the right printers in seconds with a short code, admins control printers/drivers/users centrally,
sign-in with local accounts. Goal: open source.

## Progress (chronological)
1. React mockup → runnable FastAPI + SQLite backend, admin pages, device-pairing page.
2. Permanent per-printer quick codes (replaced expiring codes), regenerate button.
3. Client agent: Linux/macOS via CUPS (driverless IPP Everywhere → raw fallback); Windows via PowerShell + "Microsoft IPP Class Driver". **Confirmed working on a Windows PC incl. test page.**
4. Drivers: upload, version detection (PPD header → PE resource → filename; manual wins), zip extraction + installer selection, assign driver to printer. Windows clients install the assigned driver since 2026-12 (`docs/VENDOR_DRIVERS.md`).
5. Admin polish: edit/delete printers, zero-printer onboarding, real print-job tracking + dashboard stats.
6. Deployment: Dockerfile → GitHub Actions → GHCR → TrueNAS SCALE 25.10.6 Custom App (port 8000, host-path volume at `/data`). **Confirmed then; agent on desktop → TrueNAS worked.** That TrueNAS box was retired in December 2026; testing moved to the VM in `docs/TEST_VM.md`.
7. Google/Microsoft SSO, local accounts (bcrypt), admin/user roles. SSO moved out after 0.1.0, into an add-on that is parked (`app/addons.py` is where add-ons plug in).
8. Automated pytest suite, VM/E2E scaffolding, and the fixes below. The only GitHub Actions workflow publishes the Docker image; tests don't run in CI yet.

## Security and upgrade fixes
- **Path traversal** in driver upload filename (wrote outside uploads dir). Tested.
- **Agent RCE vector**: Windows install interpolated a server-supplied host into elevated PowerShell → now validated. Tested.
- **DB migration**: old databases missing newer columns would crash after an image update → `_add_missing_columns`. Tested.

## Verification status — be honest about this
| Area | Status |
|---|---|
| API CRUD, pairing, jobs, drivers, auth matrix, roles, last-admin guard | ✅ automated (`make test`) |
| Usernames, password reset, sending email | ✅ `tests/test_accounts.py`, `tests/test_mailer.py` (a pretend mail server); ✅ sent through a real mail provider by the owner, 2026-12-23 |
| System settings page | ✅ `tests/test_settings.py`, `tests/test_admin_ui.py`; ❌ the email design was only looked at in Chromium, not in Outlook or phone apps |
| Finding printers on the network | ✅ `tests/test_printer_search.py` (stand-ins); by hand against CUPS' `ippeveprinter` and net-snmp, also from inside a Docker container; ❌ no real printer |
| Test pages | ✅ `tests/test_print_test_page.py` (stand-ins); by hand through CUPS as an IPP printer (PDF, PWG Raster, JPEG, PostScript, text); ❌ no real office, label or receipt printer |
| Setup guide of a new server | ✅ `tests/test_setup_guide.py`; ❌ not yet followed by a new user with the Windows app |
| Add-ons, and servers that used SSO in 0.1.0 | ✅ `tests/test_addons.py` |
| Printers an add-on assigns to people and computers | ✅ `tests/test_assigned_printers.py`; the scheduled task on real Windows in `scripts/e2e_desktop.py` |
| Linux agent vs real CUPS | ✅ manually earlier; ❌ not yet automated (`scripts/e2e_cups.sh` unrun) |
| Windows install | ✅ confirmed manually; ❌ not automated |
| Windows job reader (event 307) | ✅ in `windows-driver.yml` (Windows Server) |
| PE ProductVersion detection on real installer | ❌ untested |
| Admin UI in a real browser | ✅ Chromium, `tests/test_admin_ui.py` (main actions, filters, chart, window widths) |
| Docker image build | ✅ via GitHub Actions (green earlier) |

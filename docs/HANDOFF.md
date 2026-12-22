# PrintBridge — handoff summary

## What it is / why
Printing across mixed environments is painful. PrintBridge = a self-hosted server + client agent so
users add the right printers in seconds with a short code, admins control printers/drivers/users centrally,
sign-in via Google Workspace / Microsoft 365 SSO or local accounts. Goal: open source.

## Progress (chronological)
1. React mockup → runnable FastAPI + SQLite backend, admin pages, device-pairing page.
2. Permanent per-printer quick codes (replaced expiring codes), regenerate button.
3. Client agent: Linux/macOS via CUPS (driverless IPP Everywhere → raw fallback); Windows via PowerShell + "Microsoft IPP Class Driver". **Confirmed working on the owner's Windows PC incl. test page.**
4. Drivers: upload, version detection (PPD header → PE resource → filename; manual wins), zip extraction + installer selection, assign driver to printer. Uploading does **not** install OEM drivers on clients.
5. Admin polish: edit/delete printers, zero-printer onboarding, real print-job tracking + dashboard stats.
6. Deployment: Dockerfile → GitHub Actions → GHCR → TrueNAS SCALE 25.10.6 Custom App (port 8000, host-path volume at `/data`). **Confirmed running; agent on desktop → TrueNAS works.**
7. SSO (authlib OIDC, env-var configured), local accounts (bcrypt), separate Google/Microsoft/Users tabs, admin/user roles.
8. (this session) Automated pytest suite + fake OIDC provider, CI, VM/E2E scaffolding, and fixes below.

## Fixed during handoff (all covered by tests)
- **Path traversal** in driver upload filename (wrote outside uploads dir).
- **Agent RCE vector**: Windows install interpolated a server-supplied host into elevated PowerShell → now validated.
- SSO callback fallback called `parse_id_token` with wrong args (crash) → now fails closed.
- **DB migration**: old databases missing newer columns would crash after an image update → `_add_missing_columns`.

## Verification status — be honest about this
| Area | Status |
|---|---|
| API CRUD, pairing, jobs, drivers, auth matrix, roles, last-admin guard | ✅ automated (32 tests, this sandbox) |
| OIDC flow | ✅ against local fake provider only. ❌ real Google/Microsoft never tested (owner has no tenants yet) |
| Linux agent vs real CUPS | ✅ manually earlier; ❌ not yet automated (`scripts/e2e_cups.sh` unrun) |
| Windows install | ✅ owner confirmed manually; ❌ not automated |
| Windows job reader (event 307) | ❌ untested |
| PE ProductVersion detection on real installer | ❌ untested |
| Admin UI in a real browser (clicks, icon CDN) | ❌ never; only served HTML + API checked |
| Docker image build | ✅ via GitHub Actions (green earlier) |
| **Is the latest code (zip w/ SSO/local users/roles/zip extraction) pushed & deployed?** | ❓ unconfirmed — ask owner; compare `git log` vs TrueNAS behaviour |

# Roadmap (suggested order)
1. **Confirm deploy state**, push this pack, make CI green (esp. `e2e-cups`, `agent-windows` — both unproven).
2. **Real browser UI test** with Playwright MCP (`/ui-check`); fix icon CDN → vendor Tabler icons locally (offline LANs!).
3. **Windows E2E on CI** (finish TODO in `ci.yml`): agent installs a printer, assert `Get-Printer`; verify event-307 job reader.
4. **OEM driver install** on clients (currently a documented gap): agent downloads the assigned driver from the server and installs (`pnputil`/`Add-PrinterDriver`, CUPS PPD via `lpadmin -P`).
5. **Real SSO** once the owner has Google Workspace / Entra tenants; document restricting by domain (`org_domain` is stored but not enforced).
6. Hardening: rate-limit `/api/pair` + login; CSRF for cookie-auth mutations; set `SESSION_SECRET_KEY` in TrueNAS app; HTTPS/reverse-proxy guide; agent→server auth for `/api/print-jobs`.
7. Per-user/group printer access; persistent agent service/installer (.exe/.msi); browser extension.
8. Open-source readiness: LICENSE, CONTRIBUTING, issue templates, move `@app.on_event` → lifespan, `.dict()` → `.model_dump()`, Alembic if schema outgrows `_add_missing_columns`.

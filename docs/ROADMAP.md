# Roadmap (suggested order)
1. **Run the tests in CI.** There is no test workflow yet, only the Docker image one. Then add `e2e-cups` and a Windows agent job (both unproven).
2. **Real browser UI test** with Playwright; fix icon CDN → vendor Tabler icons locally (offline LANs!).
3. **Windows E2E on CI** (needs a new workflow): agent installs a printer, assert `Get-Printer`; verify event-307 job reader.
4. **OEM driver install** on clients (currently a documented gap): agent downloads the assigned driver from the server and installs (`pnputil`/`Add-PrinterDriver`, CUPS PPD via `lpadmin -P`).
5. **Real SSO** test against Google and Entra; enforce a domain allow-list (`org_domain` is stored but not enforced); support the Microsoft `common` tenant (issuer check fails today); handle an SSO sign-in whose email already has an account (server error today).
6. Hardening: re-check role and account on every request (a deleted admin keeps access today); rate-limit `/api/pair` + login; CSRF for cookie-auth mutations; HTTPS/reverse-proxy guide; agent→server auth for `/api/print-jobs`.
7. Per-user/group printer access; persistent agent service/installer (.exe/.msi); browser extension.
8. Open-source readiness: issue templates, private vulnerability reporting, move `@app.on_event` → lifespan, `.dict()` → `.model_dump()`, Alembic if schema outgrows `_add_missing_columns`.

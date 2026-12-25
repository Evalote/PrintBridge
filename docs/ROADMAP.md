# Roadmap
1. **Run the tests in CI.** There is no test workflow yet, only the Docker image one. Then add `e2e-cups` and a Windows agent job (both unproven).
2. **More status**: what a printer reports about itself (paper, toner); when each computer was last seen.
3. **Windows E2E on CI**: `windows-driver.yml` installs and prints through a vendor driver and reads the job back from the print log. Still to add: a normal Windows 11 PC.
4. **OEM driver install**: works on Windows, needs a try with a real vendor package and printer. Mac and Linux are designed, not built. See `docs/VENDOR_DRIVERS.md`.
5. Hardening: CSRF for cookie-auth mutations; requesting public HTTPS certificates (Let's Encrypt).
6. Background job reports on Linux and Mac (the Windows app has them) and .deb/.rpm packages (see `docs/RELEASING.md`); a code-signing certificate for Windows; browser extension.
7. Open-source readiness: issue templates, private vulnerability reporting, move `@app.on_event` → lifespan, `.dict()` → `.model_dump()`, Alembic if schema outgrows `_add_missing_columns`.

## Parked: add-ons for businesses
Not part of this repository. The free version comes first.
- Sign-in with Google Workspace and Microsoft 365, limited to a company's own email domains.
- Assigning printers to people and computers (the places it plugs into are in `app/addons.py`), and limiting which people or groups can use which printers.

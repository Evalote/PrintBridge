# Roadmap (suggested order)
1. **Run the tests in CI.** There is no test workflow yet, only the Docker image one. Then add `e2e-cups` and a Windows agent job (both unproven).
2. **Real printer status**: every printer is marked online when it is added and never checked. Then show when each computer was last seen.
3. **Windows E2E on CI**: `windows-driver.yml` installs and prints through a vendor driver and reads the job back from the print log. Still to add: a normal Windows 11 PC.
4. **OEM driver install**: works on Windows, needs a try with a real vendor package and printer. Mac and Linux are designed, not built. See `docs/VENDOR_DRIVERS.md`.
5. **Real SSO** test against Google and Entra; enforce a domain allow-list (`org_domain` is stored but not enforced); let a signed-in person link Google or Microsoft to their existing account (a matching email is refused today).
6. Hardening: CSRF for cookie-auth mutations; HTTPS/reverse-proxy guide.
7. Per-user/group printer access; persistent agent service (the Windows desktop app only runs while it is open) and .deb/.rpm packages (see `docs/RELEASING.md`); a code-signing certificate for Windows; browser extension.
8. Open-source readiness: issue templates, private vulnerability reporting, move `@app.on_event` → lifespan, `.dict()` → `.model_dump()`, Alembic if schema outgrows `_add_missing_columns`.

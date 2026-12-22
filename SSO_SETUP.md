# Setting up SSO (Google Workspace / Microsoft 365)

Real OIDC login — I tested the entire mechanism (redirect flow, RSA-signed
token verification, session creation, route protection, logout) end-to-end
against a fake local OIDC provider I built for testing, since this
environment has no network access to Google or Microsoft's actual servers.
The integration code itself is exercised for real; what's untested is
specifically "does it work against the real Google/Microsoft servers,"
which you'll be the first to try.

**You don't need a paid Google Workspace or Microsoft 365 subscription to
set this up and test it** — a free personal Google/Microsoft account is
enough to register an OAuth app and sign in. Workspace/M365 only matters
later if you want to *restrict* logins to your organization's domain.

## How it works

- No provider configured → the admin console stays fully open, no login
  required (same as it's always worked). This is what happens out of the
  box.
- Once you set credentials for **either** provider, login becomes required
  for the admin console. Anyone who successfully signs in gets full admin
  access — there's no per-user role/permission system yet, just "logged in
  or not."
- The `/device` page and the agent's pairing/job-reporting endpoints are
  **never** gated behind login — devices need to pair without a human
  sitting at a browser, so that flow stays exactly as it was.

## Google Workspace setup

1. Go to [console.cloud.google.com](https://console.cloud.google.com) and
   create a new project (or use an existing one).
2. Left sidebar → APIs & Services → OAuth consent screen. Choose "External"
   user type (unless you specifically have a Workspace org and want
   "Internal"). Fill in the required fields (app name, your email) — you
   can leave most fields at their defaults for testing.
3. APIs & Services → Credentials → Create Credentials → OAuth client ID.
   - Application type: **Web application**
   - Authorized redirect URI: `http://<your-server-address>:8000/auth/callback/google`
     (use your actual server's address — TrueNAS IP, domain, whatever
     you're running this on)
4. Copy the **Client ID** and **Client Secret** it gives you.
5. Set these as environment variables wherever the server runs:
   ```
   GOOGLE_CLIENT_ID=<your client id>
   GOOGLE_CLIENT_SECRET=<your client secret>
   ```

## Microsoft 365 / Entra ID setup

1. Go to [portal.azure.com](https://portal.azure.com) → Microsoft Entra ID
   → App registrations → New registration.
2. Name it anything. Under "Supported account types," choose based on who
   should be able to log in (personal Microsoft accounts, any
   organization, or just your own org).
3. Redirect URI: platform **Web**, URI:
   `http://<your-server-address>:8000/auth/callback/microsoft`
4. After creating it, note the **Application (client) ID** and
   **Directory (tenant) ID** from the Overview page.
5. Left sidebar → Certificates & secrets → New client secret. Copy the
   secret **value** immediately (it's only shown once).
6. Set these as environment variables:
   ```
   MICROSOFT_CLIENT_ID=<application client id>
   MICROSOFT_CLIENT_SECRET=<client secret value>
   MICROSOFT_TENANT_ID=<directory tenant id, or "common" for any Microsoft account>
   ```

## Setting the session secret

Also set `SESSION_SECRET_KEY` to a long random string — if you don't, the
server generates a random one at startup, which works fine but means
everyone gets signed out any time the server restarts. Generate one with:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

## Adding these to your deployment

**Docker Compose** (`docker-compose.yml`): add an `environment:` section
under the `printbridge` service:

```yaml
services:
  printbridge:
    # ...existing config...
    environment:
      - GOOGLE_CLIENT_ID=...
      - GOOGLE_CLIENT_SECRET=...
      - SESSION_SECRET_KEY=...
```

**TrueNAS Custom App**: look for an "Environment Variables" section in the
app's configuration and add the same keys/values there.

**Running locally** (`run.bat`/`run.sh`): set them in your shell before
running, e.g. on Windows PowerShell:
```powershell
$env:GOOGLE_CLIENT_ID="..."
$env:GOOGLE_CLIENT_SECRET="..."
.\run.bat
```

## If it doesn't work

- **Redirect URI mismatch errors** from Google/Microsoft almost always mean
  the URI registered in their console doesn't exactly match
  `http://<your-address>:<port>/auth/callback/google` (or `/microsoft`) —
  check for http vs https, trailing slashes, or a wrong port.
- **"Sign-in didn't complete" on the login page** — this is a real error
  message the app shows for OAuth failures (state mismatches, expired
  flows) instead of crashing; just try signing in again.
- Send me whatever error message or screenshot you get and I'll help debug
  it from there — this part I genuinely can't pre-verify further from my
  side.

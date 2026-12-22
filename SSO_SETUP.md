# Setting up SSO (Google Workspace / Microsoft 365)

PrintBridge signs people in with OpenID Connect. The whole flow is tested
automatically, but only against a local fake provider. **It has not been
confirmed against the real Google or Microsoft servers yet**, so please report
what you find.

A free personal Google account is enough to try Google sign-in. For Microsoft
you need an Entra ID tenant of your own.

## How it works

- With no provider set up and no local account, the console is open to anyone
  who can reach it.
- Once **either** provider is set up, or a local account exists, the console
  requires sign-in.
- **The first account ever created becomes an admin.** Everyone who signs in
  with SSO after that starts as a read-only **user**. An admin can promote
  them on the Users page.
- Removing an SSO account in PrintBridge ends its access right away, but the
  person can sign in again as a new read-only user. To keep them out, also
  remove them on the provider's side.
- PrintBridge **does not restrict sign-in by email domain**. Anyone your
  Google or Microsoft app lets through gets a read-only account, which can see
  printers and their quick codes. Restrict access on the provider's side, as
  described below.
- The `/device` page and the agent's pairing and job-report endpoints never
  require sign-in.

## Before you start

1. **Create a local admin account first**, on the Users page. If you set up
   SSO on an empty server, the first person to sign in becomes the admin, and
   you can no longer create a local account without signing in.
2. **Use a different email for that local account** than the one you'll use
   for SSO. Each email can belong to only one account, and signing in through
   a second method with the same email currently fails with a server error.
3. **Set up HTTPS and a domain name**, unless you're only testing on the
   server itself. [Google](https://developers.google.com/identity/protocols/oauth2/web-server)
   and [Microsoft](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url)
   accept plain `http://` redirect addresses only for `localhost`, and Google
   also refuses raw IP addresses. An address like `http://192.168.1.10:8000`
   won't work.

### Behind an HTTPS reverse proxy

The proxy must pass on the original `Host` header and set
`X-Forwarded-Proto: https`. Then tell the server to trust the proxy:

```
FORWARDED_ALLOW_IPS=<the proxy's IP address>
```

Without this, PrintBridge sends the provider an `http://` redirect address and
sign-in fails. Only list a proxy you control.

## Google Workspace setup

1. Go to [console.cloud.google.com](https://console.cloud.google.com) and
   create a new project (or use an existing one).
2. Left sidebar → APIs & Services → OAuth consent screen. Choose "External"
   user type, or "Internal" if you have a Workspace organization and want
   to let in only its members. Fill in the required fields (app name, your email) — you
   can leave most fields at their defaults for testing.
3. APIs & Services → Credentials → Create Credentials → OAuth client ID.
   - Application type: **Web application**
   - Authorized redirect URI: `https://<your-domain>/auth/callback/google`
     (or `http://localhost:8000/auth/callback/google` for a test on the
     server itself)
4. Copy the **Client ID** and **Client Secret** it gives you.
5. Set these as environment variables wherever the server runs:
   ```
   GOOGLE_CLIENT_ID=<your client id>
   GOOGLE_CLIENT_SECRET=<your client secret>
   ```

## Microsoft 365 / Entra ID setup

1. Go to [portal.azure.com](https://portal.azure.com) → Microsoft Entra ID
   → App registrations → New registration.
2. Name it anything. Under "Supported account types," choose accounts in
   **your own organization only**. The multi-organization options aren't
   expected to work yet (see the note below).
3. Redirect URI: platform **Web**, URI:
   `https://<your-domain>/auth/callback/microsoft`
   (or `http://localhost:8000/auth/callback/microsoft` for a local test)
4. After creating it, note the **Application (client) ID** and
   **Directory (tenant) ID** from the Overview page.
5. Left sidebar → Certificates & secrets → New client secret. Copy the
   secret **value** immediately (it's only shown once).
6. Set these as environment variables:
   ```
   MICROSOFT_CLIENT_ID=<application client id>
   MICROSOFT_CLIENT_SECRET=<client secret value>
   MICROSOFT_TENANT_ID=<directory (tenant) id>
   ```

**Always set `MICROSOFT_TENANT_ID` to your own tenant ID.** If you leave it
out, the server uses `common`, and sign-in is expected to fail: Microsoft's
tokens then name the person's own tenant as the issuer, which doesn't match the
issuer PrintBridge checks for.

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
      # Google, Microsoft or both
      - GOOGLE_CLIENT_ID=...
      - GOOGLE_CLIENT_SECRET=...
      - MICROSOFT_CLIENT_ID=...
      - MICROSOFT_CLIENT_SECRET=...
      - MICROSOFT_TENANT_ID=...
      - SESSION_SECRET_KEY=...
      - FORWARDED_ALLOW_IPS=...   # only behind a reverse proxy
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
  the URI registered in their console doesn't exactly match the one
  PrintBridge sent. Check for http vs https, trailing slashes, or a wrong
  port. If PrintBridge sends `http://` behind an HTTPS proxy, see
  [Behind an HTTPS reverse proxy](#behind-an-https-reverse-proxy).
- **"Sign-in didn't complete" on the login page** means the sign-in request
  expired or didn't match. Try again.
- **"Internal Server Error" after signing in with Microsoft** can mean
  `MICROSOFT_TENANT_ID` is missing or set to `common`.
- **"Internal Server Error" after signing in** can also mean a local account,
  or an account from the other provider, already uses that email.
- For anything else, open an issue with the error message and the server log.
  Remove client secrets and email addresses first.

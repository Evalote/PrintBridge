"""
Real SSO via OpenID Connect (OIDC), using authlib — the same library a huge
number of production Python apps use for this. Supports Google Workspace
and Microsoft 365 (Entra ID); both are standard OIDC providers, so the same
code path handles either one, just pointed at a different discovery URL.

Configuration is via environment variables, so nothing about which
providers are enabled lives in code or in the database:

  GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET
      From Google Cloud Console → APIs & Services → Credentials.
      Redirect URI to register there: <your-server-url>/auth/callback/google

  MICROSOFT_CLIENT_ID / MICROSOFT_CLIENT_SECRET / MICROSOFT_TENANT_ID
      From Azure Portal → App registrations. MICROSOFT_TENANT_ID can be a
      specific tenant ID, or "common" (the default) to allow any Microsoft
      account. "common" only works if the app registration itself allows
      accounts from outside your organization.
      Redirect URI to register there: <your-server-url>/auth/callback/microsoft

  SESSION_SECRET_KEY
      Used to sign the login session cookie. Set this to a long random
      string in production — if it's not set, a random one is generated at
      startup, which works fine for a single instance but means everyone
      gets logged out if the server restarts (a new key each time). For a
      real deployment, set this explicitly so it's stable across restarts.

A provider only becomes available once its client ID/secret are set — if
they're missing, that provider's login button just doesn't show up rather
than erroring.
"""

import os
import re
import time
import bcrypt
from authlib.integrations.starlette_client import OAuth

from . import database as db

oauth = OAuth()

GOOGLE_CONFIGURED = bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET"))
MICROSOFT_CONFIGURED = bool(os.environ.get("MICROSOFT_CLIENT_ID") and os.environ.get("MICROSOFT_CLIENT_SECRET"))

# Test hook: lets the fake local OIDC provider used for testing override
# where Google/Microsoft's discovery documents are fetched from, without
# needing real Google/Microsoft credentials or network access. Unset in
# any real deployment — this only exists so this integration could be
# exercised end-to-end against a provider I actually control for testing.
_GOOGLE_DISCOVERY_OVERRIDE = os.environ.get("_TEST_GOOGLE_DISCOVERY_URL")
_MICROSOFT_DISCOVERY_OVERRIDE = os.environ.get("_TEST_MICROSOFT_DISCOVERY_URL")

if GOOGLE_CONFIGURED:
    oauth.register(
        name="google",
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        server_metadata_url=_GOOGLE_DISCOVERY_OVERRIDE or "https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

if MICROSOFT_CONFIGURED:
    tenant = os.environ.get("MICROSOFT_TENANT_ID", "").strip() or "common"
    oauth.register(
        name="microsoft",
        client_id=os.environ["MICROSOFT_CLIENT_ID"],
        client_secret=os.environ["MICROSOFT_CLIENT_SECRET"],
        server_metadata_url=_MICROSOFT_DISCOVERY_OVERRIDE or f"https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


_TENANT_ID_RE = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)


async def id_token_claims_options(client) -> dict | None:
    """Extra ID token checks for providers that serve many tenants from one
    address, or None to use authlib's own check (an exact issuer match).

    Microsoft's "common" and "organizations" addresses publish the issuer as a
    template, https://login.microsoftonline.com/{tenantid}/v2.0, while each
    token names the person's own tenant. Microsoft's rules for that case: the
    token's `tid` must be a tenant ID, `iss` must be the template filled in with
    it, and the signing key must be allowed to sign for that issuer.
    https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens
    """
    metadata = await client.load_server_metadata()
    template = metadata.get("issuer", "")
    if "{tenantid}" not in template:
        return None

    def issuer_is_valid(claims, issuer) -> bool:
        tenant_id = claims.get("tid")
        if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
            return False
        if issuer != template.replace("{tenantid}", tenant_id):
            return False
        # Read the keys now, not earlier: authlib fetches them while checking
        # the signature, just before it calls this.
        keys = client.server_metadata.get("jwks", {}).get("keys", [])
        key = next((k for k in keys if k.get("kid") == claims.header.get("kid")), None)
        if key is None:
            return False
        return key.get("issuer", template).replace("{tenantid}", tenant_id) == issuer

    return {
        "iss": {"essential": True, "validate": issuer_is_valid},
        "aud": {"essential": True, "value": client.client_id},
    }


class EmailAlreadyUsed(ValueError):
    """Someone signed in with SSO, but another account has that email."""


def configured_providers() -> list[str]:
    providers = []
    if GOOGLE_CONFIGURED:
        providers.append("google")
    if MICROSOFT_CONFIGURED:
        providers.append("microsoft")
    return providers


def any_user_exists() -> bool:
    with db.get_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
        return row["c"] > 0


def get_session_user(session_user: dict) -> dict | None:
    """Look up the account a session cookie refers to, or None if it's gone.
    Provider and email must match as well as the id: if the database was reset
    but SESSION_SECRET_KEY kept, the same id can belong to someone else."""
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT id, email, name, picture, provider, role FROM users
               WHERE id = ? AND provider = ? AND email = ?""",
            (session_user.get("id"), session_user.get("provider"), session_user.get("email")),
        ).fetchone()
        return dict(row) if row else None


def get_user(user_id: int) -> dict | None:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def upsert_user_from_claims(provider: str, claims: dict) -> dict:
    """
    Called after a successful OIDC login with the verified ID token claims.
    Creates the user on first login, updates their info on every login
    after that (name/picture can change provider-side), and returns the
    user row to store in the session.

    Role assignment: the very first account this server ever sees — SSO or
    local — becomes admin, since otherwise nobody would have the ability to
    promote anyone else. Every SSO account after that starts as a regular
    user by default; someone with an existing account has to promote them
    from the Users tab. This matters because SSO accounts are created
    automatically on first login with no explicit "create account" step —
    without this, anyone in an allowed org who simply signs in would get
    full admin access, which isn't a safe default.

    Raises EmailAlreadyUsed if a different account has this email. The two are
    never joined automatically: a provider's email claim isn't proof of who
    someone is (Microsoft says not to rely on it), so joining them could hand
    an admin account to whoever can put that address on their own account.
    """
    email = claims.get("email")
    if not email:
        raise ValueError("Provider didn't return an email claim")

    name = claims.get("name", email)
    picture = claims.get("picture")
    subject = claims["sub"]
    org_domain = email.split("@", 1)[-1] if "@" in email else None
    now = time.time()

    with db.get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM users WHERE provider = ? AND provider_subject = ?",
            (provider, subject),
        ).fetchone()

        if existing:
            conn.execute(
                "UPDATE users SET name = ?, picture = ?, last_login_at = ? WHERE id = ?",
                (name, picture, now, existing["id"]),
            )
            user_id = existing["id"]
        else:
            if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(?)", (email,)).fetchone():
                raise EmailAlreadyUsed("Another account already uses this email")

            is_first_ever = not any_user_exists()
            role = "admin" if is_first_ever else "user"
            cur = conn.execute(
                """INSERT INTO users (email, name, picture, provider, provider_subject, role, org_domain, created_at, last_login_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (email, name, picture, provider, subject, role, org_domain, now, now),
            )
            user_id = cur.lastrowid

        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(user)


# ---------- Local accounts (non-SSO fallback) ----------
# Stored in the same `users` table as SSO logins, using provider="local"
# and the email itself as the provider_subject — this reuses the same
# session/require_login machinery SSO already has, rather than building a
# parallel system.

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False  # malformed hash — fail closed, not open


def create_local_user(email: str, name: str, password: str, role: str = "user") -> dict:
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    email = email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("Enter a valid email address")
    if role not in ("admin", "user"):
        raise ValueError("Role must be 'admin' or 'user'")

    now = time.time()
    org_domain = email.split("@", 1)[-1]
    with db.get_db() as conn:
        existing = conn.execute("SELECT id FROM users WHERE lower(email) = ?", (email,)).fetchone()
        if existing:
            raise ValueError("An account with that email already exists")

        # The very first account this server ever sees becomes admin
        # regardless of what was requested — otherwise a fresh install
        # could end up with zero admins and nobody able to fix that.
        is_first_ever = not any_user_exists()
        final_role = "admin" if is_first_ever else role

        cur = conn.execute(
            """INSERT INTO users (email, name, provider, provider_subject, password_hash, role, org_domain, created_at, last_login_at)
               VALUES (?, ?, 'local', ?, ?, ?, ?, ?, NULL)""",
            (email, name or email, email, hash_password(password), final_role, org_domain, now),
        )
        user = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(user)


def set_user_role(user_id: int, role: str) -> dict:
    if role not in ("admin", "user"):
        raise ValueError("Role must be 'admin' or 'user'")

    with db.get_db() as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            raise ValueError("User not found")

        # Refuse to demote the last remaining admin — that would lock
        # everyone out of account management with no way back in short of
        # editing the database directly.
        if existing["role"] == "admin" and role != "admin":
            admin_count = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE role = 'admin'"
            ).fetchone()["c"]
            if admin_count <= 1:
                raise ValueError("Can't remove the last admin — promote someone else first")

        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(updated)


def verify_local_login(email: str, password: str) -> dict | None:
    email = email.strip().lower()
    with db.get_db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE provider = 'local' AND email = ?", (email,)
        ).fetchone()
        if not user or not user["password_hash"]:
            return None
        if not verify_password(password, user["password_hash"]):
            return None

        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (time.time(), user["id"]))
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        return dict(updated)


def local_users_exist() -> bool:
    with db.get_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM users WHERE provider = 'local'").fetchone()
        return row["c"] > 0


def any_auth_configured() -> bool:
    """Login should be required once ANY auth method is set up — an SSO
    provider configured via env vars, OR at least one local account having
    been created. Matches the same 'stay open until something's actually
    configured' philosophy the SSO-only version used."""
    return bool(configured_providers()) or local_users_exist()

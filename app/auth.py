"""
Accounts, passwords and roles.

Other ways to sign in can be added from outside (see addons.py). Their accounts
are in the same `users` table, with the method's id as the provider.

SESSION_SECRET_KEY signs the login session cookie. Set it to a long random
string in production: if it's not set, a random one is generated at startup,
which means everyone gets logged out when the server restarts.
"""

import os
import time

import bcrypt
from fastapi import Request

from . import addons
from . import database as db


def configured_providers() -> list[str]:
    return [method.id for method in addons.sign_in_methods]


def unused_sso_settings() -> bool:
    """True if this server is set up for Google or Microsoft sign-in, which was
    built in until version 0.1.0, but no add-on provides it now."""
    return not addons.sign_in_methods and any(
        os.environ.get(f"{name}_CLIENT_ID") and os.environ.get(f"{name}_CLIENT_SECRET")
        for name in ("GOOGLE", "MICROSOFT"))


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


def start_session(request: Request, user: dict):
    request.session["user"] = {
        key: user[key] for key in ("id", "email", "name", "picture", "provider", "role")
    }


def can_sign_in(user: dict) -> bool:
    """False for an account whose sign-in method isn't on this server any more."""
    if user["provider"] == "local":
        return bool(user["password_hash"])
    return user["provider"] in configured_providers()


def nobody_can_manage() -> bool:
    """True if sign-in is required, but no admin has a way to sign in. The
    person who runs the server can fix that with set_local_admin."""
    if configured_providers() or not any_auth_configured():
        return False
    with db.get_db() as conn:
        admins = conn.execute("SELECT * FROM users WHERE role = 'admin'").fetchall()
        return not any(can_sign_in(admin) for admin in admins)


def check_admin_remains(conn, user):
    """Raise ValueError if `user` is the last admin, or the last one who can
    still sign in. Without them everyone would be locked out of account
    management, with no way back from the console."""
    if user["role"] != "admin":
        return
    others = conn.execute("SELECT * FROM users WHERE role = 'admin' AND id != ?", (user["id"],)).fetchall()
    if not others:
        raise ValueError("Can't remove the last admin — promote someone else first")
    if can_sign_in(user) and not any(can_sign_in(other) for other in others):
        raise ValueError("Can't remove the last admin who can sign in — promote someone with a local account first")


# ---------- Local accounts ----------
# Stored with provider="local" and the email itself as the provider_subject.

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


def set_local_admin(email: str, password: str) -> str:
    """Give this email a local admin account with this password, whatever it had
    before. Only for the person who runs the server (serve.py --set-admin): it
    is the way back in when no admin can sign in. Returns what was done."""
    email = email.strip().lower()
    with db.get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM users WHERE lower(email) = ? ORDER BY provider = 'local' DESC", (email,)).fetchone()
        if existing:
            if len(password) < 8:
                raise ValueError("Password must be at least 8 characters")
            conn.execute(
                """UPDATE users SET provider = 'local', provider_subject = ?, email = ?, password_hash = ?,
                   role = 'admin' WHERE id = ?""",
                (email, email, hash_password(password), existing["id"]))
            return f"{email} is an admin and signs in with the new password."
    create_local_user(email, "", password, "admin")
    return f"Created the admin account {email}."


def set_user_role(user_id: int, role: str) -> dict:
    if role not in ("admin", "user"):
        raise ValueError("Role must be 'admin' or 'user'")

    with db.get_db() as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            raise ValueError("User not found")

        if role != "admin":
            check_admin_remains(conn, existing)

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


def any_auth_configured() -> bool:
    """Login is required once there is any way to sign in or any account. That
    includes accounts and settings of a sign-in method that is gone: otherwise a
    server used only with that method would open up to everyone."""
    return bool(configured_providers()) or unused_sso_settings() or any_user_exists()

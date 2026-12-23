"""
Accounts, passwords and roles.

Other ways to sign in can be added from outside (see addons.py). Their accounts
are in the same `users` table, with the method's id as the provider.

The session cookie is signed with the key in the file `session_key` in the data
folder, or with SESSION_SECRET_KEY if that is set (see private_files.py).
"""

import hashlib
import os
import re
import secrets
import time
import unicodedata

import bcrypt
from fastapi import Request

from . import addons
from . import database as db
from . import settings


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


# The columns that may leave the server. The others are secrets.
PUBLIC_COLUMNS = ("id", "username", "email", "name", "picture", "provider", "role",
                  "org_domain", "created_at", "last_login_at")


def public_user(user) -> dict:
    return {column: user[column] for column in PUBLIC_COLUMNS}


def get_session_user(session_user: dict) -> dict | None:
    """Look up the account a session cookie refers to, or None if it's gone.
    The stamp must match as well as the id: it changes with the password, which
    signs out everyone who used the old one. It also tells accounts apart if the
    database was reset but the key that signs the cookies kept."""
    hours = settings.get("session_hours")
    # Sessions from before this setting existed don't say when they started.
    if hours != settings.NEVER and time.time() - session_user.get("at", 0) > hours * 3600:
        return None
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ? AND session_stamp = ?",
                           (session_user.get("id"), session_user.get("stamp"))).fetchone()
        return public_user(row) if row else None


def get_user(user_id: int) -> dict | None:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def start_session(request: Request, user: dict):
    with db.get_db() as conn:
        # Accounts from an add-on or an older version don't have a stamp yet.
        conn.execute("UPDATE users SET session_stamp = COALESCE(session_stamp, ?) WHERE id = ?",
                     (secrets.token_hex(16), user["id"]))
        stamp = conn.execute("SELECT session_stamp FROM users WHERE id = ?", (user["id"],)).fetchone()[0]
    request.session["user"] = {"id": user["id"], "stamp": stamp, "at": time.time()}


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
# Stored with provider="local" and a random provider_subject (older ones: their
# email). People sign in with their username or email. A username never contains
# "@" and an email always does, so the two can't be mixed up. Accounts from
# before usernames existed only have an email.

class WrongPassword(ValueError):
    pass


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def check_password_length(password: str):
    """Only for new passwords, so a longer minimum doesn't lock anyone out."""
    shortest = settings.get("password_min_length")
    if len(password) < shortest:
        raise ValueError(f"Password must be at least {shortest} characters")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False  # malformed hash — fail closed, not open


def clean_username(username: str | None) -> str | None:
    """Lower case, so that Billy and billy are the same person. None if empty."""
    username = unicodedata.normalize("NFKC", username or "").strip().lower()
    if not username:
        return None
    if not re.fullmatch(r"[\w.-]{2,50}", username):
        raise ValueError("A username has 2 to 50 letters, digits, dots, dashes or underscores")
    return username


def clean_email(email: str | None) -> str | None:
    email = (email or "").strip().lower()
    if not email:
        return None
    if len(email) > 254 or not re.fullmatch(r"[^\s@<>,;]+@[^\s@<>,;]+", email):
        raise ValueError("Enter a valid email address")
    return email


def check_not_taken(conn, username: str | None, email: str | None, user_id: int | None = None):
    for column, value, label in (("username", username, "username"), ("email", email, "email")):
        if value and conn.execute(f"SELECT 1 FROM users WHERE lower({column}) = ? AND id IS NOT ?",
                                  (value, user_id)).fetchone():
            raise ValueError(f"An account with that {label} already exists")


def create_local_user(email: str | None, name: str, password: str, role: str = "user",
                      username: str | None = None) -> dict:
    check_password_length(password)
    username, email = clean_username(username), clean_email(email)
    if not username and not email:
        raise ValueError("Enter a username")
    if role not in ("admin", "user"):
        raise ValueError("Role must be 'admin' or 'user'")

    now = time.time()
    with db.get_db() as conn:
        check_not_taken(conn, username, email)

        # The very first account this server ever sees becomes admin
        # regardless of what was requested — otherwise a fresh install
        # could end up with zero admins and nobody able to fix that.
        is_first_ever = not any_user_exists()
        final_role = "admin" if is_first_ever else role

        cur = conn.execute(
            """INSERT INTO users (username, email, name, provider, provider_subject, password_hash, role, org_domain, created_at)
               VALUES (?, ?, ?, 'local', ?, ?, ?, ?, ?)""",
            (username, email, name or username or email, secrets.token_hex(16), hash_password(password), final_role,
             email.split("@", 1)[-1] if email else None, now),
        )
        user = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(user)


def store_password(conn, user_id: int, password: str):
    """Also signs the person out everywhere and cancels a reset link."""
    check_password_length(password)
    conn.execute(
        """UPDATE users SET password_hash = ?, session_stamp = ?, reset_token_hash = NULL, reset_expires_at = NULL
           WHERE id = ?""", (hash_password(password), secrets.token_hex(16), user_id))


def change_own_password(user_id: int, current: str, new: str) -> dict:
    """For someone who is signed in. Asks for the current password, so that
    nobody can take over an account on a computer that was left open."""
    with db.get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            raise LookupError("User not found")
        if user["provider"] != "local":
            raise ValueError("This account's password is managed by the service it signs in with")
        if not user["password_hash"] or not verify_password(current, user["password_hash"]):
            raise WrongPassword("The current password is incorrect")
        if new == current:
            raise ValueError("The new password must be different from the current one")
        store_password(conn, user_id, new)
        return dict(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def update_local_user(user_id: int, changes: dict) -> dict:
    """Change a local account's username, email, name or password. Only the keys
    in `changes` are touched."""
    with db.get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            raise LookupError("User not found")
        if user["provider"] != "local":
            raise ValueError("This person's details come from the service they sign in with")
        username = clean_username(changes["username"]) if "username" in changes else user["username"]
        email = user["email"]
        # An unchanged email is fine, so older accounts stay editable.
        if "email" in changes and (changes["email"] or "").strip().lower() != (email or ""):
            email = clean_email(changes["email"])
        if not username and (user["username"] or not email):
            raise ValueError("Enter a username")
        check_not_taken(conn, username, email, user_id)
        name = (changes.get("name", user["name"]) or "").strip() or username or email
        conn.execute("UPDATE users SET username = ?, email = ?, name = ?, org_domain = ? WHERE id = ?",
                     (username, email, name, email.split("@", 1)[-1] if email else None, user_id))
        if email != user["email"]:  # a link sent to the old address must stop working
            conn.execute("UPDATE users SET reset_token_hash = NULL, reset_expires_at = NULL WHERE id = ?", (user_id,))
        if changes.get("password"):
            store_password(conn, user_id, changes["password"])
        return dict(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def set_local_admin(login: str, password: str) -> str:
    """Give this username or email a local admin account with this password,
    whatever it had before. Only for the person who runs the server (serve.py
    --set-admin): it is the way back in when no admin can sign in. Returns what
    was done."""
    is_email = "@" in login
    login = login.strip().lower() if is_email else clean_username(login)
    with db.get_db() as conn:
        existing = conn.execute(
            f"SELECT * FROM users WHERE lower({'email' if is_email else 'username'}) = ?", (login,)).fetchone()
        if existing:
            store_password(conn, existing["id"], password)
            conn.execute("UPDATE users SET provider = 'local', provider_subject = ?, role = 'admin' WHERE id = ?",
                         (secrets.token_hex(16), existing["id"]))
            return f"{login} is an admin and signs in with the new password."
    if is_email:
        create_local_user(login, "", password, "admin")
    else:
        create_local_user(None, "", password, "admin", username=login)
    return f"Created the admin account {login}."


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


def find_local_user(conn, login: str):
    login = unicodedata.normalize("NFKC", login).strip().lower()
    return conn.execute("SELECT * FROM users WHERE provider = 'local' AND (username = ? OR lower(email) = ?)",
                        (login, login)).fetchone()


def verify_local_login(login: str, password: str) -> dict | None:
    """The account with this username or email, if the password is right."""
    with db.get_db() as conn:
        user = find_local_user(conn, login)
        if not user or not user["password_hash"]:
            return None
        if not verify_password(password, user["password_hash"]):
            return None

        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (time.time(), user["id"]))
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        return dict(updated)


# ---------- Password reset by email ----------

RESET_LIFETIME = 3600


def hash_reset_token(token: str) -> str:
    # Long and random, so a plain SHA-256 is enough (as for a computer's key).
    return hashlib.sha256(token.encode()).hexdigest()


def start_password_reset(login: str) -> tuple[dict, str] | None:
    """A new reset token for this person, or None if there is no local account
    with an email address to send it to. Only the newest token works, once."""
    token = secrets.token_urlsafe(32)
    with db.get_db() as conn:
        user = find_local_user(conn, login)
        if not user or not user["email"]:
            return None
        conn.execute("UPDATE users SET reset_token_hash = ?, reset_expires_at = ? WHERE id = ?",
                     (hash_reset_token(token), time.time() + RESET_LIFETIME, user["id"]))
        return public_user(user), token


def finish_password_reset(token: str, password: str) -> bool:
    """False if the token is wrong, used or expired."""
    with db.get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # so that two requests can't both use it
        user = conn.execute("SELECT id FROM users WHERE provider = 'local' AND reset_token_hash = ? AND reset_expires_at > ?",
                            (hash_reset_token(token), time.time())).fetchone()
        if not user:
            return False
        store_password(conn, user["id"], password)
        return True


def any_auth_configured() -> bool:
    """Login is required once there is any way to sign in or any account. That
    includes accounts and settings of a sign-in method that is gone: otherwise a
    server used only with that method would open up to everyone."""
    return bool(configured_providers()) or unused_sso_settings() or any_user_exists()

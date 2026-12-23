"""Secrets the server has to keep: small files in the data folder that only this
program's user can read. They are never in the database, so a copy of the
database doesn't give them away."""

import logging
import os
import secrets
from pathlib import Path

logger = logging.getLogger("uvicorn.error")


def read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def write(path: Path, text: str):
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    # Private from the start, not only after a chmod.
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(new, path)


def session_key(path: Path) -> str:
    """What signs the sign-in cookies. Made on the first start and kept, so that
    a restart doesn't sign everyone out. SESSION_SECRET_KEY goes before the file."""
    from_environment = os.environ.get("SESSION_SECRET_KEY")
    if from_environment:
        return from_environment
    try:
        saved = (read(path) or "").strip()
        if len(saved) >= 32:  # an empty or damaged file must not become a key that can be guessed
            return saved
        key = secrets.token_hex(32)
        write(path, key)
        return key
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Can't use %s (%s). Everyone has to sign in again after a restart.", path, e)
        return secrets.token_hex(32)

import re
import sqlite3
import secrets
import string
import time
import os
from pathlib import Path
from contextlib import contextmanager

# Defaults to the same location as before (right next to this file) so
# nothing changes for people running this outside a container. Set
# PRINTBRIDGE_DATA_DIR to point the database somewhere persistent — a
# mounted volume, for example, when running in Docker.
DATA_DIR = Path(os.environ.get("PRINTBRIDGE_DATA_DIR", Path(__file__).parent))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "printbridge.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS printers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    building TEXT,
    floor TEXT,
    location TEXT,  -- the room or area
    driver TEXT,
    driver_id INTEGER REFERENCES drivers(id),
    driver_model TEXT,
    status TEXT DEFAULT 'unknown',
    status_detail TEXT,
    checked_at REAL,
    last_online_at REAL,
    offline_since REAL,
    offline_alerted_at REAL,
    quick_code TEXT UNIQUE,
    code_expires_at REAL,
    code_max_uses INTEGER,
    code_uses INTEGER NOT NULL DEFAULT 0,
    printer_uri TEXT,
    kind TEXT NOT NULL DEFAULT 'office',
    created_at REAL
);

CREATE TABLE IF NOT EXISTS drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    vendor TEXT,
    version TEXT,
    filename TEXT,
    original_name TEXT,
    detection_method TEXT,
    extracted_filename TEXT,
    size INTEGER,
    sha256 TEXT,
    windows_models TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    os TEXT,
    paired_at REAL,
    key_hash TEXT,
    revoked_at REAL
);

CREATE TABLE IF NOT EXISTS device_printers (
    device_id INTEGER,
    printer_id INTEGER,
    PRIMARY KEY (device_id, printer_id)
);

CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    printer_id INTEGER REFERENCES printers(id),
    device_id INTEGER REFERENCES devices(id),
    external_job_id TEXT,
    job_name TEXT,
    pages INTEGER,
    completed_at REAL,
    reported_at REAL,
    UNIQUE(printer_id, device_id, external_job_id)
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE,
    email TEXT UNIQUE,
    name TEXT,
    picture TEXT,
    provider TEXT NOT NULL,
    provider_subject TEXT NOT NULL,
    password_hash TEXT,
    role TEXT NOT NULL DEFAULT 'user',
    org_domain TEXT,
    created_at REAL,
    last_login_at REAL,
    session_stamp TEXT,
    reset_token_hash TEXT,
    reset_expires_at REAL,
    UNIQUE(provider, provider_subject)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _add_missing_columns(conn):
    """Lightweight forward-only migration. CREATE TABLE IF NOT EXISTS never
    alters an existing table, so a database created by an older version would
    be missing newer columns and crash. For every column the current SCHEMA
    declares but the live table lacks, ALTER TABLE ... ADD COLUMN.
    (Doesn't handle renames/drops or adding UNIQUE/NOT NULL-without-default
    columns — use a real migration tool like Alembic if you need those.)"""
    scratch = sqlite3.connect(":memory:")
    scratch.executescript(SCHEMA)
    for (table,) in scratch.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for _cid, col, ctype, notnull, default, _pk in scratch.execute(f"PRAGMA table_info({table})"):
            if col in have:
                continue
            ddl = f"ALTER TABLE {table} ADD COLUMN {col} {ctype or ''}"
            if notnull and default is not None:
                ddl += f" NOT NULL DEFAULT {default}"
            elif default is not None:
                ddl += f" DEFAULT {default}"
            conn.execute(ddl)
    scratch.close()


def _count_jobs_per_device(conn):
    """Older databases have UNIQUE(printer_id, external_job_id) on print_jobs,
    which drops a job when another computer already used the same job number.
    SQLite can't change a constraint in place, so rebuild the table once."""
    unique_columns = [
        [c["name"] for c in conn.execute(f"PRAGMA index_info({index['name']})")]
        for index in conn.execute("PRAGMA index_list(print_jobs)") if index["unique"]
    ]
    if ["printer_id", "external_job_id"] in unique_columns:
        _rebuild_table(conn, "print_jobs")


def _make_email_optional(conn):
    """Up to 0.1.0 every account needed an email address, and there were no
    usernames. This also adds the UNIQUE to the new username column."""
    if any(c["name"] == "email" and c["notnull"] for c in conn.execute("PRAGMA table_info(users)")):
        _rebuild_table(conn, "users")


def _drop_old_choices(conn):
    """The first System settings page saved these two choices, which no longer
    exist. Without them the defaults in settings.py apply."""
    conn.execute("""DELETE FROM settings WHERE (key = 'session_hours' AND value = '0')
                    OR (key = 'date_format' AND value = '""')""")


def _rebuild_table(conn, table):
    """Copy a table into a new one that has the constraints in SCHEMA."""
    columns = ", ".join(r["name"] for r in conn.execute(f"PRAGMA table_info({table})"))
    create = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\n\);", SCHEMA, re.DOTALL).group(0)
    conn.commit()
    # One transaction, so a crash halfway leaves the old table untouched.
    conn.execute("PRAGMA foreign_keys = OFF")  # only allowed outside a transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"ALTER TABLE {table} RENAME TO {table}_old")
        conn.execute(create)
        conn.execute(f"INSERT INTO {table} ({columns}) SELECT {columns} FROM {table}_old")
        conn.execute(f"DROP TABLE {table}_old")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def init_db():
    with get_db() as conn:
        conn.executescript(SCHEMA)
        _add_missing_columns(conn)
        _count_jobs_per_device(conn)
        _make_email_optional(conn)
        _drop_old_choices(conn)
    if os.name == "posix":
        # It holds password hashes, so other users on this computer can't read it.
        DB_PATH.chmod(0o600)


def generate_code(length: int = 6) -> str:
    alphabet = "0123456789ACDEFGHJKMNPQRTUVWXY"  # no ambiguous chars (0/O, 1/I, etc)
    return "".join(secrets.choice(alphabet) for _ in range(length))

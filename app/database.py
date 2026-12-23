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
    location TEXT,
    driver TEXT,
    driver_id INTEGER REFERENCES drivers(id),
    driver_model TEXT,
    status TEXT DEFAULT 'unknown',
    status_detail TEXT,
    checked_at REAL,
    last_online_at REAL,
    offline_since REAL,
    quick_code TEXT UNIQUE,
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
    email TEXT UNIQUE NOT NULL,
    name TEXT,
    picture TEXT,
    provider TEXT NOT NULL,
    provider_subject TEXT NOT NULL,
    password_hash TEXT,
    role TEXT NOT NULL DEFAULT 'user',
    org_domain TEXT,
    created_at REAL,
    last_login_at REAL,
    UNIQUE(provider, provider_subject)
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
    if ["printer_id", "external_job_id"] not in unique_columns:
        return
    columns = ", ".join(r["name"] for r in conn.execute("PRAGMA table_info(print_jobs)"))
    create = re.search(r"CREATE TABLE IF NOT EXISTS print_jobs \(.*?\n\);", SCHEMA, re.DOTALL).group(0)
    # One transaction, so a crash halfway leaves the old table untouched.
    conn.execute("PRAGMA foreign_keys = OFF")  # only allowed outside a transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("ALTER TABLE print_jobs RENAME TO print_jobs_old")
        conn.execute(create)
        conn.execute(f"INSERT INTO print_jobs ({columns}) SELECT {columns} FROM print_jobs_old")
        conn.execute("DROP TABLE print_jobs_old")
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
    if os.name == "posix":
        # It holds password hashes, so other users on this computer can't read it.
        DB_PATH.chmod(0o600)


def generate_code(length: int = 6) -> str:
    alphabet = "0123456789ACDEFGHJKMNPQRTUVWXY"  # no ambiguous chars (0/O, 1/I, etc)
    return "".join(secrets.choice(alphabet) for _ in range(length))

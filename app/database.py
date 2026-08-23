import sqlite3
import random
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
    status TEXT DEFAULT 'online',
    quick_code TEXT UNIQUE,
    printer_uri TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    vendor TEXT,
    version TEXT,
    filename TEXT,
    detection_method TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    os TEXT,
    paired_at REAL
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
    UNIQUE(printer_id, external_job_id)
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


def init_db():
    with get_db() as conn:
        conn.executescript(SCHEMA)


def generate_code(length: int = 6) -> str:
    alphabet = "0123456789ACDEFGHJKMNPQRTUVWXY"  # no ambiguous chars (0/O, 1/I, etc)
    return "".join(random.choice(alphabet) for _ in range(length))

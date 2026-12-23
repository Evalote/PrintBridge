import importlib
import sqlite3
import sys

import app  # noqa: F401 - the tests below re-import app.database


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    """A DB created by an older PrintBridge (no users.role etc.) must upgrade in place."""
    old = sqlite3.connect(tmp_path / "printbridge.db")
    old.executescript("""
        CREATE TABLE printers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, location TEXT,
            driver TEXT, status TEXT DEFAULT 'online', quick_code TEXT UNIQUE, created_at REAL);
        CREATE TABLE drivers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, vendor TEXT,
            version TEXT, filename TEXT, created_at REAL);
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, name TEXT,
            picture TEXT, provider TEXT NOT NULL, provider_subject TEXT NOT NULL, created_at REAL, last_login_at REAL);
        CREATE TABLE devices (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, os TEXT, paired_at REAL);
        INSERT INTO printers (name, quick_code) VALUES ('Legacy', 'ABC234');
        INSERT INTO users (email, provider, provider_subject) VALUES ('a@x.com', 'google', 's');
    """)
    old.commit(); old.close()

    monkeypatch.setenv("PRINTBRIDGE_DATA_DIR", str(tmp_path))
    for m in ("app.database",):
        sys.modules.pop(m, None)
    sys.modules["app"].__dict__.pop("database", None)
    db = importlib.import_module("app.database")
    db.init_db()
    db.init_db()  # idempotent

    with db.get_db() as conn:
        assert {r[1] for r in conn.execute("PRAGMA table_info(users)")} >= {"role", "password_hash", "org_domain"}
        assert {r[1] for r in conn.execute("PRAGMA table_info(printers)")} >= {"printer_uri", "driver_id"}
        assert {r[1] for r in conn.execute("PRAGMA table_info(devices)")} >= {"key_hash", "revoked_at"}
        assert conn.execute("SELECT name FROM printers").fetchone()["name"] == "Legacy"
        assert conn.execute("SELECT kind FROM printers").fetchone()["kind"] == "office"
        assert conn.execute("SELECT role FROM users").fetchone()["role"] == "user"


def test_old_job_table_is_rebuilt_to_count_per_computer(tmp_path, monkeypatch):
    old = sqlite3.connect(tmp_path / "printbridge.db")
    old.executescript("""
        CREATE TABLE print_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, printer_id INTEGER, device_id INTEGER,
            external_job_id TEXT, job_name TEXT, pages INTEGER, completed_at REAL, reported_at REAL,
            UNIQUE(printer_id, external_job_id));
        INSERT INTO print_jobs (id, printer_id, device_id, external_job_id, job_name, pages, completed_at)
            VALUES (7, 1, 1, 'Q-1', 'doc', 3, 5.0), (8, 1, NULL, 'Q-2', 'old agent', NULL, 6.0);
    """)
    old.commit(); old.close()

    monkeypatch.setenv("PRINTBRIDGE_DATA_DIR", str(tmp_path))
    sys.modules.pop("app.database", None)
    sys.modules["app"].__dict__.pop("database", None)
    db = importlib.import_module("app.database")
    db.init_db()
    db.init_db()  # idempotent

    with db.get_db() as conn:
        rows = [tuple(r) for r in conn.execute(
            "SELECT id, printer_id, device_id, external_job_id, job_name, pages, completed_at FROM print_jobs")]
        assert rows == [(7, 1, 1, "Q-1", "doc", 3, 5.0), (8, 1, None, "Q-2", "old agent", None, 6.0)]
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'print_jobs_old'").fetchone()
        conn.execute("INSERT INTO printers (id, name) VALUES (1, 'P')")
        conn.execute("INSERT INTO devices (id, name) VALUES (1, 'a'), (2, 'b')")
        conn.execute("INSERT INTO print_jobs (printer_id, device_id, external_job_id) VALUES (1, 2, 'Q-1')")
        cur = conn.execute("INSERT OR IGNORE INTO print_jobs (printer_id, device_id, external_job_id) VALUES (1, 1, 'Q-1')")
        assert cur.rowcount == 0

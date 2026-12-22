import importlib
import sqlite3
import sys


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
        assert conn.execute("SELECT role FROM users").fetchone()["role"] == "user"

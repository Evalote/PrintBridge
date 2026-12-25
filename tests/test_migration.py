import importlib
import sqlite3
import sys

import pytest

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
        assert tuple(conn.execute("SELECT building, floor FROM printers").fetchone()) == (None, None)
        assert tuple(conn.execute("SELECT code_expires_at, code_max_uses, code_uses FROM printers").fetchone()) == (None, None, 0)
        assert conn.execute("SELECT role FROM users").fetchone()["role"] == "user"


def test_accounts_from_0_1_0_keep_working_after_the_update(tmp_path, make_client):
    import bcrypt
    old = sqlite3.connect(tmp_path / "printbridge.db")
    old.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, name TEXT,
            picture TEXT, provider TEXT NOT NULL, provider_subject TEXT NOT NULL, password_hash TEXT,
            role TEXT NOT NULL DEFAULT 'user', org_domain TEXT, created_at REAL, last_login_at REAL,
            UNIQUE(provider, provider_subject));
        INSERT INTO users (id, email, name, provider, provider_subject, role)
            VALUES (9, 'g@example.com', 'G', 'google', 'sub', 'user');
    """)
    old.execute("""INSERT INTO users (id, email, name, provider, provider_subject, password_hash, role)
                   VALUES (4, 'ada@example.com', 'Ada', 'local', 'ada@example.com', ?, 'admin')""",
                (bcrypt.hashpw(b"password1", bcrypt.gensalt(4)).decode(),))
    old.commit(); old.close()

    c = make_client()
    c.main.db.init_db()  # idempotent
    # A desktop app from 0.1.0 sends "email".
    assert c.post("/auth/login/local", json={"email": "ada@example.com", "password": "password1"}).status_code == 200
    users = {u["id"]: u for u in c.get("/api/users").json()}
    assert users[4]["role"] == "admin" and users[9]["provider"] == "google" and users[4]["username"] is None

    # The admin can pick a username later, and add accounts without an email.
    assert c.patch("/api/users/4", json={"username": "Ada"}).json()["username"] == "ada"
    assert c.post("/auth/login/local", json={"username": "ADA", "password": "password1"}).status_code == 200
    for name in ("bob", "carol"):
        r = c.post("/api/users", json={"username": name, "password": "password1"})
        assert r.status_code == 200 and r.json()["email"] is None
    assert c.post("/api/users", json={"username": "bob", "password": "password1"}).status_code == 422
    with c.main.db.get_db() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE users SET username = 'bob' WHERE username = 'carol'")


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

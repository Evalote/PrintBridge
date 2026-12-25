"""
Shared fixtures. PrintBridge reads its config (data dir, add-ons) at
import time, so every test gets a *fresh* import of the app against a temp
data directory. That keeps tests isolated without changing app code.
"""
import importlib
import os
import socket
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

APP_MODULES = ["app.addons", "app.database", "app.auth", "app.driver_inspect", "app.driver_package", "app.https", "app.mailer",
               "app.print_test_page", "app.printer_alerts", "app.printer_search", "app.printer_status", "app.private_files", "app.rate_limit", "app.settings", "app.updates", "app.main"]


def _fresh_app(tmp_path, monkeypatch, env=None):
    monkeypatch.setenv("PRINTBRIDGE_DATA_DIR", str(tmp_path))
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID",
                "MICROSOFT_CLIENT_SECRET", "PRINTBRIDGE_ADDONS"):
        monkeypatch.delenv(key, raising=False)
    for key in [k for k in os.environ if k.startswith(("PRINTBRIDGE_SMTP_", "PRINTBRIDGE_HTTPS_", "PRINTBRIDGE_PUBLIC_URL"))]:
        monkeypatch.delenv(key)
    # Tests must not contact the made-up printer addresses they use.
    monkeypatch.setenv("PRINTBRIDGE_CHECK_SECONDS", "0")
    monkeypatch.setenv("SESSION_SECRET_KEY", "test-secret-not-for-production")
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    # Add-ons import the app's modules, so they have to be fresh too.
    addons = {name.split(".")[0] for name in os.environ.get("PRINTBRIDGE_ADDONS", "").split(",")}
    for name in [m for m in sys.modules if m.split(".")[0] in addons]:
        del sys.modules[name]
    # `from . import database` consults the package attribute before
    # sys.modules, so both must be cleared or tests leak into each other.
    pkg = sys.modules.get("app")
    for name in APP_MODULES:
        sys.modules.pop(name, None)
        if pkg is not None:
            pkg.__dict__.pop(name.split(".")[1], None)
    main = importlib.import_module("app.main")

    def no_internet():
        raise OSError("tests don't ask GitHub")
    monkeypatch.setattr(main.updates, "fetch_latest", no_internet)
    return main


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    """Factory: make_client(env={...}) -> TestClient (startup run, DB created)."""
    clients = []

    def factory(env=None):
        main = _fresh_app(tmp_path, monkeypatch, env)
        c = TestClient(main.app, base_url="http://testserver")
        c.__enter__()  # runs startup -> init_db
        clients.append(c)
        c.main = main
        return c

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    """Open-access server (no login method configured yet)."""
    return make_client()


@pytest.fixture
def secured(make_client):
    """Server with an admin and a regular user. Returns (admin_client, user_client_factory)."""
    admin = make_client()
    r = admin.post("/api/users", json={"email": "admin@example.com", "password": "adminpass1", "name": "Admin"})
    assert r.status_code == 200, r.text
    assert admin.post("/auth/login/local", json={"email": "admin@example.com", "password": "adminpass1"}).status_code == 200
    r = admin.post("/api/users", json={"email": "bob@example.com", "password": "bobpass123", "role": "user"})
    assert r.status_code == 200, r.text

    def user_client():
        c = TestClient(admin.main.app, base_url="http://testserver")
        assert c.post("/auth/login/local", json={"email": "bob@example.com", "password": "bobpass123"}).status_code == 200
        return c

    return admin, user_client


@pytest.fixture
def live_url(client):
    """The `client` app, also served on a real port for the browser and the agent."""
    import uvicorn
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    https = client.main.https
    https.available = True  # as in app/serve.py
    server = uvicorn.Server(uvicorn.Config(client.main.app, log_level="warning", http=https.Listener))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    server.should_exit = True
    thread.join(timeout=10)

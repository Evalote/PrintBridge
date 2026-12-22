"""Limits on guessing passwords and quick codes."""
from fastapi.testclient import TestClient

from app.rate_limit import FailureLimiter, client_key


def _login(client, email, password):
    return client.post("/auth/login/local", json={"email": email, "password": password})


def _from(client, host):
    """The same server, reached from another address."""
    return TestClient(client.main.app, base_url="http://testserver", client=(host, 50000))


def test_login_blocked_after_repeated_failures(secured):
    admin, _ = secured
    c = _from(admin, "10.0.0.5")
    for _ in range(10):
        assert _login(c, "bob@example.com", "wrong").status_code == 401
    r = _login(c, "BOB@example.com ", "bobpass123")  # right password, still blocked
    assert r.status_code == 429
    assert 0 < int(r.headers["retry-after"]) <= 301
    assert "Try again in" in r.json()["detail"]
    # Another account, and bob from another address, are unaffected.
    assert _login(c, "admin@example.com", "adminpass1").status_code == 200
    assert _login(_from(admin, "10.0.0.6"), "bob@example.com", "bobpass123").status_code == 200


def test_good_login_clears_earlier_typos(secured):
    admin, _ = secured
    c = _from(admin, "10.0.0.5")
    for _ in range(2):
        for _ in range(6):
            assert _login(c, "bob@example.com", "wrong").status_code == 401
        assert _login(c, "bob@example.com", "bobpass123").status_code == 200


def test_one_address_cannot_try_many_accounts(secured):
    admin, _ = secured
    c = _from(admin, "10.0.0.5")
    for i in range(50):
        assert _login(c, f"user{i}@example.com", "Password1").status_code == 401
        if i == 25:  # signing in to an account of one's own doesn't reset it
            assert _login(c, "bob@example.com", "bobpass123").status_code == 200
    assert _login(c, "another@example.com", "Password1").status_code == 429


def test_pairing_blocks_guessing_but_not_valid_codes(client):
    code = client.post("/api/printers", json={"name": "P"}).json()["quick_code"]
    pair = lambda c, value: c.post("/api/pair", json={"code": value, "device_name": "pc"}).status_code
    # A large rollout behind one address is fine.
    assert all(pair(client, code) == 200 for _ in range(60))
    assert all(pair(client, "BAD") == 404 for _ in range(30))
    assert pair(client, code) == 429
    assert pair(_from(client, "10.0.0.6"), code) == 200


def test_failures_expire():
    now = [0.0]
    limiter = FailureLimiter(limit=2, window=60, clock=lambda: now[0])
    assert limiter.start("a") == 0
    now[0] = 30
    assert limiter.start("a") == 0
    assert limiter.start("a") > 0
    now[0] = 61
    assert limiter.start("a") == 0
    now[0] = 500
    limiter.start("b")
    assert list(limiter._attempts) == ["b"]  # old entries don't pile up


def test_client_key_groups_ipv6_networks():
    assert client_key("2001:db8:1:2::1") == client_key("2001:db8:1:2:ffff::9")
    assert client_key("2001:db8:1:2::1") != client_key("2001:db8:1:3::1")
    assert client_key("::ffff:10.0.0.5") == client_key("10.0.0.5") == "10.0.0.5"
    assert client_key(None) == "unknown"

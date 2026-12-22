"""End-to-end SSO against a local fake OIDC provider (no real Google/Microsoft)."""
import httpx
import pytest

from fake_oidc import FakeOIDC


@pytest.fixture
def oidc():
    p = FakeOIDC().start()
    yield p
    p.stop()


@pytest.fixture
def sso_client(make_client, oidc):
    return make_client(env={
        "GOOGLE_CLIENT_ID": oidc.client_id, "GOOGLE_CLIENT_SECRET": oidc.client_secret,
        "_TEST_GOOGLE_DISCOVERY_URL": oidc.discovery_url,
    })


def _login(client, provider="google"):
    r = client.get(f"/auth/login/{provider}", follow_redirects=False)
    assert r.status_code in (302, 307), r.text
    # Hop to the fake provider over real HTTP (TestClient only talks to our app).
    r = httpx.get(r.headers["location"], follow_redirects=False)         # fake provider /authorize
    assert r.status_code in (302, 307), r.text
    return client.get(r.headers["location"], follow_redirects=False)     # our /auth/callback


def test_login_enforced_when_provider_configured(sso_client):
    assert sso_client.get("/api/printers").status_code == 401
    assert "google" in sso_client.get("/login").text.lower()


def test_unconfigured_provider_404(sso_client):
    assert sso_client.get("/auth/login/microsoft", follow_redirects=False).status_code == 404


def test_full_login_first_user_admin_second_user_regular(sso_client, oidc):
    r = _login(sso_client)
    assert r.headers["location"] == "/"
    assert sso_client.get("/api/printers").status_code == 200
    users = sso_client.get("/api/users").json()
    assert users[0]["email"] == "sso@example.com" and users[0]["role"] == "admin"

    from fastapi.testclient import TestClient
    oidc.next_identity = {"sub": "sub-2", "email": "second@example.com", "name": "Second"}
    other = TestClient(sso_client.main.app, base_url="http://testserver")
    _login(other)
    assert other.get("/api/printers").status_code == 200
    assert other.get("/api/users").status_code == 403   # regular user, not admin


def test_logout_clears_session(sso_client):
    _login(sso_client)
    sso_client.get("/auth/logout", follow_redirects=False)
    assert sso_client.get("/api/printers").status_code == 401


def test_forged_callback_redirects_to_login_not_500(sso_client):
    r = sso_client.get("/auth/callback/google?code=forged&state=forged", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"].startswith("/login?error=")


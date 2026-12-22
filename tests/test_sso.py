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



# ---------- Microsoft without a tenant ID ("common") ----------

TENANT = "11111111-2222-3333-4444-555555555555"
OTHER_TENANT = "99999999-2222-3333-4444-555555555555"


@pytest.fixture
def common_client(make_client, oidc):
    oidc.issuer_template = oidc.key_issuer = f"{oidc.base}/{{tenantid}}/v2.0"
    return make_client(env={
        "MICROSOFT_CLIENT_ID": oidc.client_id, "MICROSOFT_CLIENT_SECRET": oidc.client_secret,
        "_TEST_MICROSOFT_DISCOVERY_URL": oidc.discovery_url,
    })


def _from_tenant(oidc, **changes):
    oidc.next_identity = {"sub": "ms-1", "email": "ms@example.com", "name": "MS User", "tid": TENANT,
                          "iss": f"{oidc.base}/{TENANT}/v2.0", **changes}


def test_microsoft_common_accepts_the_persons_own_tenant(common_client, oidc):
    _from_tenant(oidc)
    assert _login(common_client, "microsoft").headers["location"] == "/"
    assert common_client.get("/api/users").json()[0]["email"] == "ms@example.com"


@pytest.mark.parametrize("changes", [
    {"tid": OTHER_TENANT},                          # issuer names another tenant
    {"tid": None},
    {"tid": "not-a-tenant-id"},
    {"iss": "https://evil.example/v2.0"},
    {"iss": "{template}"},                          # the template itself isn't an issuer
    {"aud": "some-other-app"},
])
def test_microsoft_common_rejects_a_mismatched_token(common_client, oidc, changes):
    if changes.get("iss") == "{template}":
        changes = {"iss": oidc.issuer_template, "tid": "{tenantid}"}
    _from_tenant(oidc, **changes)
    r = _login(common_client, "microsoft")
    assert r.headers["location"] == "/login?error=invalid_id_token"
    assert common_client.get("/api/printers").status_code == 401


def test_microsoft_common_rejects_a_key_for_another_tenant(common_client, oidc):
    oidc.key_issuer = f"{oidc.base}/{OTHER_TENANT}/v2.0"
    _from_tenant(oidc)
    assert _login(common_client, "microsoft").headers["location"] == "/login?error=invalid_id_token"


def test_fixed_issuer_is_still_checked(sso_client, oidc):
    oidc.next_identity = {**oidc.next_identity, "iss": "https://evil.example"}
    assert _login(sso_client).headers["location"] == "/login?error=invalid_id_token"


def test_blank_microsoft_tenant_id_means_common(make_client):
    c = make_client(env={"MICROSOFT_CLIENT_ID": "x", "MICROSOFT_CLIENT_SECRET": "y", "MICROSOFT_TENANT_ID": " "})
    assert "/common/v2.0/" in c.main.auth.oauth.create_client("microsoft")._server_metadata_url


# ---------- The email already belongs to another account ----------

@pytest.mark.parametrize("email", ["admin@example.com", "Admin@Example.com"])
def test_sso_never_takes_over_an_account_with_the_same_email(sso_client, oidc, email):
    sso_client.main.auth.create_local_user("admin@example.com", "Admin", "adminpass1")
    oidc.next_identity = {"sub": "stranger", "email": email, "email_verified": True, "name": "Stranger"}
    r = _login(sso_client)
    assert r.headers["location"] == "/login?error=email_already_used"
    assert "already uses this email" in sso_client.get(r.headers["location"]).text
    assert sso_client.get("/api/printers").status_code == 401

    # The local account is untouched and still works.
    assert sso_client.post("/auth/login/local", json={"email": "admin@example.com", "password": "adminpass1"}).status_code == 200
    users = sso_client.get("/api/users").json()
    assert [(u["provider"], u["name"], u["role"]) for u in users] == [("local", "Admin", "admin")]


def test_local_account_cant_reuse_an_sso_email_in_other_case(sso_client, oidc):
    oidc.next_identity = {"sub": "s", "email": "SSO@Example.com", "name": "S"}
    _login(sso_client)
    r = sso_client.post("/api/users", json={"email": "sso@example.com", "password": "longenough1"})
    assert r.status_code == 422 and "already exists" in r.json()["detail"]


def test_removing_the_sso_settings_does_not_open_the_console(make_client, oidc):
    """Regression: with only SSO accounts, everyone became an admin."""
    env = {"GOOGLE_CLIENT_ID": oidc.client_id, "GOOGLE_CLIENT_SECRET": oidc.client_secret,
           "_TEST_GOOGLE_DISCOVERY_URL": oidc.discovery_url}
    _login(make_client(env))
    without_sso = make_client()
    assert without_sso.get("/api/printers").status_code == 401
    assert without_sso.post("/api/printers", json={"name": "A"}).status_code == 401

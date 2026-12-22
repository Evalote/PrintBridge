"""
A tiny local OpenID Connect provider (discovery, JWKS, authorize, token) so
the SSO code path can be tested end to end with no Google/Microsoft account.
Uses the app's `_TEST_GOOGLE_DISCOVERY_URL` / `_TEST_MICROSOFT_DISCOVERY_URL`
hooks. Run in a background thread via `FakeOIDC().start()`.
"""
import socket
import threading
import time
import uuid
from urllib.parse import urlencode

import uvicorn
from authlib.jose import JsonWebKey, jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse


class FakeOIDC:
    def __init__(self, client_id="cid", client_secret="csecret"):
        self.client_id, self.client_secret = client_id, client_secret
        self.key = JsonWebKey.generate_key("RSA", 2048, is_private=True, options={"kid": "k1"})
        self.codes: dict[str, dict] = {}
        # Set to imitate Microsoft's "common" address: discovery publishes this
        # template as the issuer, and each signing key says who it may sign for.
        self.issuer_template = None
        self.key_issuer = None
        self.next_identity = {"sub": "sub-1", "email": "sso@example.com", "name": "SSO User"}
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.base = f"http://127.0.0.1:{self.port}"
        self.app = self._build()

    @property
    def discovery_url(self):
        return f"{self.base}/.well-known/openid-configuration"

    def _build(self):
        app = FastAPI()

        @app.get("/.well-known/openid-configuration")
        def discovery():
            return {"issuer": self.issuer_template or self.base, "authorization_endpoint": f"{self.base}/authorize",
                    "token_endpoint": f"{self.base}/token", "jwks_uri": f"{self.base}/jwks",
                    "response_types_supported": ["code"], "subject_types_supported": ["public"],
                    "id_token_signing_alg_values_supported": ["RS256"]}

        @app.get("/jwks")
        def jwks():
            key = self.key.as_dict(is_private=False)
            if self.key_issuer:
                key["issuer"] = self.key_issuer
            return {"keys": [key]}

        @app.get("/authorize")
        def authorize(redirect_uri: str, state: str, nonce: str = ""):
            code = uuid.uuid4().hex
            self.codes[code] = {"nonce": nonce, **self.next_identity}
            return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}")

        @app.post("/token")
        async def token(request: Request):
            form = await request.form()
            ident = self.codes.pop(form.get("code", ""), None)
            if not ident:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            now = int(time.time())
            claims = {"iss": self.base, "aud": self.client_id, "iat": now, "exp": now + 300, **ident}
            idt = jwt.encode({"alg": "RS256", "kid": "k1"}, claims, self.key).decode()
            return {"access_token": "at", "token_type": "Bearer", "id_token": idt, "expires_in": 300}

        return app

    def start(self):
        cfg = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error")
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("fake OIDC provider failed to start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=5)

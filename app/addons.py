"""
Optional add-ons: extra features that live outside this repository.

PRINTBRIDGE_ADDONS lists the Python modules to load, separated by commas. Each
has a register(app) function that adds its own routes to the FastAPI app. An
add-on that offers another way to sign in appends it to `sign_in_methods`; the
sign-in page, the console and the desktop app then show it.

A method with the id "x" has to handle GET /auth/login/x. For the desktop app it
also handles GET /auth/desktop/x and POST /auth/desktop-session (BrowserSignIn in
agent/desktop_client.py shows what they are sent). It keeps its
people in the `users` table with "x" as their provider, and signs them in with
auth.start_session.
"""

import importlib
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SignInMethod:
    id: str
    name: str     # on buttons: "Sign in with ..."
    product: str  # as the title of its page in the console
    icon: str     # a symbol in static/icons.svg


sign_in_methods: list[SignInMethod] = []


def load(app):
    """An add-on that can't be loaded stops the server: starting without it could
    leave people unable to sign in, with nothing to say why."""
    for name in os.environ.get("PRINTBRIDGE_ADDONS", "").replace(",", " ").split():
        try:
            addon = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name.split(".")[0] and e.name != name:
                raise  # the add-on is there, but something it needs isn't
            raise RuntimeError(f"PRINTBRIDGE_ADDONS lists '{name}', but it isn't installed here") from None
        addon.register(app)

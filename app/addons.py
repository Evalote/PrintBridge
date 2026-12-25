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

An add-on can also decide which printers belong to a person or a computer: it
sets `printer_assignments` to an object with the methods of PrinterAssignments.
The desktop app then offers people their printers, and computers add theirs by
themselves (agent/job_reports.py). Without one, nothing is assigned to anybody.

`console_scripts` lists addresses of scripts that the console loads for admins.
They can add to its tables and to its refresh; see ADDON_HTML in admin.html. An
add-on serves them itself, with main.require_admin.
"""

import importlib
import os
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SignInMethod:
    id: str
    name: str     # on buttons: "Sign in with ..."
    product: str  # as the title of its page in the console
    icon: str     # a symbol in static/icons.svg


class PrinterAssignments(Protocol):
    """Each method gets an open database connection. Printer ids that don't
    exist (any more) are ignored."""

    def for_user(self, conn, user_id: int) -> list[int]:
        """The printers that this person should be offered."""

    def for_device(self, conn, device_id: int) -> list[int]:
        """The printers that this computer should add now. Called every few
        minutes, so a printer has to be left out once device_result was called."""

    def device_result(self, conn, device_id: int, printer_id: int, ok: bool, message: str):
        """How adding one of them went. `message` is untrusted text."""


sign_in_methods: list[SignInMethod] = []
console_scripts: list[str] = []
printer_assignments: PrinterAssignments | None = None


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

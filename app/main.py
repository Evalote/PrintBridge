import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, FastAPI, HTTPException, UploadFile, File, Form, Query, Request, Depends
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import AliasChoices, BaseModel, Field

from . import __version__
from . import addons
from . import database as db
from . import driver_inspect
from . import driver_package
from . import driver_upload
from . import https
from . import printer_import
from . import printer_search
from . import printer_status
from . import auth
from . import mailer
from . import private_files
from . import rate_limit
from . import settings
from . import updates

BASE_DIR = Path(__file__).parent
logger = logging.getLogger("uvicorn.error")

app = FastAPI(title="PrintBridge (prototype)", version=__version__)

session_secret = private_files.session_key(db.DATA_DIR / "session_key")
# How long people stay signed in is a setting, checked in auth.get_session_user.
# The cookie only has to last longer than that: 400 days is the most browsers allow.
app.add_middleware(https.Sessions, secret_key=session_secret, max_age=400 * 24 * 3600)
app.add_middleware(https.AlwaysHttps)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals["app_version"] = __version__
# Added to the address of each static file, so that after an update browsers
# fetch the new styles instead of mixing old ones with the new page.
templates.env.globals["static_version"] = hashlib.sha256(
    b"".join(p.read_bytes() for p in sorted((BASE_DIR / "static").iterdir()) if p.is_file())
).hexdigest()[:10]
templates.env.globals["settings"] = settings

UPLOAD_DIR = db.DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)


# How many wrong guesses are allowed in 5 minutes. The per-address login limit
# is looser because an office can share one address, and it stops one machine
# from trying a common password against many accounts.
login_account_limiter = rate_limit.FailureLimiter(limit=10, window=300)
login_address_limiter = rate_limit.FailureLimiter(limit=50, window=300)
# Per account: whoever finds a computer left open must not guess its owner's password there.
password_change_limiter = rate_limit.FailureLimiter(limit=10, window=300)
pair_limiter = rate_limit.FailureLimiter(limit=30, window=300)
# Every request for a reset email counts, so nobody's mailbox can be flooded.
reset_address_limiter = rate_limit.FailureLimiter(limit=10, window=900)
reset_account_limiter = rate_limit.FailureLimiter(limit=3, window=900)

status_checker = printer_status.Checker()


def client_address(request: Request) -> str:
    return rate_limit.client_key(request.client.host if request.client else None)


def refuse_if_limited(wait: int):
    if wait:
        minutes = -(-wait // 60)
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
            headers={"Retry-After": str(wait)},
        )


@app.on_event("startup")
def on_startup():
    db.init_db()
    settings.start_setup_guide()
    describe_older_uploads()
    name_older_uploads()
    if auth.nobody_can_manage():
        logger.warning("No admin can sign in. Run 'python -m app.serve --set-admin <email>' to fix that; "
                       "see 'If no admin can sign in' in docs/SERVER.md.")
    status_checker.start()


@app.on_event("shutdown")
def on_shutdown():
    status_checker.stop()


def describe_older_uploads():
    """Fill in size, SHA-256 and Windows driver names for packages uploaded
    before those were recorded. Older versions let a second upload with the same
    filename overwrite the first, so only the newest row still matches the file."""
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT MAX(id) AS id, filename FROM drivers
               GROUP BY filename HAVING SUM(sha256 IS NOT NULL) = 0"""
        ).fetchall()
        for row in rows:
            path = UPLOAD_DIR / (row["filename"] or "")
            if path.is_file():
                conn.execute(
                    "UPDATE drivers SET size = ?, sha256 = ?, windows_models = ? WHERE id = ?",
                    (path.stat().st_size, driver_package.sha256_file(path),
                     json.dumps(driver_package.windows_models(path)), row["id"]),
                )


def name_older_uploads():
    """Drivers used to be called after their file, such as gdi.zip. Give those a
    name from the driver itself, once."""
    with db.get_db() as conn:
        for row in conn.execute("SELECT * FROM drivers WHERE original_name IS NULL").fetchall():
            name, vendor = row["name"], row["vendor"]
            models = json.loads(row["windows_models"] or "[]")
            path = UPLOAD_DIR / (row["filename"] or "")
            if models and path.is_file():
                found_vendor, name = driver_package.vendor_and_name(path, models)
                vendor = vendor or found_vendor
            conn.execute("UPDATE drivers SET name = ?, vendor = ?, original_name = ? WHERE id = ?",
                         (name, vendor, row["name"], row["id"]))
            conn.execute("UPDATE printers SET driver = ? WHERE driver_id = ?", (name, row["id"]))


def current_user(request: Request) -> dict | None:
    """The logged-in account as it is in the database right now. The session
    cookie only says who someone is — never trust the role stored in it, or a
    deleted or demoted admin keeps their rights until they log out."""
    session_user = request.session.get("user")
    if not session_user:
        return None
    return auth.get_session_user(session_user)


def require_login(request: Request) -> dict:
    """FastAPI dependency for protecting API routes. If no auth method is
    set up at all — no add-on for signing in, and no account created — access stays open (matches how this always worked, so a
    fresh install isn't locked out before anyone's set up a login method).
    Once there is either, this enforces a
    real session. Returns a normal 401 JSON response when unauthenticated —
    NOT a redirect, since a redirect here would hand fetch() calls an HTML
    login page where JSON was expected."""
    if not auth.any_auth_configured():
        return {"username": None, "email": None, "name": "Open access (no login configured)", "role": "admin"}
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not logged in")
    return user


def require_admin(request: Request) -> dict:
    """Like require_login, but also requires the 'admin' role — for routes
    that change data (printers, drivers, user management) rather than just
    reading it. Regular users can view everything but not modify anything."""
    user = require_login(request)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def hash_device_key(key: str) -> str:
    # Keys are long and random, so a plain SHA-256 is enough; the slow
    # hashing used for passwords only matters for guessable secrets.
    return hashlib.sha256(key.encode()).hexdigest()


def current_device(request: Request) -> dict | None:
    """The paired computer whose key came with this request, if any."""
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        return None
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT * FROM devices WHERE key_hash = ? AND revoked_at IS NULL",
            (hash_device_key(key.strip()),),
        ).fetchone()
        return dict(row) if row else None


def require_device(request: Request) -> dict:
    """FastAPI dependency for routes that only a paired agent may call."""
    device = current_device(request)
    if not device:
        raise HTTPException(
            status_code=401,
            detail="This computer's key is missing or no longer valid. Pair it again with a quick code.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return device


# ---------- Pydantic models ----------

# "label" is any label or receipt printer; the others are label printers whose
# language the agent has a driver for on Linux. Must match LABEL_KINDS in the agent.
PrinterKind = Literal["office", "zpl", "epl", "cpcl", "label"]


class PrinterCreate(BaseModel):
    name: str
    location: str = ""
    driver: str = ""
    printer_uri: str = ""
    kind: PrinterKind = "office"


class ImportedPrinter(PrinterCreate):
    building: str = Field("", max_length=100)
    floor: str = Field("", max_length=100)
    driver_id: int | None = None
    driver_model: str | None = None


class PrinterImport(BaseModel):
    printers: list[ImportedPrinter] = Field(max_length=printer_import.MAX_PRINTERS)


class PrinterSearch(BaseModel):
    networks: str = Field(max_length=500)


class PairRequest(BaseModel):
    code: str
    device_name: str
    os: str = "unknown"


class DriverUpdate(BaseModel):
    name: str = Field(max_length=200)
    vendor: str = Field("", max_length=200)
    version: str = Field("", max_length=100)


class PrinterDriverUpdate(BaseModel):
    driver_id: int | None = None
    # Which of the package's Windows driver names to use. Only needed when the
    # package declares more than one.
    driver_model: str | None = None


class PrinterUpdate(BaseModel):
    name: str | None = None
    location: str | None = None
    printer_uri: str | None = None
    kind: PrinterKind = "office"  # only used when it is sent


class CodeLimits(BaseModel):
    """Both are always sent, so that leaving one out can't remove a limit by accident."""
    expires_at: float | None = Field(ge=0, le=253402300800)  # up to the year 9999
    max_uses: int | None = Field(ge=1, le=100_000)


class PrintJobReport(BaseModel):
    printer_id: int
    external_job_id: str
    job_name: str = ""
    pages: int | None = None
    completed_at: float | None = None


class AssignedPrinterResult(BaseModel):
    ok: bool
    message: str = Field("", max_length=1000)


class LocalLoginRequest(BaseModel):
    # A username or an email. Desktop apps up to 0.1.0 call the field "email".
    username: str = Field(validation_alias=AliasChoices("username", "email"))
    password: str


class LocalUserCreate(BaseModel):
    username: str = ""
    email: str = ""
    name: str = ""
    password: str
    role: str = "user"


class LocalUserUpdate(BaseModel):
    username: str | None = None
    email: str | None = None
    name: str | None = None
    password: str | None = None


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


class PasswordResetRequest(BaseModel):
    username: str = Field(max_length=320)


class PasswordReset(BaseModel):
    token: str
    password: str


class EmailTest(BaseModel):
    to: str


class SettingsUpdate(BaseModel):
    """Only the settings that are sent are changed."""
    organization_name: str = Field("", max_length=100)
    public_url: str = Field("", max_length=300)
    alerts_enabled: bool = True
    alerts_to: Literal["admins", "addresses"] = "admins"
    alerts_addresses: str = Field("", max_length=5000)  # separated by commas or spaces
    alerts_minutes: int = Field(3, ge=1, le=1440)
    password_min_length: int = Field(8, ge=8, le=64)
    session_hours: int = 336
    time_zone: str = ""
    date_format: str = "ymd"
    update_check: bool = True
    setup_guide: bool = False


class MailSettings(BaseModel):
    host: str = Field(max_length=253)
    port: int | None = Field(None, ge=1, le=65535)
    security: Literal["starttls", "ssl", "none"] = "starttls"
    username: str = Field("", max_length=320)
    password: str = Field("", max_length=1000)
    sender: str = Field("", max_length=320)


class HttpsSettings(BaseModel):
    addresses: str = Field(max_length=5000)  # separated by commas or spaces
    # Make a new certificate if the one that computers trust can't cover these.
    replace: bool = False


class HttpsRequired(BaseModel):
    required: bool


class RoleUpdate(BaseModel):
    role: str


# ---------- API: printers ----------

def code_status(printer) -> str:
    if printer["code_expires_at"] is not None and printer["code_expires_at"] <= time.time():
        return "expired"
    if printer["code_max_uses"] is not None and printer["code_uses"] >= printer["code_max_uses"]:
        return "used_up"
    return "active"


@app.get("/api/printers")
def list_printers(_user: dict = Depends(require_login)):
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT p.*, d.name AS assigned_driver_name, d.version AS assigned_driver_version
               FROM printers p
               LEFT JOIN drivers d ON d.id = p.driver_id
               ORDER BY p.id"""
        ).fetchall()
        return [{**dict(r), "code_status": code_status(r)} for r in rows]


def queue_name(name: str) -> str:
    """The name a printer gets on a computer, ignoring case. Must follow
    sanitize_queue_name in the agent (a test checks this)."""
    return ("".join(c if c.isalnum() else "_" for c in name).strip("_") or "printer").casefold()


def check_printer_name(conn, name: str | None, printer_id: int | None = None):
    """Two printers with the same name on a computer would replace each other there."""
    if not (name or "").strip():
        raise HTTPException(status_code=422, detail="Printer name can't be empty")
    for other in conn.execute("SELECT id, name FROM printers"):
        if other["id"] != printer_id and queue_name(other["name"]) == queue_name(name):
            raise HTTPException(status_code=409, detail=(
                f"The name is too similar to the printer \"{other['name']}\". Computers couldn't tell them apart, "
                "so add something like the room or floor."))


def check_printer_address(address: str | None):
    """USB001 looks like a host name, so computers would add a printer that never prints."""
    if re.fullmatch(r"(usb|lpt|com|dot4_)\d+:?", (address or "").strip(), re.IGNORECASE):
        raise HTTPException(status_code=422, detail=(
            f"{address.strip()} is a port on one computer, not a network address. "
            "PrintBridge only manages network printers, not ones connected by USB."))


def add_printer(conn, payload: PrinterCreate) -> dict:
    check_printer_name(conn, payload.name)
    check_printer_address(payload.printer_uri)
    code = db.generate_code()
    cur = conn.execute(
        "INSERT INTO printers (name, location, driver, status, quick_code, printer_uri, kind, created_at) VALUES (?, ?, ?, 'unknown', ?, ?, ?, ?)",
        (payload.name, payload.location, payload.driver, code, payload.printer_uri, payload.kind, time.time()),
    )
    return {"id": cur.lastrowid, **payload.dict(), "status": "unknown", "quick_code": code}


@app.post("/api/printers")
def create_printer(payload: PrinterCreate, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        printer = add_printer(conn, payload)
    status_checker.check_soon()
    return printer


@app.get("/api/printers/import/template")
def import_template(_user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        drivers = [r["name"] for r in conn.execute("SELECT DISTINCT name FROM drivers ORDER BY name COLLATE NOCASE")]
    return Response(printer_import.template(drivers),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="printbridge-printers.xlsx"'})


@app.post("/api/printers/import/preview")
def preview_import(file: UploadFile = File(...), _user: dict = Depends(require_admin)):
    """Reads a spreadsheet and says what is in it. Adds nothing: the console
    sends the chosen printers to POST /api/printers/import."""
    try:
        found = printer_import.read(file.file)
    except printer_import.ImportRefused as e:
        raise HTTPException(status_code=422, detail=str(e))
    with db.get_db() as conn:
        printers = [dict(r) for r in conn.execute("SELECT name, printer_uri FROM printers ORDER BY id")]
        drivers = [describe_driver(r) for r in conn.execute("SELECT * FROM drivers ORDER BY id")]
    rows = printer_import.review(found["rows"], printers, drivers, queue_name)
    for row in rows:
        try:
            check_printer_address(row["printer_uri"])
        except HTTPException as e:
            row["problems"].append(e.detail)
    return {"printers": rows, "ignored": found["ignored"]}


@app.post("/api/printers/import")
def import_printers(payload: PrinterImport, _user: dict = Depends(require_admin)):
    """Adds the printers that it can. The answer has one result for each, in the
    same order: its id, or the reason why it wasn't added."""
    results = []
    with db.get_db() as conn:
        for printer in payload.printers:
            try:
                # Printers have one field for their location, so everything goes in there.
                floor = f"Floor {printer.floor}" if printer.floor.isdecimal() else printer.floor
                printer.location = ", ".join(filter(None, [printer.building, floor, printer.location]))
                driver = check_driver(conn, printer.driver_id, printer.driver_model)
                added = add_printer(conn, printer)
                assign_driver(conn, added["id"], driver, printer.driver_model)
                results.append({"id": added["id"], "error": None})
            except HTTPException as e:
                results.append({"id": None, "error": e.detail})
    status_checker.check_soon()
    return {"results": results}


@app.post("/api/printers/check")
def check_printers(_user: dict = Depends(require_admin)):
    """Checks every printer now, and answers when that is done."""
    printer_status.check_all()
    return {"checked": True}


@app.get("/api/printers/search")
def suggest_search(request: Request, _user: dict = Depends(require_admin)):
    """What to start the "Network to search" field with. All of these are only
    guesses that the admin sees first, so it doesn't matter that some can be forged."""
    with db.get_db() as conn:
        known = [r["printer_uri"] for r in conn.execute("SELECT printer_uri FROM printers ORDER BY id")]
    places = [printer_status.places_to_try(address.strip()) for address in known if address]
    return {"networks": printer_search.suggest_networks([
        request.url.hostname,
        urlsplit(mailer.public_url() or "").hostname,
        request.client.host if request.client else None,
        *(place[0] for place in places if place),
    ])}


@app.post("/api/printers/search")
def search_printers(payload: PrinterSearch, _user: dict = Depends(require_admin)):
    """Looks for printers on the network, and answers when that is done. Adds
    nothing: the console sends the chosen ones to POST /api/printers."""
    with db.get_db() as conn:
        known = [dict(r) for r in conn.execute("SELECT name, printer_uri FROM printers ORDER BY id")]
    try:
        result = printer_search.search(payload.networks, known)
    except printer_search.SearchError as e:
        raise HTTPException(status_code=422, detail=str(e))
    # Two printers of the same model need different names.
    taken = {queue_name(p["name"]) for p in known}
    for printer in result["printers"]:
        if not printer["added_as"]:
            if queue_name(printer["name"]) in taken:
                printer["name"] += f" ({printer['address']})"
            taken.add(queue_name(printer["name"]))
    return result


@app.patch("/api/printers/{printer_id}")
def update_printer(printer_id: int, payload: PrinterUpdate, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        existing = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Printer not found")

        updates = payload.dict(exclude_unset=True)
        if not updates:
            return dict(existing)

        # An unchanged name is fine, so older printers with similar names stay editable.
        if "name" in updates and updates["name"] != existing["name"]:
            check_printer_name(conn, updates["name"], printer_id)
        if "printer_uri" in updates:
            check_printer_address(updates["printer_uri"])

        address_changed = "printer_uri" in updates and updates["printer_uri"] != existing["printer_uri"]
        if address_changed:
            # What is known about the old address says nothing about the new one.
            updates |= {"status": "unknown", "status_detail": None, "checked_at": None,
                        "last_online_at": None, "offline_since": None, "offline_alerted_at": None}

        set_clause = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [printer_id]
        conn.execute(f"UPDATE printers SET {set_clause} WHERE id = ?", values)

        updated = dict(conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone())
    if address_changed:
        status_checker.check_soon()
    return updated


@app.delete("/api/printers/{printer_id}")
def delete_printer(printer_id: int, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        existing = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Printer not found")

        # Clean up rows in other tables that reference this printer via a
        # foreign key — device pairings and job history both go with it.
        # (Job history is treated as belonging to the printer, not surviving
        # independently, since a deleted printer's stats wouldn't mean much
        # attached to nothing.)
        conn.execute("DELETE FROM device_printers WHERE printer_id = ?", (printer_id,))
        conn.execute("DELETE FROM print_jobs WHERE printer_id = ?", (printer_id,))
        conn.execute("DELETE FROM printers WHERE id = ?", (printer_id,))
        return {"deleted": True, "id": printer_id}


@app.post("/api/printers/{printer_id}/regenerate-code")
def regenerate_code(printer_id: int, _user: dict = Depends(require_admin)):
    """The new code keeps the limits, but counts computers from 0. Only an end
    date that has passed is dropped, or the new code would never work."""
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")
        code = db.generate_code()
        conn.execute(
            """UPDATE printers SET quick_code = ?, code_uses = 0,
               code_expires_at = CASE WHEN code_expires_at > ? THEN code_expires_at END WHERE id = ?""",
            (code, time.time(), printer_id))
        return {"printer_id": printer_id, "quick_code": code}


@app.put("/api/printers/{printer_id}/code-limits")
def set_code_limits(printer_id: int, payload: CodeLimits, _user: dict = Depends(require_admin)):
    """An end date and a number of computers for the quick code. None is no limit."""
    with db.get_db() as conn:
        printer = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")
        # Keeping a date that has passed is fine while changing the other limit.
        if (payload.expires_at is not None and payload.expires_at != printer["code_expires_at"]
                and payload.expires_at <= time.time()):
            raise HTTPException(status_code=422, detail="The end date has already passed")
        # A new limit counts from now on, not the computers added while there was none.
        conn.execute(
            """UPDATE printers SET code_expires_at = ?, code_max_uses = ?,
               code_uses = CASE WHEN code_max_uses IS NULL THEN 0 ELSE code_uses END WHERE id = ?""",
            (payload.expires_at, payload.max_uses, printer_id))
        updated = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        return {**dict(updated), "code_status": code_status(updated)}


def check_driver(conn, driver_id: int | None, driver_model: str | None):
    """The driver with this id, or None if there is no id."""
    if driver_id is None:
        return None
    driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")
    if driver_model is not None and driver_model not in model_names(driver):
        raise HTTPException(status_code=422, detail="That driver package doesn't contain this Windows driver name")
    return driver


def assign_driver(conn, printer_id: int, driver, driver_model: str | None):
    # Keep the free-text `driver` label in sync so older parts of the
    # UI that just display a driver name still show something sane.
    conn.execute(
        "UPDATE printers SET driver_id = ?, driver = ?, driver_model = ? WHERE id = ?",
        (driver["id"], driver["name"], driver_model, printer_id) if driver else (None, "", None, printer_id),
    )


@app.post("/api/printers/{printer_id}/driver")
def set_printer_driver(printer_id: int, payload: PrinterDriverUpdate, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")
        driver = check_driver(conn, payload.driver_id, payload.driver_model)
        assign_driver(conn, printer_id, driver, payload.driver_model)
        updated = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        return dict(updated)


# ---------- API: drivers ----------

def models_of(driver) -> list[dict]:
    return json.loads(driver["windows_models"] or "[]")


def model_names(driver) -> list[str]:
    return list(dict.fromkeys(m["name"] for m in models_of(driver)))


def install_problem(driver) -> str | None:
    """Why the agent can't install this package, and what to do about it.
    Shown in the console and printed by the agent, so it has no capital or full stop."""
    if models_of(driver):
        return None if driver["sha256"] else "the server has no checksum for this package; upload it again"
    extension = Path(driver["filename"] or driver["name"]).suffix.lower()
    if extension in (".inf", ".exe", ".msi", ".7z", ".rar"):
        # Stored by an older version, before the server could open these.
        return "this file was stored as it is; delete it and upload the package again"
    return "this package has no Windows printer driver; it is only stored"


def describe_driver(driver) -> dict:
    return {**dict(driver), "windows_models": model_names(driver), "problem": install_problem(driver)}


def package_for_agent(conn, printer) -> dict | None:
    """What the agent needs to install the printer's assigned driver, or None if
    no driver is assigned. `problem` is set when the package can't be installed
    automatically; the agent then says why, and uses the standard driver for an office printer."""
    driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (printer["driver_id"],)).fetchone()
    if not driver:
        return None

    names = model_names(driver)
    model = printer["driver_model"] or (names[0] if len(names) == 1 else None)
    problem = install_problem(driver)
    if not problem and model not in names:
        problem = "the package contains several drivers and none is chosen; choose one on the Printers page"

    return {
        "id": driver["id"],
        "filename": driver["filename"] or driver["name"],
        "size": driver["size"],
        "sha256": driver["sha256"],
        "model": model,
        "targets": [{"arch": m["arch"], "inf": m["inf"]} for m in models_of(driver) if m["name"] == model],
        "problem": problem,
    }


def free_upload_path(filename: str) -> Path:
    """A path in the uploads folder that isn't taken, so that a new upload never
    replaces the file (and so the checksum) of an earlier driver."""
    path = UPLOAD_DIR / filename
    number = 2
    while path.exists():
        path = UPLOAD_DIR / f"{Path(filename).stem}-{number}{Path(filename).suffix}"
        number += 1
    return path


def extracted_folder(filename: str) -> Path:
    return UPLOAD_DIR / f"{Path(filename).stem}_extracted"


@app.get("/api/drivers")
def list_drivers(_user: dict = Depends(require_login)):
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM drivers ORDER BY id").fetchall()
        return [describe_driver(r) for r in rows]


@app.post("/api/drivers")
def upload_driver(
    file: list[UploadFile] = File(...),
    name: str = Form("", max_length=200),
    vendor: str = Form("", max_length=200),
    version: str = Form("", max_length=100),
    _user: dict = Depends(require_admin),
):
    """Takes one package, or all files of a driver folder. Name, vendor and
    version are read from the driver when they are left blank."""
    UPLOAD_DIR.mkdir(exist_ok=True)
    # Prepared in a folder of its own, so a refused upload leaves nothing behind.
    with tempfile.TemporaryDirectory(dir=UPLOAD_DIR, prefix=".new-") as temp:
        try:
            prepared = driver_upload.prepare([(f.filename or "", f.file) for f in file], Path(temp))
        except driver_upload.UploadRefused as e:
            raise HTTPException(status_code=422, detail=str(e))
        dest = free_upload_path(prepared.name)
        prepared.rename(dest)
    original_name = dest.name if len(file) > 1 else Path(file[0].filename.replace("\\", "/")).name

    extracted_filename = None
    inspect_path = dest
    if dest.name.lower().endswith(".zip"):
        extract_dir = extracted_folder(dest.name)
        found = driver_inspect.find_driver_in_archive(dest, extract_dir)
        if found:
            extracted_filename = found.relative_to(UPLOAD_DIR).as_posix()
            inspect_path = found

    # A Windows driver package often carries helper programs too. What gets
    # installed is the .inf, so show that file and its version.
    models = driver_package.windows_models(dest)
    found_vendor = found_name = ""
    inf_version = None
    if models:
        found_vendor, found_name = driver_package.vendor_and_name(dest, models)
        inf_path = extract_dir / models[0]["inf"]
        if inf_path.is_file():
            extracted_filename = inf_path.relative_to(UPLOAD_DIR).as_posix()
            inspect_path = inf_path
            inf_version = driver_package.inf_version(inf_path)

    detection_method = "manual"
    if version.strip():
        # User supplied a version explicitly — trust it, skip detection.
        final_version = version.strip()
    elif inf_version:
        final_version, detection_method = inf_version, "inf_driver_version"
    else:
        detected = driver_inspect.detect_version(inspect_path, inspect_path.name)
        final_version = detected["version"] or ""
        detection_method = detected["method"]

    row = {
        "name": name.strip() or found_name or original_name,
        "vendor": vendor.strip() or found_vendor,
        "version": final_version,
        "filename": dest.name,
        "original_name": original_name,
        "detection_method": detection_method,
        "extracted_filename": extracted_filename,
        "size": dest.stat().st_size,
        "sha256": driver_package.sha256_file(dest),
        "windows_models": json.dumps(models),
        "created_at": time.time(),
    }
    with db.get_db() as conn:
        driver_id = conn.execute(
            f"INSERT INTO drivers ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values())).lastrowid
        driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
        return describe_driver(driver)


@app.patch("/api/drivers/{driver_id}")
def update_driver(driver_id: int, payload: DriverUpdate, _user: dict = Depends(require_admin)):
    """Changes what the console calls a driver. The package itself, and the
    driver name that Windows uses, stay the same."""
    name, vendor, version = payload.name.strip(), payload.vendor.strip(), payload.version.strip()
    if not name:
        raise HTTPException(status_code=422, detail="The name can't be empty")
    with db.get_db() as conn:
        driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
        if not driver:
            raise HTTPException(status_code=404, detail="Driver not found")
        method = driver["detection_method"] if version == (driver["version"] or "") else "manual"
        conn.execute("UPDATE drivers SET name = ?, vendor = ?, version = ?, detection_method = ? WHERE id = ?",
                     (name, vendor, version, method, driver_id))
        conn.execute("UPDATE printers SET driver = ? WHERE driver_id = ?", (name, driver_id))
        return describe_driver(conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone())


@app.delete("/api/drivers/{driver_id}")
def delete_driver(driver_id: int, _user: dict = Depends(require_admin)):
    """Removes an uploaded driver and its files. Printers that used it go back to
    having no driver assigned; computers that already installed it keep it."""
    with db.get_db() as conn:
        driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
        if not driver:
            raise HTTPException(status_code=404, detail="Driver not found")
        unassigned = conn.execute(
            "UPDATE printers SET driver_id = NULL, driver = '', driver_model = NULL WHERE driver_id = ?",
            (driver_id,)).rowcount
        conn.execute("DELETE FROM drivers WHERE id = ?", (driver_id,))
        filename = driver["filename"]
        # Older versions could let two drivers share one file; keep it for the other.
        others = {r["filename"] for r in conn.execute("SELECT filename FROM drivers WHERE filename IS NOT NULL")}
        if filename and filename not in others:
            try:
                (UPLOAD_DIR / filename).unlink(missing_ok=True)
            except OSError:
                # Windows doesn't delete a file that is being downloaded. Raising
                # also undoes the database changes above.
                raise HTTPException(status_code=409, detail="The file is in use right now; try again in a moment")
            folder = extracted_folder(filename)
            if filename.lower().endswith(".zip") and folder not in {extracted_folder(o) for o in others}:
                shutil.rmtree(folder, ignore_errors=True)
        return {"deleted": True, "id": driver_id, "printers_unassigned": unassigned}


# ---------- API: pairing ----------
# Each printer has one code (set at creation, visible in the admin console).
# Any number of computers can use it, for as long as it exists, unless an admin
# sets an end date or a number of computers for it.

@app.post("/api/pair")
def pair_device(payload: PairRequest, request: Request):
    address = client_address(request)
    refuse_if_limited(pair_limiter.start(address))
    device = current_device(request)
    with db.get_db() as conn:
        printer = conn.execute(
            "SELECT * FROM printers WHERE quick_code = ?", (payload.code.strip().upper(),)
        ).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Invalid code")
        pair_limiter.succeeded(address)  # also when refused below: it wasn't a guess

        if code_status(printer) == "expired":
            raise HTTPException(status_code=410, detail="This quick code has expired. Ask your administrator for a new one.")
        # A computer that already has this printer can add it again, for example
        # because installing it failed. That doesn't count as another computer.
        has_printer = device and conn.execute(
            "SELECT 1 FROM device_printers WHERE device_id = ? AND printer_id = ?", (device["id"], printer["id"])
        ).fetchone()
        # Counting and checking in one statement, so that two computers at the
        # same moment can't both be the last one.
        if not has_printer and not conn.execute(
            """UPDATE printers SET code_uses = code_uses + 1
               WHERE id = ? AND (code_max_uses IS NULL OR code_uses < code_max_uses)""", (printer["id"],)
        ).rowcount:
            raise HTTPException(status_code=410, detail=(
                "This quick code has reached its maximum number of computers. Ask your administrator for a new one."))

        # A computer that already has a valid key keeps its entry and just gets
        # another printer. Anything else is a new computer with a new key,
        # which is returned this once and stored only as a hash.
        device_key = None
        if device:
            device_id = device["id"]
            conn.execute(
                "UPDATE devices SET name = ?, os = ? WHERE id = ?",
                (payload.device_name, payload.os, device_id),
            )
        else:
            device_key = secrets.token_urlsafe(32)
            cur = conn.execute(
                "INSERT INTO devices (name, os, paired_at, key_hash) VALUES (?, ?, ?, ?)",
                (payload.device_name, payload.os, time.time(), hash_device_key(device_key)),
            )
            device_id = cur.lastrowid

        conn.execute(
            "INSERT OR IGNORE INTO device_printers (device_id, printer_id) VALUES (?, ?)",
            (device_id, printer["id"]),
        )

        return {
            "device_id": device_id,
            "device_key": device_key,
            "printers": [{**dict(printer), "driver_package": package_for_agent(conn, printer)}],
        }


# A computer can only download drivers assigned to printers it is paired with.
@app.get("/api/agent/drivers/{driver_id}")
def download_driver(driver_id: int, device: dict = Depends(require_device)):
    with db.get_db() as conn:
        driver = conn.execute(
            """SELECT d.* FROM drivers d
               JOIN printers p ON p.driver_id = d.id
               JOIN device_printers dp ON dp.printer_id = p.id
               WHERE d.id = ? AND dp.device_id = ?""",
            (driver_id, device["id"]),
        ).fetchone()
    path = UPLOAD_DIR / driver["filename"] if driver else None
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="No such driver for this computer")
    return FileResponse(path, media_type="application/octet-stream")


# The desktop app uses this to match Windows' print log with printers here.
@app.get("/api/agent/printers")
def paired_printers(device: dict = Depends(require_device)):
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT p.id, p.name FROM printers p
               JOIN device_printers dp ON dp.printer_id = p.id
               WHERE dp.device_id = ? ORDER BY p.id""",
            (device["id"],),
        ).fetchall()
        return [dict(r) for r in rows]


# ---------- API: assigned printers ----------
# Which printers belong to whom is up to an add-on (see addons.py). These routes
# are always here, so that the desktop app and the agent get an answer from
# every server.

@app.get("/api/client/assigned")
def printers_for_me(user: dict = Depends(require_login)):
    """The ids of the printers that the desktop app offers this person. They only
    save typing a quick code: other printers can still be added with theirs."""
    if not addons.printer_assignments or "id" not in user:
        return {"printers": []}
    with db.get_db() as conn:
        return {"printers": addons.printer_assignments.for_user(conn, user["id"])}


@app.post("/api/agent/assigned")
def printers_for_this_computer(device: dict = Depends(require_device)):
    """What this computer should add now, in the same form as /api/pair. POST,
    because it also pairs the computer with those printers, so that it can
    download their drivers and report their jobs."""
    # Without accounts everyone on the network is an admin, and nobody there
    # should be able to install things on computers.
    if not addons.printer_assignments or not auth.any_auth_configured():
        return {"printers": []}
    printers = []
    with db.get_db() as conn:
        for printer_id in addons.printer_assignments.for_device(conn, device["id"]):
            printer = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
            if printer:
                conn.execute("INSERT OR IGNORE INTO device_printers (device_id, printer_id) VALUES (?, ?)",
                             (device["id"], printer_id))
                printers.append({**dict(printer), "driver_package": package_for_agent(conn, printer)})
    return {"printers": printers}


@app.post("/api/agent/assigned/{printer_id}")
def assigned_printer_result(printer_id: int, payload: AssignedPrinterResult, device: dict = Depends(require_device)):
    if addons.printer_assignments:
        with db.get_db() as conn:
            addons.printer_assignments.device_result(conn, device["id"], printer_id, payload.ok, payload.message)
    return {"received": True}


# ---------- API: print jobs ----------
# The server has no visibility into printing unless something tells it —
# jobs go straight from a device's OS to the printer once installed. This
# endpoint exists for the agent to report job completions it finds in the
# local print queue's history, after the fact.

@app.post("/api/print-jobs")
def report_print_job(payload: PrintJobReport, device: dict = Depends(require_device)):
    with db.get_db() as conn:
        paired = conn.execute(
            "SELECT 1 FROM device_printers WHERE device_id = ? AND printer_id = ?",
            (device["id"], payload.printer_id),
        ).fetchone()
        if not paired:
            raise HTTPException(status_code=403, detail="This computer isn't paired with that printer")

        completed_at = payload.completed_at if payload.completed_at is not None else time.time()

        # A computer that was paired again is a new device to us, but it still
        # re-sends its old job history. Same name, job number and finish time
        # means the same job, so don't count it a second time.
        if payload.completed_at is not None and conn.execute(
            """SELECT 1 FROM print_jobs j JOIN devices d ON d.id = j.device_id
               WHERE j.printer_id = ? AND j.external_job_id = ? AND j.completed_at = ?
                 AND j.device_id != ? AND d.name = ?""",
            (payload.printer_id, payload.external_job_id, payload.completed_at,
             device["id"], device["name"]),
        ).fetchone():
            return {"recorded": False, "already_existed": True}

        # INSERT OR IGNORE + the UNIQUE(printer_id, device_id, external_job_id)
        # constraint makes this safe to call repeatedly with the same job — the
        # agent doesn't have to perfectly track what it already reported. The
        # device is part of it because each computer numbers its own jobs.
        cur = conn.execute(
            """INSERT OR IGNORE INTO print_jobs
               (printer_id, device_id, external_job_id, job_name, pages, completed_at, reported_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (payload.printer_id, device["id"], payload.external_job_id,
             payload.job_name, payload.pages, completed_at, time.time()),
        )
        return {"recorded": cur.rowcount > 0, "already_existed": cur.rowcount == 0}


@app.get("/api/print-jobs")
def list_print_jobs(limit: int = 50, _user: dict = Depends(require_login)):
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT j.*, p.name AS printer_name, d.name AS device_name
               FROM print_jobs j
               LEFT JOIN printers p ON p.id = j.printer_id
               LEFT JOIN devices d ON d.id = j.device_id
               ORDER BY j.completed_at DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


@app.get("/api/print-jobs/history")
def print_jobs_history(days: int = Query(30, ge=1, le=366), _user: dict = Depends(require_login)):
    """How many jobs finished in each quarter of an hour. The browser adds
    these up into hours or days, because only it knows the viewer's time zone."""
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT CAST(completed_at / 900 AS INTEGER) * 900 AS start, COUNT(*) AS jobs
               FROM print_jobs WHERE completed_at >= ?
               GROUP BY start ORDER BY start""",
            (time.time() - days * 86400,),
        ).fetchall()
        return [dict(r) for r in rows]


@app.get("/api/print-jobs/summary")
def print_jobs_summary(_user: dict = Depends(require_login)):
    with db.get_db() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM print_jobs").fetchone()["c"]
        by_printer = conn.execute(
            """SELECT p.id AS printer_id, p.name AS printer_name, COUNT(j.id) AS job_count
               FROM printers p
               LEFT JOIN print_jobs j ON j.printer_id = p.id
               GROUP BY p.id
               ORDER BY job_count DESC, p.name ASC"""
        ).fetchall()
        return {"total": total, "by_printer": [dict(r) for r in by_printer]}


# ---------- API: devices ----------

@app.get("/api/devices")
def list_devices(_user: dict = Depends(require_login)):
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM devices ORDER BY id").fetchall()
        result = []
        for r in rows:
            printers = conn.execute(
                """SELECT p.* FROM printers p
                   JOIN device_printers dp ON dp.printer_id = p.id
                   WHERE dp.device_id = ?""",
                (r["id"],),
            ).fetchall()
            device = dict(r)
            has_key = device.pop("key_hash") is not None
            if device["revoked_at"] is not None:
                device["status"] = "revoked"
            else:
                # No key: paired before keys existed, so it has to pair again.
                device["status"] = "active" if has_key else "needs_pairing"
            result.append({**device, "printers": [dict(p) for p in printers]})
        return result


@app.post("/api/devices/{device_id}/revoke")
def revoke_device(device_id: int, _user: dict = Depends(require_admin)):
    """Stop accepting this computer's key. Printers already installed on it
    keep working, because jobs go straight from the computer to the printer."""
    with db.get_db() as conn:
        if not conn.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Device not found")
        conn.execute(
            "UPDATE devices SET key_hash = NULL, revoked_at = COALESCE(revoked_at, ?) WHERE id = ?",
            (time.time(), device_id),
        )
        return {"revoked": True, "id": device_id}


# ---------- Pages ----------

def network_address() -> str:
    """This computer's address on its network, for people who open the console on
    the server itself: 127.0.0.1 is no use on another computer. Empty if unknown,
    or in a container, which only knows its own internal address."""
    address = None if printer_search.in_container() else printer_search.own_address()
    return "" if not address or address.startswith(("127.", "0.")) else address


@app.get("/", response_class=HTMLResponse)
def admin_page(request: Request):
    user = current_user(request)
    if auth.any_auth_configured() and not user:
        return RedirectResponse(url="/login")
    # If we got here without redirecting, either nothing's configured yet
    # (treat as admin — matches the open-access behavior everywhere else)
    # or there's a real logged-in user whose role we use as-is.
    effective_role = user["role"] if user else "admin"
    if user:
        # Sends the cookie again, so it doesn't run out for people who are never signed out.
        request.session["user"] = request.session["user"]
    return templates.TemplateResponse(request, "admin.html", {
        "user": user,
        "user_role": effective_role,
        "sign_in_methods": addons.sign_in_methods,
        "console_scripts": addons.console_scripts if effective_role == "admin" else [],
        "system_settings": current_settings() if effective_role == "admin" else None,
        "setup_guide": effective_role == "admin" and settings.get("setup_guide"),
        "network_address": network_address(),
    })


@app.get("/device", response_class=HTMLResponse)
def device_page(request: Request):
    return templates.TemplateResponse(request, "device.html")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str | None = None):
    if current_user(request):
        return RedirectResponse(url="/")
    return templates.TemplateResponse(request, "login.html", {
        "sign_in_methods": addons.sign_in_methods,
        "nobody_can_manage": auth.nobody_can_manage(),
        "can_reset_password": mailer.can_send_links(),
        "error": error,
    })


@app.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse(request, "forgot_password.html", {"can_reset_password": mailer.can_send_links()})


@app.get("/reset-password", response_class=HTMLResponse)
def reset_password_page(request: Request):
    return templates.TemplateResponse(request, "reset_password.html")


@app.get("/auth/logout")
def auth_logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login")


@app.post("/auth/login/local")
def auth_login_local(payload: LocalLoginRequest, request: Request):
    address = client_address(request)
    # Counted per account *and* address, so someone guessing from elsewhere
    # can't lock the real owner out. Real emails fit in 320 characters.
    account = (address, payload.username.strip().lower()[:320])
    refuse_if_limited(login_address_limiter.start(address))
    refuse_if_limited(login_account_limiter.start(account))

    user = auth.verify_local_login(payload.username, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    login_address_limiter.succeeded(address)
    login_account_limiter.succeeded(account, forget_failures=True)

    auth.start_session(request, user)
    return {"success": True}


def send_reset_email(login: str):
    started = auth.start_password_reset(login)
    if not started:
        return
    user, token = started
    # After "#", so that the token doesn't end up in the logs of a server or proxy.
    link = f"{mailer.public_url()}/reset-password#{token}"
    try:
        mailer.send([user["email"]], "Reset your PrintBridge password", mailer.Email(
            heading="Reset your password",
            text=(f"Someone asked for a new password for your PrintBridge account ({user['username'] or user['email']}). "
                  "To choose one, press the button below."),
            button=("Reset password", link),
            note="The link works once, for one hour. If this wasn't you, ignore this email: your password stays the same.",
            show_link=True))
    except mailer.MailError as e:
        logger.warning("Couldn't send a password reset email: %s", e)


@app.post("/auth/password-reset/request")
def request_password_reset(payload: PasswordResetRequest, request: Request, tasks: BackgroundTasks):
    """Always gives the same answer, and does the work after answering, so it
    doesn't show which accounts exist."""
    if not mailer.can_send_links():
        raise HTTPException(status_code=409, detail="This server can't send email. Ask an admin for a new password.")
    refuse_if_limited(reset_address_limiter.start(client_address(request)))
    refuse_if_limited(reset_account_limiter.start(payload.username.strip().lower()))
    tasks.add_task(send_reset_email, payload.username)
    return {"success": True}


@app.post("/auth/password-reset")
def reset_password(payload: PasswordReset, request: Request):
    address = client_address(request)
    refuse_if_limited(login_address_limiter.start(address))
    try:
        done = auth.finish_password_reset(payload.token, payload.password)
    except ValueError as e:
        login_address_limiter.succeeded(address)  # the link was good, the password wasn't
        raise HTTPException(status_code=422, detail=str(e))
    if not done:
        raise HTTPException(status_code=400, detail="This link has expired or was already used. Ask for a new one.")
    login_address_limiter.succeeded(address)
    return {"success": True}


# ---------- API: desktop app ----------

@app.get("/api/client/info")
def client_info():
    """What the desktop app needs before anyone has signed in: that this is a
    PrintBridge server, and which ways to sign in to offer."""
    return {
        "app": "PrintBridge",
        "version": __version__,
        "login_required": auth.any_auth_configured(),
        "providers": auth.configured_providers(),
        "password_reset": mailer.can_send_links(),
        # Programs that reached us without encryption switch to it when they can.
        "https": https.is_on(),
        "certificate": https.client_certificate(),
    }


@app.get("/api/client/me")
def client_me(user: dict = Depends(require_login)):
    return {"name": user["name"], "username": user["username"], "email": user["email"]}


# ---------- API: your own account ----------

@app.post("/api/account/password")
def change_own_password(payload: PasswordChange, request: Request, user: dict = Depends(require_login)):
    if "id" not in user:
        raise HTTPException(status_code=409, detail="This server has no accounts yet")
    refuse_if_limited(password_change_limiter.start(user["id"]))
    try:
        updated = auth.change_own_password(user["id"], payload.current_password, payload.new_password)
    except auth.WrongPassword as e:
        # Not 401 or 403: the console takes those to mean that the session ended.
        raise HTTPException(status_code=422, detail=str(e))
    except (LookupError, ValueError) as e:
        password_change_limiter.succeeded(user["id"])  # nothing was guessed
        raise HTTPException(status_code=422, detail=str(e))
    password_change_limiter.succeeded(user["id"], forget_failures=True)
    auth.start_session(request, updated)  # a new password signs out the others, not this browser
    return {"success": True}


# ---------- API: users ----------

@app.get("/api/users")
def list_users(_user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY last_login_at DESC").fetchall()
        return [auth.public_user(row) for row in rows]


@app.post("/api/users")
def create_user(payload: LocalUserCreate, _user: dict = Depends(require_admin)):
    # require_admin already handles the "open until something's configured"
    # bootstrap case — before any auth method exists, this creates the
    # first admin account freely (and forces role=admin regardless of what
    # was requested); afterward, only an existing admin can create more
    # accounts, and can choose their role.
    try:
        user = auth.create_local_user(payload.email, payload.name, payload.password, payload.role, payload.username)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return auth.public_user(user)


@app.patch("/api/users/{user_id}")
def update_user(user_id: int, payload: LocalUserUpdate, request: Request, admin: dict = Depends(require_admin)):
    try:
        user = auth.update_local_user(user_id, payload.model_dump(exclude_unset=True))
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if payload.password and admin.get("id") == user_id:
        auth.start_session(request, user)  # a new password signs out the others, not this browser
    return auth.public_user(user)


@app.delete("/api/users/{user_id}")
def delete_user(user_id: int, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="User not found")

        try:
            auth.check_admin_remains(conn, existing)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return {"deleted": True, "id": user_id}


@app.post("/api/users/{user_id}/role")
def update_user_role(user_id: int, payload: RoleUpdate, _user: dict = Depends(require_admin)):
    try:
        user = auth.set_user_role(user_id, payload.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return auth.public_user(user)


# ---------- API: system settings ----------

def require_settings_admin(admin: dict = Depends(require_admin)) -> dict:
    """While there are no accounts, anyone who can reach the server is an admin.
    They could leave a wrong server address behind that later sends password
    reset links to them, so settings wait for the first account."""
    if not auth.any_auth_configured():
        raise HTTPException(status_code=409, detail="Create an account on the Users page first. "
                                                    "Until then, anyone could change these settings.")
    return admin


def current_settings() -> dict:
    return {**settings.load(), "mail": mailer.public_config(),
            "public_url_from_environment": bool(os.environ.get("PRINTBRIDGE_PUBLIC_URL", "").strip()),
            "public_url": mailer.public_url() or "",
            "automatic_checks": status_checker.interval > 0,
            "https": https.status()}


@app.get("/api/settings")
def get_settings(_user: dict = Depends(require_admin)):
    return current_settings()


@app.patch("/api/settings")
def update_settings(payload: SettingsUpdate, _user: dict = Depends(require_settings_admin)):
    changes = payload.model_dump(exclude_unset=True)
    try:
        if "organization_name" in changes:
            changes["organization_name"] = " ".join(changes["organization_name"].split())
        if changes.get("public_url"):
            changes["public_url"] = mailer.web_address(changes["public_url"])
            if not changes["public_url"]:
                raise ValueError("Enter an address that starts with http:// or https://")
        if "alerts_addresses" in changes:
            addresses = [auth.clean_email(a) for a in re.split(r"[\s,;]+", changes["alerts_addresses"]) if a]
            changes["alerts_addresses"] = list(dict.fromkeys(addresses))
            if len(addresses) > 20:
                raise ValueError("Enter at most 20 email addresses")
        new = {**settings.load(), **changes}
        if new["alerts_to"] == "addresses" and not new["alerts_addresses"]:
            raise ValueError("Enter at least one email address")
        if new["session_hours"] not in settings.SESSION_HOURS:
            raise ValueError("Select a sign-out time from the list")
        if new["time_zone"] and new["time_zone"] not in settings.time_zones():
            raise ValueError("Select a time zone from the list")
        if new["date_format"] not in settings.DATE_FORMATS:
            raise ValueError("Select a date format from the list")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    settings.save(changes)
    return current_settings()


@app.put("/api/settings/mail")
def update_mail_settings(payload: MailSettings, _user: dict = Depends(require_settings_admin)):
    try:
        username = payload.username.strip()
        sender = auth.clean_email(payload.sender or (username if "@" in username else ""))
        if not sender:
            raise ValueError("Enter the address that emails are sent from")
        mailer.save_config(payload.host, payload.port, payload.security, username, payload.password, sender)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    printer_status.printer_alerts.retry_now()
    return current_settings()


@app.delete("/api/settings/mail")
def remove_mail_settings(_user: dict = Depends(require_settings_admin)):
    mailer.remove_config()
    return current_settings()


@app.put("/api/settings/logo")
def upload_logo(file: UploadFile = File(...), _user: dict = Depends(require_settings_admin)):
    # The console turns any picture into a small PNG first. Other kinds stay out:
    # an SVG can contain scripts, and this one is shown to people who aren't signed in.
    data = file.file.read(1_000_001)
    if len(data) > 1_000_000:
        raise HTTPException(status_code=413, detail="The logo is larger than 1 MB")
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(status_code=422, detail="The logo must be a PNG image")
    settings.save_logo(data)
    return current_settings()


@app.delete("/api/settings/logo")
def remove_logo(_user: dict = Depends(require_settings_admin)):
    settings.save_logo(None)
    return current_settings()


@app.put("/api/settings/https")
def turn_on_https(payload: HttpsSettings, _user: dict = Depends(require_settings_admin)):
    """There is no way to turn it off, because programs that use HTTPS would lose
    this server. Nobody is made to use it either: see require_https."""
    if not https.available:
        raise HTTPException(status_code=409, detail="This server was started in a way that doesn't support HTTPS. "
                                                    "Start it with: python -m app.serve")
    if https.set_by_environment():
        raise HTTPException(status_code=409, detail="The certificate is managed on the server with environment variables")
    try:
        https.turn_on(https.clean_addresses(payload.addresses), payload.replace)
    except https.NeedsNewCertificate as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return current_settings()


@app.put("/api/settings/https/required")
def require_https(payload: HttpsRequired, request: Request, _user: dict = Depends(require_settings_admin)):
    """Whether browsers are sent on to HTTPS. Only from a page that was itself
    opened that way, which proves that it works on this network."""
    if payload.required and (request.url.scheme != "https" or not https.is_on()):
        raise HTTPException(status_code=409, detail="Open the console through its https:// address first, to make sure that it works.")
    port = (request.url.port or 443) if payload.required else None
    changes = {"https_port": port}
    address = urlsplit(settings.get("public_url"))
    if port and address.scheme == "http" and address.hostname == request.url.hostname:
        changes["public_url"] = f"https://{request.url.netloc}"  # links in emails
    settings.save(changes)
    return current_settings()


@app.get("/certificate.crt")
def download_certificate():
    """Public: computers need it before they can use HTTPS, and it holds no secret."""
    certificate = https.client_certificate()
    if not certificate:
        raise HTTPException(status_code=404, detail="This server has no certificate of its own")
    return Response(certificate, media_type="application/x-x509-ca-cert", headers={
        "Content-Disposition": 'attachment; filename="printbridge.crt"', "Cache-Control": "no-store"})


@app.get("/branding/logo.png")
def show_logo():
    """Public, because the sign-in page shows it."""
    logo = settings.logo()
    if not logo:
        raise HTTPException(status_code=404, detail="No logo")
    return Response(logo, media_type="image/png", headers={
        "X-Content-Type-Options": "nosniff", "Cache-Control": "public, max-age=86400"})


@app.get("/api/updates")
def check_for_updates(_user: dict = Depends(require_admin)):
    return updates.status()


# ---------- API: outgoing email ----------

@app.post("/api/email/test")
def send_test_email(payload: EmailTest, _user: dict = Depends(require_admin)):
    address = mailer.public_url()
    try:
        mailer.send([auth.clean_email(payload.to) or ""], "PrintBridge test message", mailer.Email(
            heading="Email is working",
            text="This is a test message. Your PrintBridge server can send email.",
            button=("Open PrintBridge", address) if address else None,
            note="An admin sent this from the System settings page. You don't need to do anything."))
    except (ValueError, mailer.MailError) as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"success": True}


addons.load(app)

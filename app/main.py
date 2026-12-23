import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Query, Request, Depends
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware
from authlib.integrations.base_client.errors import OAuthError
from joserfc.errors import JoseError

from . import __version__
from . import database as db
from . import driver_inspect
from . import driver_package
from . import driver_upload
from . import auth
from . import desktop_login
from . import rate_limit

BASE_DIR = Path(__file__).parent
logger = logging.getLogger("uvicorn.error")

app = FastAPI(title="PrintBridge (prototype)", version=__version__)

# SESSION_SECRET_KEY should be set explicitly in any real deployment so
# logins survive a server restart — see auth.py for details. Falling back
# to a random key here means the app still works out of the box, just with
# everyone logged out any time the process restarts.
session_secret = os.environ.get("SESSION_SECRET_KEY") or secrets.token_hex(32)
app.add_middleware(SessionMiddleware, secret_key=session_secret)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals["app_version"] = __version__
# Added to the address of each static file, so that after an update browsers
# fetch the new styles instead of mixing old ones with the new page.
templates.env.globals["static_version"] = hashlib.sha256(
    b"".join(p.read_bytes() for p in sorted((BASE_DIR / "static").iterdir()) if p.is_file())
).hexdigest()[:10]

UPLOAD_DIR = db.DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)


# How many wrong guesses are allowed in 5 minutes. The per-address login limit
# is looser because an office can share one address, and it stops one machine
# from trying a common password against many accounts.
login_account_limiter = rate_limit.FailureLimiter(limit=10, window=300)
desktop_logins = desktop_login.OneTimeCodes()
login_address_limiter = rate_limit.FailureLimiter(limit=50, window=300)
pair_limiter = rate_limit.FailureLimiter(limit=30, window=300)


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
    describe_older_uploads()
    name_older_uploads()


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
    set up at all — no SSO provider configured, and no local account
    created — access stays open (matches how this always worked, so a
    fresh install isn't locked out before anyone's set up a login method).
    Once EITHER an SSO provider or a local account exists, this enforces a
    real session. Returns a normal 401 JSON response when unauthenticated —
    NOT a redirect, since a redirect here would hand fetch() calls an HTML
    login page where JSON was expected."""
    if not auth.any_auth_configured():
        return {"email": None, "name": "Open access (no login configured)", "role": "admin"}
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


def start_session(request: Request, user: dict):
    request.session["user"] = {
        key: user[key] for key in ("id", "email", "name", "picture", "provider", "role")
    }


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

class PrinterCreate(BaseModel):
    name: str
    location: str = ""
    driver: str = ""
    printer_uri: str = ""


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


class PrintJobReport(BaseModel):
    printer_id: int
    external_job_id: str
    job_name: str = ""
    pages: int | None = None
    completed_at: float | None = None


class LocalLoginRequest(BaseModel):
    email: str
    password: str


class DesktopSessionRequest(BaseModel):
    code: str
    verifier: str


class LocalUserCreate(BaseModel):
    email: str
    name: str = ""
    password: str
    role: str = "user"


class RoleUpdate(BaseModel):
    role: str


# ---------- API: printers ----------

@app.get("/api/printers")
def list_printers(_user: dict = Depends(require_login)):
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT p.*, d.name AS assigned_driver_name, d.version AS assigned_driver_version
               FROM printers p
               LEFT JOIN drivers d ON d.id = p.driver_id
               ORDER BY p.id"""
        ).fetchall()
        return [dict(r) for r in rows]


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


@app.post("/api/printers")
def create_printer(payload: PrinterCreate, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        check_printer_name(conn, payload.name)
        code = db.generate_code()
        cur = conn.execute(
            "INSERT INTO printers (name, location, driver, status, quick_code, printer_uri, created_at) VALUES (?, ?, ?, 'online', ?, ?, ?)",
            (payload.name, payload.location, payload.driver, code, payload.printer_uri, time.time()),
        )
        return {"id": cur.lastrowid, **payload.dict(), "status": "online", "quick_code": code}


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

        set_clause = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [printer_id]
        conn.execute(f"UPDATE printers SET {set_clause} WHERE id = ?", values)

        updated = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        return dict(updated)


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
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")
        code = db.generate_code()
        conn.execute("UPDATE printers SET quick_code = ? WHERE id = ?", (code, printer_id))
        return {"printer_id": printer_id, "quick_code": code}


@app.post("/api/printers/{printer_id}/driver")
def set_printer_driver(printer_id: int, payload: PrinterDriverUpdate, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")

        if payload.driver_id is not None:
            driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (payload.driver_id,)).fetchone()
            if not driver:
                raise HTTPException(status_code=404, detail="Driver not found")
            if payload.driver_model is not None and payload.driver_model not in model_names(driver):
                raise HTTPException(status_code=422, detail="That driver package doesn't contain this Windows driver name")
            # Keep the free-text `driver` label in sync so older parts of the
            # UI that just display a driver name still show something sane.
            conn.execute(
                "UPDATE printers SET driver_id = ?, driver = ?, driver_model = ? WHERE id = ?",
                (payload.driver_id, driver["name"], payload.driver_model, printer_id),
            )
        else:
            conn.execute(
                "UPDATE printers SET driver_id = NULL, driver = '', driver_model = NULL WHERE id = ?",
                (printer_id,),
            )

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
    automatically; the agent then says why and uses the standard driver."""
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
# Each printer has one permanent code (set at creation, visible in the admin
# console). It never expires and can be reused by any number of devices —
# that's the point of a permanent code shared across a team.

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
        pair_limiter.succeeded(address)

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

@app.get("/", response_class=HTMLResponse)
def admin_page(request: Request):
    user = current_user(request)
    if auth.any_auth_configured() and not user:
        return RedirectResponse(url="/login")
    # If we got here without redirecting, either nothing's configured yet
    # (treat as admin — matches the open-access behavior everywhere else)
    # or there's a real logged-in user whose role we use as-is.
    effective_role = user["role"] if user else "admin"
    return templates.TemplateResponse(request, "admin.html", {
        "user": user,
        "user_role": effective_role,
        "providers": auth.configured_providers(),
    })


@app.get("/device", response_class=HTMLResponse)
def device_page(request: Request):
    return templates.TemplateResponse(request, "device.html")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str | None = None):
    if current_user(request):
        return RedirectResponse(url="/")
    return templates.TemplateResponse(request, "login.html", {
        "providers": auth.configured_providers(),
        "error": error,
    })


@app.get("/auth/login/{provider}")
async def auth_login(request: Request, provider: str):
    if provider not in auth.configured_providers():
        raise HTTPException(status_code=404, detail=f"'{provider}' isn't configured on this server")
    request.session.pop("desktop", None)  # left over from an abandoned desktop sign-in
    client = auth.oauth.create_client(provider)
    redirect_uri = str(request.url_for("auth_callback", provider=provider))
    return await client.authorize_redirect(request, redirect_uri)


# The desktop app can't show Google's or Microsoft's sign-in page itself (Google
# refuses that), so it opens this address in the person's browser. Afterwards
# the callback below sends a one-time code to the app, which listens on this
# computer only (127.0.0.1), and the app trades it for a session. The code is
# useless without the secret that `challenge` was made from.
@app.get("/auth/desktop/{provider}")
async def auth_desktop(
    request: Request,
    provider: str,
    port: int = Query(ge=1024, le=65535),
    challenge: str = Query(pattern=r"^[0-9a-f]{64}$"),
):
    if provider not in auth.configured_providers():
        raise HTTPException(status_code=404, detail=f"'{provider}' isn't configured on this server")
    request.session["desktop"] = {"port": port, "challenge": challenge}
    client = auth.oauth.create_client(provider)
    redirect_uri = str(request.url_for("auth_callback", provider=provider))
    # Always ask which account, so opening the app never signs someone in silently.
    return await client.authorize_redirect(request, redirect_uri, prompt="select_account")


@app.post("/auth/desktop-session")
def auth_desktop_session(payload: DesktopSessionRequest, request: Request):
    user_id = desktop_logins.redeem(payload.code, payload.verifier)
    user = auth.get_user(user_id) if user_id is not None else None
    if not user:
        raise HTTPException(status_code=401, detail="This sign-in has expired. Try again.")
    start_session(request, user)
    return {"success": True}


@app.get("/auth/callback/{provider}")
async def auth_callback(request: Request, provider: str):
    if provider not in auth.configured_providers():
        raise HTTPException(status_code=404, detail=f"'{provider}' isn't configured on this server")

    desktop = request.session.pop("desktop", None)
    client = auth.oauth.create_client(provider)
    try:
        token = await client.authorize_access_token(
            request, claims_options=await auth.id_token_claims_options(client))
    except OAuthError as e:
        # Covers CSRF state mismatches, expired/reused authorization codes,
        # and similar — anything where the callback doesn't check out
        # cleanly. Send back to login with a plain-language reason rather
        # than a raw 500/traceback.
        return RedirectResponse(url=f"/login?error={e.error}")
    except JoseError as e:
        # The ID token didn't check out: wrong issuer, audience, signature...
        logger.warning("Rejected the ID token from %s: %s", provider, e)
        return RedirectResponse(url="/login?error=invalid_id_token")

    claims = token.get("userinfo")
    if not claims:
        # authlib only sets `userinfo` after validating the ID token (signature,
        # issuer, audience, nonce). If it's absent, fail closed rather than
        # trusting an unvalidated token.
        return RedirectResponse(url="/login?error=missing_id_token")

    try:
        user = auth.upsert_user_from_claims(provider, claims)
    except auth.EmailAlreadyUsed:
        return RedirectResponse(url="/login?error=email_already_used")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if desktop:
        # The desktop app asked, so the app gets signed in and this browser doesn't.
        code = desktop_logins.issue(user["id"], desktop["challenge"])
        return RedirectResponse(url=f"http://127.0.0.1:{desktop['port']}/?code={code}")

    start_session(request, user)
    return RedirectResponse(url="/")


@app.get("/auth/logout")
def auth_logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login")


@app.post("/auth/login/local")
def auth_login_local(payload: LocalLoginRequest, request: Request):
    address = client_address(request)
    # Counted per account *and* address, so someone guessing from elsewhere
    # can't lock the real owner out. Real emails fit in 320 characters.
    account = (address, payload.email.strip().lower()[:320])
    refuse_if_limited(login_address_limiter.start(address))
    refuse_if_limited(login_account_limiter.start(account))

    user = auth.verify_local_login(payload.email, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    login_address_limiter.succeeded(address)
    login_account_limiter.succeeded(account, forget_failures=True)

    start_session(request, user)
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
    }


@app.get("/api/client/me")
def client_me(user: dict = Depends(require_login)):
    return {"name": user["name"], "email": user["email"]}


# ---------- API: users ----------

@app.get("/api/users")
def list_users(_user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY last_login_at DESC").fetchall()
        users = []
        for r in rows:
            user = dict(r)
            user.pop("password_hash", None)
            users.append(user)
        return users


@app.post("/api/users")
def create_user(payload: LocalUserCreate, _user: dict = Depends(require_admin)):
    # require_admin already handles the "open until something's configured"
    # bootstrap case — before any auth method exists, this creates the
    # first admin account freely (and forces role=admin regardless of what
    # was requested); afterward, only an existing admin can create more
    # accounts, and can choose their role.
    try:
        user = auth.create_local_user(payload.email, payload.name, payload.password, payload.role)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    user.pop("password_hash", None)
    return user


@app.delete("/api/users/{user_id}")
def delete_user(user_id: int, _user: dict = Depends(require_admin)):
    with db.get_db() as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="User not found")

        if existing["role"] == "admin":
            admin_count = conn.execute("SELECT COUNT(*) AS c FROM users WHERE role = 'admin'").fetchone()["c"]
            if admin_count <= 1:
                raise HTTPException(status_code=400, detail="Can't remove the last admin — promote someone else first")

        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return {"deleted": True, "id": user_id}


@app.post("/api/users/{user_id}/role")
def update_user_role(user_id: int, payload: RoleUpdate, _user: dict = Depends(require_admin)):
    try:
        user = auth.set_user_role(user_id, payload.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    user.pop("password_hash", None)
    return user

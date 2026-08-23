import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import database as db
from . import driver_inspect

BASE_DIR = Path(__file__).parent

app = FastAPI(title="PrintBridge (prototype)")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

UPLOAD_DIR = db.DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)


@app.on_event("startup")
def on_startup():
    db.init_db()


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


class PrinterDriverUpdate(BaseModel):
    driver_id: int | None = None


class PrinterUpdate(BaseModel):
    name: str | None = None
    location: str | None = None
    printer_uri: str | None = None


class PrintJobReport(BaseModel):
    printer_id: int
    device_id: int | None = None
    external_job_id: str
    job_name: str = ""
    pages: int | None = None
    completed_at: float | None = None


# ---------- API: printers ----------

@app.get("/api/printers")
def list_printers():
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT p.*, d.name AS assigned_driver_name, d.version AS assigned_driver_version
               FROM printers p
               LEFT JOIN drivers d ON d.id = p.driver_id
               ORDER BY p.id"""
        ).fetchall()
        return [dict(r) for r in rows]


@app.post("/api/printers")
def create_printer(payload: PrinterCreate):
    with db.get_db() as conn:
        code = db.generate_code()
        cur = conn.execute(
            "INSERT INTO printers (name, location, driver, status, quick_code, printer_uri, created_at) VALUES (?, ?, ?, 'online', ?, ?, ?)",
            (payload.name, payload.location, payload.driver, code, payload.printer_uri, time.time()),
        )
        return {"id": cur.lastrowid, **payload.dict(), "status": "online", "quick_code": code}


@app.patch("/api/printers/{printer_id}")
def update_printer(printer_id: int, payload: PrinterUpdate):
    with db.get_db() as conn:
        existing = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Printer not found")

        updates = payload.dict(exclude_unset=True)
        if not updates:
            return dict(existing)

        # Name is required and can't be blanked out via edit.
        if "name" in updates and not updates["name"].strip():
            raise HTTPException(status_code=422, detail="Printer name can't be empty")

        set_clause = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [printer_id]
        conn.execute(f"UPDATE printers SET {set_clause} WHERE id = ?", values)

        updated = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        return dict(updated)


@app.delete("/api/printers/{printer_id}")
def delete_printer(printer_id: int):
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
def regenerate_code(printer_id: int):
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")
        code = db.generate_code()
        conn.execute("UPDATE printers SET quick_code = ? WHERE id = ?", (code, printer_id))
        return {"printer_id": printer_id, "quick_code": code}


@app.post("/api/printers/{printer_id}/driver")
def set_printer_driver(printer_id: int, payload: PrinterDriverUpdate):
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")

        if payload.driver_id is not None:
            driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (payload.driver_id,)).fetchone()
            if not driver:
                raise HTTPException(status_code=404, detail="Driver not found")
            # Keep the free-text `driver` label in sync so older parts of the
            # UI that just display a driver name still show something sane.
            conn.execute(
                "UPDATE printers SET driver_id = ?, driver = ? WHERE id = ?",
                (payload.driver_id, driver["name"], printer_id),
            )
        else:
            conn.execute(
                "UPDATE printers SET driver_id = NULL, driver = '' WHERE id = ?",
                (printer_id,),
            )

        updated = conn.execute("SELECT * FROM printers WHERE id = ?", (printer_id,)).fetchone()
        return dict(updated)


# ---------- API: drivers ----------

@app.get("/api/drivers")
def list_drivers():
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM drivers ORDER BY id").fetchall()
        return [dict(r) for r in rows]


@app.post("/api/drivers")
async def upload_driver(
    vendor: str = Form(...),
    version: str = Form(""),
    file: UploadFile = File(...),
):
    dest = UPLOAD_DIR / file.filename
    contents = await file.read()
    dest.write_bytes(contents)

    detection_method = "manual"
    if version.strip():
        # User supplied a version explicitly — trust it, skip detection.
        final_version = version.strip()
    else:
        detected = driver_inspect.detect_version(dest, file.filename)
        final_version = detected["version"] or ""
        detection_method = detected["method"]

    with db.get_db() as conn:
        cur = conn.execute(
            "INSERT INTO drivers (name, vendor, version, filename, detection_method, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (file.filename, vendor, final_version, file.filename, detection_method, time.time()),
        )
        return {
            "id": cur.lastrowid,
            "name": file.filename,
            "vendor": vendor,
            "version": final_version,
            "detection_method": detection_method,
        }


# ---------- API: pairing ----------
# Each printer has one permanent code (set at creation, visible in the admin
# console). It never expires and can be reused by any number of devices —
# that's the point of a permanent code shared across a team.

@app.post("/api/pair")
def pair_device(payload: PairRequest):
    with db.get_db() as conn:
        printer = conn.execute(
            "SELECT * FROM printers WHERE quick_code = ?", (payload.code.strip().upper(),)
        ).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Invalid code")

        cur = conn.execute(
            "INSERT INTO devices (name, os, paired_at) VALUES (?, ?, ?)",
            (payload.device_name, payload.os, time.time()),
        )
        device_id = cur.lastrowid

        conn.execute(
            "INSERT OR IGNORE INTO device_printers (device_id, printer_id) VALUES (?, ?)",
            (device_id, printer["id"]),
        )

        return {"device_id": device_id, "printers": [dict(printer)]}


# ---------- API: print jobs ----------
# The server has no visibility into printing unless something tells it —
# jobs go straight from a device's OS to the printer once installed. This
# endpoint exists for the agent to report job completions it finds in the
# local print queue's history, after the fact.

@app.post("/api/print-jobs")
def report_print_job(payload: PrintJobReport):
    with db.get_db() as conn:
        printer = conn.execute("SELECT id FROM printers WHERE id = ?", (payload.printer_id,)).fetchone()
        if not printer:
            raise HTTPException(status_code=404, detail="Printer not found")

        if payload.device_id is not None:
            device = conn.execute("SELECT id FROM devices WHERE id = ?", (payload.device_id,)).fetchone()
            if not device:
                raise HTTPException(status_code=404, detail="Device not found")

        completed_at = payload.completed_at if payload.completed_at is not None else time.time()

        # INSERT OR IGNORE + the UNIQUE(printer_id, external_job_id) constraint
        # makes this safe to call repeatedly with the same job — the agent
        # doesn't have to perfectly track what it already reported.
        cur = conn.execute(
            """INSERT OR IGNORE INTO print_jobs
               (printer_id, device_id, external_job_id, job_name, pages, completed_at, reported_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (payload.printer_id, payload.device_id, payload.external_job_id,
             payload.job_name, payload.pages, completed_at, time.time()),
        )
        return {"recorded": cur.rowcount > 0, "already_existed": cur.rowcount == 0}


@app.get("/api/print-jobs")
def list_print_jobs(limit: int = 50):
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


@app.get("/api/print-jobs/summary")
def print_jobs_summary():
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
def list_devices():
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
            result.append({**dict(r), "printers": [dict(p) for p in printers]})
        return result


# ---------- Pages ----------

@app.get("/", response_class=HTMLResponse)
def admin_page(request: Request):
    return templates.TemplateResponse(request, "admin.html")


@app.get("/device", response_class=HTMLResponse)
def device_page(request: Request):
    return templates.TemplateResponse(request, "device.html")

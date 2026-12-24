"""What the driver upload accepts, how it opens packages, and what it refuses."""
import io
import lzma
import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

from app import driver_package, driver_upload

HERE = Path(__file__).resolve().parent
SEVEN_Z = (HERE / "packages" / "driver.7z").read_bytes()  # tests/windows_driver, in a folder "drv"
INF = (HERE / "windows_driver" / "pbtest.inf").read_bytes().replace(b"\r\n", b"\n")  # Git on Windows adds \r
NAME = "PrintBridge Test Driver"
MODELS = [f"{NAME} (One)", f"{NAME} (Two)"]

needs_7zip = pytest.mark.skipif(not driver_upload.SEVEN_ZIP.is_file(), reason="run scripts/get_7zip.py first")


def upload(client, *files, **fields):
    return client.post("/api/drivers", data=fields, files=[("file", f) for f in files])


def refusal(client, *files):
    r = upload(client, *files)
    assert r.status_code == 422, r.text
    assert client.get("/api/drivers").json() == []
    assert list(client.main.UPLOAD_DIR.iterdir()) == []  # nothing is left behind
    return r.json()["detail"]


def make_zip(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buffer.getvalue()


def make_cab(files: dict) -> bytes:
    """An uncompressed Windows cabinet (Microsoft's "[MS-CAB]" format)."""
    data = b"".join(files.values())
    entries, offset = b"", 0
    for name, content in files.items():
        entries += struct.pack("<IIHHHH", len(content), offset, 0, 0x5C21, 0, 0x20) + name.encode() + b"\0"
        offset += len(content)
    first_file = 36 + 8
    first_data = first_file + len(entries)
    block = struct.pack("<IHH", 0, len(data), len(data)) + data
    header = b"MSCF" + struct.pack("<IIIIIBBHHHHH", 0, first_data + len(block), 0, first_file, 0, 3, 1, 1, len(files), 0, 0, 0)
    return header + struct.pack("<IHH", first_data, 1, 0) + entries + block


def make_program(extra: bytes = b"") -> bytes:
    return b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + bytes(200) + extra


def change_calls(program: bytes) -> bytes:
    """What Inno Setup does to a program before packing it."""
    out = bytearray(program)
    for start in range(0, len(out), 0x10000):
        size, i = min(0x10000, len(out) - start), 0
        while i < size - 4:
            at = start + i
            if out[at] not in (0xE8, 0xE9):
                i += 1
                continue
            if out[at + 4] in (0, 0xFF):
                address = int.from_bytes(out[at + 1:at + 4], "little")
                if address & 0x800000:
                    out[at + 4] ^= 0xFF
                out[at + 1:at + 4] = ((address + at + 5) & 0xFFFFFF).to_bytes(3, "little")
            i += 5
    return bytes(out)


def make_inno_setup(*files: bytes, packs: int = 1) -> bytes:
    """Laid out like Epson's ET-2800 driver: the files one after the other as LZMA2,
    in one pack or in several, and then Inno Setup's own data."""
    def pack(data):
        return b"zlb\x1a\x16" + lzma.compress(
            data, lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 8 * 1024 ** 2}])

    data = b"".join(map(change_calls, files))
    step = len(data) // packs + 1
    packed = b"".join(pack(data[i:i + step]) for i in range(0, len(data), step))
    return make_program(b"zlb\x1a, but not packed data") + packed + b"Inno Setup Setup Data (6.1.0) (u)" + bytes(100)


# Bytes that look like call instructions, over more than one of the 64 KB blocks.
CALLS = b"".join(b"\xe8" + struct.pack("<I", n * 7919 % 2 ** 24 | (0xFF000000 if n % 2 else 0)) for n in range(30_000))


def stored_zip(client, driver) -> zipfile.ZipFile:
    return zipfile.ZipFile(client.main.UPLOAD_DIR / driver["filename"])


# ---------- Types that work ----------

@needs_7zip
@pytest.mark.parametrize("filename, data", [
    ("gdi.7z", SEVEN_Z),
    ("setup.exe", b"MZ" + bytes(3000) + SEVEN_Z),
    ("setup.exe", b"MZ" + bytes(3000) + make_cab({"pbtest.inf": INF, "other.dll": b"x"})),
    ("update.cab", make_cab({"pbtest.inf": INF, "other.dll": b"x"})),
], ids=["7z", "exe-with-7z", "exe-with-cab", "cab"])
def test_packages_are_opened(client, filename, data):
    r = upload(client, (filename, data))
    assert r.status_code == 200, r.text
    driver = r.json()
    assert driver["windows_models"] == MODELS and driver["problem"] is None
    assert (driver["name"], driver["vendor"], driver["version"]) == (NAME, "PrintBridge", "1.0.0.0")
    assert driver["original_name"] == filename and driver["filename"] == Path(filename).stem + ".zip"
    zf = stored_zip(client, driver)
    inf = next(n for n in zf.namelist() if n.endswith(".inf"))
    assert zf.read(inf) == INF  # unchanged, or its signature would break
    assert sorted(p.name for p in client.main.UPLOAD_DIR.iterdir()) == [
        driver["filename"], driver["filename"][:-4] + "_extracted"]


@needs_7zip
@pytest.mark.parametrize("packs", [1, 3])
@pytest.mark.parametrize("archive", [
    make_zip({"Epson/WINX64/pbtest.inf": INF, "Epson/WINX64/calls.dll": CALLS}), SEVEN_Z], ids=["zip", "7z"])
def test_inno_setup_with_a_package_inside(client, archive, packs):
    program = make_inno_setup(make_program(), make_program(archive), make_program(bytes(100_000)), packs=packs)
    r = upload(client, ("ET2800.exe", program))
    assert r.status_code == 200, r.text
    driver = r.json()
    assert driver["windows_models"] == MODELS and driver["filename"] == "ET2800.zip"
    zf = stored_zip(client, driver)
    assert zf.read(next(n for n in zf.namelist() if n.endswith(".inf"))) == INF
    if archive is not SEVEN_Z:
        assert zf.read("WINX64/calls.dll") == CALLS


@needs_7zip
def test_inno_setup_without_a_driver(client, monkeypatch):
    program = make_inno_setup(make_program(make_zip({"readme.txt": b"x"})))
    assert "probably downloads the driver" in refusal(client, ("ET2800_Lite.exe", program))
    monkeypatch.setattr(driver_upload, "DOWNLOADER_BYTES", 0)
    assert "drop that whole folder here" in refusal(client, ("big.exe", program))
    cut = program[:program.index(b"zlb\x1a\x16") + 40] + b"Inno Setup Setup Data ("
    assert "without running it" in refusal(client, ("cut.exe", cut))
    monkeypatch.setattr(driver_upload, "MAX_UNPACKED_BYTES", 10)
    refusal(client, ("huge.exe", program))


def test_a_dropped_folder_keeps_only_the_driver(client):
    r = upload(client, ("Brother/readme.txt", b"x"), ("Brother/gdi/pbtest.inf", INF),
               ("Brother/gdi/amd64/a.dl_", b"dll"), ("Brother/scan/scan.inf", b"[Version]\nClass=Image\n"))
    driver = r.json()
    assert r.status_code == 200 and driver["windows_models"] == MODELS
    assert driver["original_name"] == "gdi.zip"
    assert sorted(stored_zip(client, driver).namelist()) == ["gdi/amd64/a.dl_", "gdi/pbtest.inf"]


def test_loose_files_together(client):
    driver = upload(client, ("pbtest.inf", INF), ("pbtest.gpd", b"x")).json()
    assert driver["filename"] == "pbtest.zip" and driver["problem"] is None


# ---------- Types that don't, with advice ----------

@pytest.mark.parametrize("filename, data, advice", [
    ("BRPRM22A.INF", INF, "Drop the whole folder"),
    ("setup.msi", b"x", ".msi"),
    ("manual.pdf", b"x", "type of file"),
    ("broken.zip", b"PK", "damaged"),
    ("tools.zip", make_zip({"readme.txt": b"x"}), "no Windows printer driver"),
    ("wrapped.zip", make_zip({"driver.exe": b"MZ"}), "Unzip it and upload that file"),
    pytest.param("fake.7z", b"hello", "isn't what its name says", marks=needs_7zip),
    pytest.param("cut.7z", SEVEN_Z[:200], "damaged", marks=needs_7zip),
    pytest.param("setup.exe", b"MZ" + bytes(5000), "without running it", marks=needs_7zip),
    pytest.param("app.exe", b"MZ" + bytes(500) + make_cab({"a.txt": b"x"}), "no Windows printer driver", marks=needs_7zip),
], ids=["inf", "msi", "pdf", "damaged-zip", "zip-without-driver", "zip-in-zip", "not-7z", "cut-7z", "closed-exe", "exe-without-driver"])
def test_refused_with_advice(client, filename, data, advice):
    assert advice in refusal(client, (filename, data))


@pytest.mark.parametrize("name", ["../evil.dll", "/etc/evil", "C:/evil.dll", "a\\..\\..\\evil.dll"])
def test_unsafe_names_in_a_folder(client, name):
    assert "name that can't be used" in refusal(client, ("d/pbtest.inf", INF), (name, b"x"))


def test_without_7zip_the_rest_still_works(client, monkeypatch):
    monkeypatch.setattr(driver_upload, "SEVEN_ZIP", Path("/nowhere/7zz"))
    assert "This server has no 7-Zip" in refusal(client, ("gdi.7z", SEVEN_Z))
    assert upload(client, ("gdi.zip", make_zip({"gdi/pbtest.inf": INF}))).status_code == 200


# ---------- Opening packages safely ----------

@needs_7zip
@pytest.mark.parametrize("limit, value, message", [("MAX_FILES", 0, "too much"), ("MAX_UNPACKED_BYTES", 10, "too much")])
def test_huge_packages_are_stopped(client, monkeypatch, limit, value, message):
    monkeypatch.setattr(driver_upload, limit, value)
    assert message in refusal(client, ("gdi.7z", SEVEN_Z))


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell script")
def test_a_hanging_or_hostile_unpacker(client, monkeypatch, tmp_path):
    """Stands in for 7-Zip after a package took it over."""
    program = tmp_path / "7zz"
    monkeypatch.setattr(driver_upload, "SEVEN_ZIP", program)

    def run(script):
        program.write_text(f"#!/bin/sh\n{script}\n")
        program.chmod(0o700)  # as in the downloadable server, which unpacks itself for one user
        return refusal(client, ("gdi.7z", SEVEN_Z))

    assert "links" in run("ln -s /etc/passwd pbtest.inf")
    monkeypatch.setenv("SESSION_SECRET_KEY", "secret")
    assert "damaged" in run(f'env > {tmp_path}/env 2>/dev/null; [ "$(id -u)" != 0 ] || echo root > {tmp_path}/root; exit 2')
    assert not (tmp_path / "root").exists()
    if (tmp_path / "env").exists():  # it can't even write there when the server is root
        assert "secret" not in (tmp_path / "env").read_text()
    if sys.platform == "linux":
        assert "doesn't start" in run("exit 126")
    monkeypatch.setattr(driver_upload, "MAX_SECONDS", 0)
    assert "too long" in run("sleep 60")


@pytest.mark.skipif(os.name != "posix", reason="Windows has other file rights")
def test_the_database_is_private(client):
    assert client.main.db.DB_PATH.stat().st_mode & 0o077 == 0


# ---------- Names ----------

@pytest.mark.parametrize("provider, names, expected", [
    ("Brother", ["Brother DCP-1 Printer", "Brother MFC-2 Printer"], ("Brother", "Brother printer driver (2 models)")),
    ("HP Inc.", ["HP Universal Printing PCL 6", "HP Universal Printing PS"], ("HP", "HP Universal Printing")),
    ("Brother Industries, Ltd.", ["Brother HL-1"], ("Brother", "Brother HL-1")),
    ("KONICA MINOLTA", ["KONICA MINOLTA A", "KONICA MINOLTA B"], ("KONICA MINOLTA", "KONICA MINOLTA printer driver (2 models)")),
    ("%Missing%", ["A 1", "B 2"], ("", "Windows printer driver (2 models)")),
    ("", ["Company"], ("", "Company")),
])
def test_name_from_the_driver(tmp_path, provider, names, expected):
    path = tmp_path / "a.zip"
    path.write_bytes(make_zip({"a.inf": f"[Version]\nClass=Printer\nProvider=\"{provider}\"\n"}))
    models = [{"name": n, "arch": "x64", "inf": "a.inf"} for n in names]
    assert driver_package.vendor_and_name(path, models) == expected


def test_own_name_and_renaming(client):
    package = ("gdi.zip", make_zip({"gdi/pbtest.inf": INF}))
    driver = upload(client, package, name=" Office laser ", vendor="Me", version="1").json()
    assert (driver["name"], driver["vendor"], driver["version"]) == ("Office laser", "Me", "1")
    printer = client.post("/api/printers", json={"name": "P"}).json()
    client.post(f"/api/printers/{printer['id']}/driver", json={"driver_id": driver["id"], "driver_model": MODELS[0]})

    url = f"/api/drivers/{driver['id']}"
    changed = client.patch(url, json={"name": "Hall", "vendor": "", "version": "1"}).json()
    assert (changed["name"], changed["vendor"], changed["windows_models"]) == ("Hall", "", MODELS)
    listed = client.get("/api/printers").json()[0]
    assert (listed["assigned_driver_name"], listed["driver"]) == ("Hall", "Hall")
    package = client.post("/api/pair", json={"code": printer["quick_code"], "device_name": "pc"}).json()["printers"][0]
    assert package["driver_package"]["model"] == MODELS[0]  # Windows still needs the driver's own name
    assert client.patch(url, json={"name": "  "}).status_code == 422
    assert client.patch("/api/drivers/99", json={"name": "x"}).status_code == 404


def test_only_admins_rename(secured):
    admin, user_client = secured
    driver = upload(admin, ("gdi.zip", make_zip({"gdi/pbtest.inf": INF}))).json()
    assert user_client().patch(f"/api/drivers/{driver['id']}", json={"name": "x"}).status_code == 403

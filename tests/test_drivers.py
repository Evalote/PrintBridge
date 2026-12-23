import io
import zipfile


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def upload(client, filename, data, vendor="HP", version=""):
    return client.post("/api/drivers", data={"vendor": vendor, "version": version},
                       files={"file": (filename, data)})


def test_manual_version_is_trusted(client):
    r = upload(client, "whatever_9.9.9.pkg", b"x", version="1.2.3").json()
    assert r["version"] == "1.2.3" and r["detection_method"] == "manual"


def test_filename_version_detection(client):
    r = upload(client, "hp_upd_7.2.0.pkg", b"x").json()
    assert r["version"] == "7.2.0"


def test_ppd_header_version(client):
    ppd = b'*PPD-Adobe: "4.3"\n*FileVersion: "3.4.5"\n*ModelName: "X"\n'
    r = upload(client, "printer.ppd", ppd).json()
    assert r["version"] == "3.4.5"


def test_zip_shows_the_driver_file_inside(client):
    z = _zip({"README.txt": b"hi", "Driver/printer.ppd": b"*PPD-Adobe", "docs/help.pdf": b"p"})
    r = upload(client, "pack_5.1.0.zip", z).json()
    assert r["extracted_filename"].endswith("Driver/printer.ppd")


def test_zip_slip_is_rejected(client, tmp_path):
    z = _zip({"../../evil.ppd": b"x"})
    r = upload(client, "bad.zip", z)
    assert r.status_code == 200  # upload still recorded, nothing extracted
    assert r.json()["extracted_filename"] is None
    assert not list(tmp_path.parent.rglob("evil.ppd"))


def test_assign_and_unassign_driver(client):
    pid = client.post("/api/printers", json={"name": "P"}).json()["id"]
    did = upload(client, "d_1.0.0.pkg", b"x").json()["id"]
    assert client.post(f"/api/printers/{pid}/driver", json={"driver_id": did}).json()["driver_id"] == did
    assert client.post(f"/api/printers/{pid}/driver", json={"driver_id": None}).json()["driver_id"] is None
    assert client.post(f"/api/printers/{pid}/driver", json={"driver_id": 999}).status_code == 404


def test_upload_filename_cannot_escape_upload_dir(client, tmp_path):
    """Regression for a real path-traversal bug. httpx sanitises filenames
    client-side, so send the multipart body by hand."""
    body = (b'--B\r\nContent-Disposition: form-data; name="vendor"\r\n\r\nHP\r\n'
            b'--B\r\nContent-Disposition: form-data; name="file"; filename="../escaped.ppd"\r\n\r\nx\r\n--B--\r\n')
    r = client.post("/api/drivers", content=body, headers={"content-type": "multipart/form-data; boundary=B"})
    assert r.status_code == 200
    assert not (tmp_path / "escaped.ppd").exists()
    assert (tmp_path / "uploads" / "escaped.ppd").exists()

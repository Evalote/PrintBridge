"""
Puts the pinned version of 7-Zip in vendor/7zip/, where the server looks for it.
The server uses it to open .7z, .rar, .cab and .exe driver packages.

    python scripts/get_7zip.py

`make setup`, the Dockerfile and the Downloads workflow run this. The file must
match the checksum below. 7-Zip gets security fixes often, so check for a newer
version before each release (docs/RELEASING.md).
"""

import hashlib
import io
import platform
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

VERSION = "26.06"
SHA256 = {
    "linux-x64.tar.xz": "2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e",
    "linux-arm64.tar.xz": "edcc408aacce77da5223728f2eceb5e9f6dc713b8a9df934ad21e2a7f7560627",
    "x64.exe": "9b697f65ecc2d9b0152f5ee96d72dde522a7827690349d9307935dacf40f42ec",
    "arm64.exe": "036a00d478ef81f4b4b85fb37b0f934d558341f3f51aa7d36d2a26454740e625",
    "7zr.exe": "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc",
}
FOLDER = Path(__file__).resolve().parent.parent / "vendor" / "7zip"


def download(kind: str) -> bytes:
    name = kind if kind == "7zr.exe" else f"7z{VERSION.replace('.', '')}-{kind}"
    with urllib.request.urlopen(f"https://github.com/ip7z/7zip/releases/download/{VERSION}/{name}", timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != SHA256[kind]:
        sys.exit(f"{name} doesn't match its checksum, so it wasn't used")
    return data


def main():
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower())
    system = platform.system()
    if not arch or system not in ("Linux", "Windows"):
        print("No 7-Zip for this system. The server works, but only takes .zip driver packages.")
        return
    marker = FOLDER / "version.txt"
    if marker.is_file() and marker.read_text() == f"{VERSION} {system} {arch}":
        return
    FOLDER.mkdir(parents=True, exist_ok=True)
    if system == "Linux":
        with tarfile.open(fileobj=io.BytesIO(download(f"linux-{arch}.tar.xz"))) as tar:
            # 7zzs needs no libraries, so it runs on every distribution.
            for member, target in (("7zzs", "7zz"), ("License.txt", "License.txt")):
                (FOLDER / target).write_bytes(tar.extractfile(member).read())
        (FOLDER / "7zz").chmod(0o755)
    else:
        # The Windows version comes as an installer, which 7zr can open like an archive.
        # A virus scanner can still hold 7zr.exe afterwards, so it may not be removable yet.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            (Path(temp) / "7zr.exe").write_bytes(download("7zr.exe"))
            (Path(temp) / "setup.exe").write_bytes(download(f"{arch}.exe"))
            subprocess.run([str(Path(temp) / "7zr.exe"), "e", "-y", f"-o{FOLDER}", str(Path(temp) / "setup.exe"),
                            "7z.exe", "7z.dll", "License.txt"], check=True, stdout=subprocess.DEVNULL)
    marker.write_text(f"{VERSION} {system} {arch}")
    print(f"7-Zip {VERSION} is in {FOLDER}")


if __name__ == "__main__":
    main()

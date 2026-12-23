"""
Builds the downloadable client (the agent) and server for the computer this runs on, into
dist/. Nobody needs Python to run them.

    pip install -r requirements.txt -r requirements-build.txt
    python scripts/build_downloads.py

On Windows it also builds the desktop app with its installer. That needs
requirements-desktop.txt and Inno Setup 6 (https://jrsoftware.org/isinfo.php).

PyInstaller can't build for another system: Windows programs are built on
Windows and Linux ones on Linux (.github/workflows/downloads.yml does all of them).
"""

import importlib.metadata as metadata
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import __version__  # noqa: E402

BUILD, DIST = ROOT / "build", ROOT / "dist"
SYSTEM = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}[platform.system()]
ARCH = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}[platform.machine().lower()]


def windows_details(program: str, description: str) -> Path:
    """The version shown under Properties > Details in Windows Explorer."""
    numbers = tuple(int(n) for n in re.match(r"(\d+)\.(\d+)\.(\d+)", __version__).groups()) + (0,)
    fields = {
        "CompanyName": "PrintBridge", "FileDescription": description, "FileVersion": __version__,
        "InternalName": program, "OriginalFilename": f"{program}.exe",
        "ProductName": "PrintBridge", "ProductVersion": __version__,
        "LegalCopyright": "Copyright 2026 the PrintBridge authors. Apache License 2.0.",
    }
    strings = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in fields.items())
    path = BUILD / f"{program}-version.txt"
    path.write_text(
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=["
        f"StringFileInfo([StringTable('040904B0', [{strings}])]), "
        "VarFileInfo([VarStruct('Translation', [1033, 1200])])])", encoding="utf-8")
    return path


def build(program: str, description: str, script: Path, *options: str):
    name = f"{program}-{__version__}-{SYSTEM}-{ARCH}"
    if SYSTEM == "windows":
        options += ("--version-file", str(windows_details(program, description)))
    subprocess.run(
        [sys.executable, "-m", "PyInstaller.utils.cliutils.makespec", "--onefile", "--console",
         "--name", name, "--specpath", str(BUILD), *options, str(script)],
        check=True, cwd=ROOT)
    if SYSTEM == "linux":
        # PyInstaller would copy this build machine's libgcc_s, which older
        # distributions can't load. Every distribution has its own.
        spec = BUILD / f"{name}.spec"
        before, marker, after = spec.read_text().partition("pyz = PYZ(")
        if not marker:
            sys.exit(f"{spec} doesn't look as expected; check it against the new PyInstaller version")
        spec.write_text(
            before + "a.binaries = [b for b in a.binaries if not b[0].startswith('libgcc_s.')]\n" + marker + after)
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
         "--distpath", str(DIST), "--workpath", str(BUILD), str(BUILD / f"{name}.spec")],
        check=True, cwd=ROOT)


def build_desktop_installer():
    """The desktop app is a folder, not a single file: it starts faster, and the
    copy that runs as Administrator then loads nothing from a temporary folder
    that other programs can write to. The installer puts it in Program Files."""
    compiler = shutil.which("ISCC") or str(
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe")
    if not Path(compiler).is_file():
        sys.exit("Inno Setup 6 is needed to build the desktop app's installer: https://jrsoftware.org/isinfo.php")
    assets = ROOT / "agent" / "assets"
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
         "--onedir", "--windowed", "--name", "PrintBridge", "--icon", str(assets / "icon.ico"),
         "--add-data", f"{assets}{os.pathsep}assets", "--collect-data", "customtkinter",
         "--version-file", str(windows_details("PrintBridge", "PrintBridge")),
         "--specpath", str(BUILD), "--workpath", str(BUILD), "--distpath", str(BUILD / "desktop"),
         str(ROOT / "agent" / "printbridge_desktop.py")],
        check=True, cwd=ROOT)
    subprocess.run(
        [compiler, "/Qp", f"/DVersion={__version__}", f"/DArch={ARCH}", f"/DSource={BUILD / 'desktop' / 'PrintBridge'}",
         f"/DIcon={assets / 'icon.ico'}", f"/DLicense={ROOT / 'LICENSE'}",
         f"/O{DIST}", f"/Fprintbridge-desktop-{__version__}-windows-{ARCH}-setup",
         str(ROOT / "scripts" / "desktop_installer.iss")],
        check=True, cwd=ROOT)


def bundled_packages() -> list[str]:
    """The packages in the requirements files and everything they need."""
    waiting = (ROOT / "requirements.txt").read_text().split()
    if SYSTEM == "windows":
        waiting += (ROOT / "requirements-desktop.txt").read_text().split()
    found = {}
    while waiting:
        requirement = waiting.pop()
        name = re.match(r"[A-Za-z0-9._-]+", requirement).group()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in found or "extra ==" in requirement:
            continue
        try:
            found[key] = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # only needed on another system or Python version
        waiting += found[key].requires or []
    return [found[key] for key in sorted(found)]


def write_licenses():
    """The programs contain other projects' code, whose licenses ask for their
    text to be passed on."""
    parts = []
    python_license = next((p for p in (Path(sys.base_prefix) / "LICENSE.txt",
                                       Path(os.__file__).parent / "LICENSE.txt") if p.is_file()), None)
    if not python_license:
        sys.exit("Python's own LICENSE.txt wasn't found")
    parts.append(f"Python {platform.python_version()}\n\n{python_license.read_text(encoding='utf-8')}")
    seven_zip_license = ROOT / "vendor" / "7zip" / "License.txt"
    if seven_zip_license.is_file():
        parts.append("7-Zip, a separate program inside the server. Source code: https://github.com/ip7z/7zip\n\n"
                     + seven_zip_license.read_text(encoding="utf-8"))
    for dist in bundled_packages():
        files = [f for f in dist.files or [] if re.search(r"licen[cs]e|copying|notice", f.name, re.I)
                 and ".dist-info" in str(f)]
        text = "\n\n".join(f.locate().read_text(encoding="utf-8", errors="replace") for f in files)
        license_name = dist.metadata.get("License-Expression") or dist.metadata.get("License") or "see its project page"
        parts.append(f"{dist.metadata['Name']} {dist.version}\n\n{text or license_name}")
    (DIST / f"THIRD-PARTY-LICENSES-{SYSTEM}-{ARCH}.txt").write_text(
        ("\n\n" + "=" * 78 + "\n\n").join(parts), encoding="utf-8")


def main():
    BUILD.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    # Adding a printer on Windows needs an administrator, so the agent asks for it.
    elevate = ["--uac-admin"] if SYSTEM == "windows" else []
    build("printbridge-client", "PrintBridge client", ROOT / "agent" / "printbridge_agent.py", *elevate)
    subprocess.run([sys.executable, str(ROOT / "scripts" / "get_7zip.py")], check=True)
    seven_zip = [option for name in (("7z.exe", "7z.dll") if SYSTEM == "windows" else ("7zz",) if SYSTEM == "linux" else ())
                 for option in ("--add-binary", f"{ROOT / 'vendor' / '7zip' / name}{os.pathsep}vendor/7zip")]
    launcher = BUILD / "printbridge_server.py"
    launcher.write_text("from app.serve import main\n\nmain()\n")
    build("printbridge-server", "PrintBridge server", launcher,
          "--paths", str(ROOT),
          "--hidden-import", "tzdata",  # time zones, for computers that have no list of their own
          "--add-data", f"{ROOT / 'app' / 'templates'}{os.pathsep}app/templates",
          "--add-data", f"{ROOT / 'app' / 'static'}{os.pathsep}app/static", *seven_zip)
    if SYSTEM == "windows":
        build_desktop_installer()
    write_licenses()
    for file in sorted(DIST.iterdir()):
        print(f"{file.stat().st_size / 1e6:7.1f} MB  {file.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

"""
Turns whatever an admin uploads into a file the agent can use: a .zip that holds
a Windows driver's .inf file and the files next to it.

- A .zip is kept as it is.
- A .7z, .rar, .cab or setup .exe is opened with 7-Zip, and the folder with the
  printer's .inf file is put in a new .zip. The .exe itself is NEVER run.
  Inno Setup programs, such as Epson's, take an extra step (inno_setup.py).
- Several files, such as a folder picked in the browser, are put in a .zip too.
- Mac and Linux drivers are stored for later. Anything else is refused, with a
  message that says what to do instead.

Archives come from outside, and programs that open them have had security bugs.
So 7-Zip runs as a separate process, may only try the few formats named here, and
has limits on time, memory and disk space. In Docker, where the server is root, it
runs as a user with no rights. Its output is checked before use.
"""

import logging
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Callable, ContextManager

from . import driver_package
from . import inno_setup

log = logging.getLogger("printbridge")

SEVEN_ZIP = (Path(__file__).resolve().parent.parent / "vendor" / "7zip"
             / ("7z.exe" if sys.platform == "win32" else "7zz"))

OPENED_WITH_7ZIP = (".7z", ".rar", ".cab", ".exe")
STORED_ONLY = (".ppd", ".ppd.gz", ".pkg", ".dmg", ".deb", ".rpm")

# How a file starts, and which 7-Zip formats to try for it. A setup program can
# carry any of these archives inside. "Nsis" is a common setup program maker.
FORMATS = [
    (b"7z\xbc\xaf\x27\x1c", ["7z"]),
    (b"Rar!", ["Rar5", "Rar"]),
    (b"MSCF", ["Cab"]),
    (b"PK", ["zip"]),
    (b"MZ", ["7z", "zip", "Cab", "Rar5", "Rar", "Nsis"]),
]

# The first two match what the agent accepts.
MAX_PACKAGE_BYTES = 2 * 1024 ** 3
MAX_UNPACKED_BYTES = 4 * 1024 ** 3
MAX_FILES = 20_000
MAX_SECONDS = 300
MAX_MEMORY = 2 * 1024 ** 3
DOWNLOADER_BYTES = 10 * 1024 ** 2  # a smaller setup program without a driver probably downloads it
NOBODY = 65534

FOLDER_ADVICE = ("Open the vendor's download, find the folder with the .inf file, and drop that whole folder here. "
                 'Vendors often offer it separately as the "basic", "INF" or "IT administrator" driver.')

_one_at_a_time = threading.Lock()


class UploadRefused(Exception):
    """The upload can't be used. The message is shown to the admin."""


class NothingUsable(UploadRefused):
    """This archive can't be opened or has no driver. Another one in the same upload might."""


def prepare(uploads: list[tuple[str, BinaryIO]], folder: Path) -> Path:
    """Writes the file to store into `folder` and returns its path.
    `uploads` holds (file name, open file) pairs; names in a picked folder have
    their path in front. Raises UploadRefused."""
    if len(uploads) > 1:
        return _zip_uploaded_files(uploads, folder)

    name, source = uploads[0]
    # Strip any folders from the name, or "../../x" would end up outside the uploads.
    name = PurePosixPath(name.replace("\\", "/")).name
    if name in ("", ".", "..") or not name.isprintable():
        raise UploadRefused("The file has no usable name.")
    kind = name.lower()
    if kind.endswith((".zip", *STORED_ONLY)):
        path = folder / name
        _copy(source, path)
        if kind.endswith(".zip"):
            _check_zip(path)
        return path
    if kind.endswith(OPENED_WITH_7ZIP):
        return _repack(name, source, folder)
    if kind.endswith(".inf"):
        raise UploadRefused("A .inf file needs the files next to it. Drop the whole folder it is in.")
    if kind.endswith(".msi"):
        raise UploadRefused(f"A .msi setup file can't be opened here. {FOLDER_ADVICE}")
    raise UploadRefused("This type of file can't be used. Upload a .zip, .7z, .rar, .cab or setup .exe, "
                        "or drop the folder with the driver's .inf file.")


def _copy(source: BinaryIO, path: Path):
    size = 0
    with path.open("wb") as out:
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_PACKAGE_BYTES:
                raise UploadRefused("The file is larger than 2 GB, which is more than a computer will download.")
            out.write(chunk)


def _check_zip(path: Path):
    if driver_package.windows_models(path):
        return
    try:
        with zipfile.ZipFile(path) as zf:
            names = [n.lower() for n in zf.namelist()]
    except (zipfile.BadZipFile, NotImplementedError, ValueError):
        raise UploadRefused("This .zip is damaged. Download it again.")
    if any(n.endswith(STORED_ONLY) for n in names):
        return
    if any(n.endswith(OPENED_WITH_7ZIP) for n in names):
        raise UploadRefused("This .zip has no Windows printer driver (.inf file), but there is another package in it. "
                            "Unzip it and upload that file.")
    raise UploadRefused(f"There is no Windows printer driver (.inf file) in this .zip. {FOLDER_ADVICE}")


@contextmanager
def _from_start(file: BinaryIO):
    """An uploaded file can't be opened twice, so read it again instead."""
    file.seek(0)
    yield file


def _zip_uploaded_files(uploads, folder: Path) -> Path:
    entries = {}
    for name, source in uploads:
        entries[name.replace("\\", "/")] = lambda source=source: _from_start(source)
    if len(entries) < len(uploads):
        raise UploadRefused("Two of these files have the same name. Drop the folder they are in instead.")
    return _zip_drivers(entries, folder, f"There is no Windows printer driver (.inf file) in there. {FOLDER_ADVICE}")


def _repack(name: str, source: BinaryIO, folder: Path) -> Path:
    if not SEVEN_ZIP.is_file():
        raise UploadRefused("This server has no 7-Zip, so it only takes a .zip or a folder. "
                            "Run scripts/get_7zip.py on the server, or unpack the file and drop the folder here.")
    # Not in the data folder: the user without rights that opens it can't get in there.
    work = Path(tempfile.mkdtemp(prefix="printbridge-"))
    try:
        archive, unpacked = work / "package", work / "files"
        _copy(source, archive)
        with archive.open("rb") as f:
            start = f.read(8)
        formats = next((formats for magic, formats in FORMATS if start.startswith(magic)), None)
        if not formats:
            raise UploadRefused("The file isn't what its name says, or it is damaged. Download it again.")
        with _one_at_a_time:
            if start.startswith(b"MZ") and inno_setup.packed_data_as_xz(archive, work / "packed.xz", MAX_UNPACKED_BYTES):
                return _repack_inno_setup(work, formats, name, folder)
            _unpack(archive, unpacked, formats, name)
        return _zip_unpacked(unpacked, folder, name)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _repack_inno_setup(work: Path, formats: list[str], name: str, folder: Path) -> Path:
    """The driver is in an archive in the setup program: unpack twice."""
    packed, contents, unpacked = work / "packed.xz", work / "contents", work / "files"
    _unpack(packed, contents, ["xz"], name)
    packed.unlink()
    for data in _plain_files(contents):
        for program in inno_setup.programs_inside(data, work / "inside"):
            try:
                _unpack(program, unpacked, formats, name)
                return _zip_unpacked(unpacked, folder, name)
            except NothingUsable:
                continue
    raise NothingUsable(_no_driver(name, work / "package"))


def _zip_unpacked(unpacked: Path, folder: Path, name: str) -> Path:
    entries = {p.relative_to(unpacked).as_posix(): (lambda p=p: p.open("rb")) for p in _plain_files(unpacked)}
    return _zip_drivers(entries, folder, _no_driver(name, unpacked.parent / "package"), stem=Path(name).stem)


def _no_driver(name: str, package: Path) -> str:
    if not name.lower().endswith(".exe"):
        return f"There is no Windows printer driver (.inf file) that can be reached in this file. {FOLDER_ADVICE}"
    if package.stat().st_size < DOWNLOADER_BYTES:
        return ("There is no Windows printer driver in this setup program. It is so small that it probably downloads the driver when it runs. "
                'Look on the vendor\'s page for a larger file, often called just "Printer Driver".')
    return f"There is no Windows printer driver (.inf file) that can be reached in this setup program. {FOLDER_ADVICE}"


def _unpack(archive: Path, target: Path, formats: list[str], name: str):
    program = SEVEN_ZIP
    if os.name == "posix":
        # The user without rights may not be able to reach the server's own folder.
        program = shutil.copy(SEVEN_ZIP, archive.parent / "7zz")
        os.chmod(program, 0o755)
    for kind in formats:
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir()
        # "-p" gives an empty password, so 7-Zip never waits for someone to type one.
        command = [str(program), "x", "-y", "-p", "-bd", "-bso0", f"-t{kind}", f"-o{target}", "--", str(archive)]
        if sys.platform == "linux":
            command = ["/bin/sh", "-c", f'ulimit -v {MAX_MEMORY // 1024}; ulimit -c 0; exec "$@"', "sh", *command]
        options = {}
        if os.name == "posix":
            options["start_new_session"] = True
            if os.geteuid() == 0:
                for path in (archive.parent, archive, target):
                    os.chown(path, NOBODY, NOBODY)
                options.update(user=NOBODY, group=NOBODY, extra_groups=[])
        else:
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        process = subprocess.Popen(
            command, cwd=target, env={k: os.environ[k] for k in ("SystemRoot",) if k in os.environ},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **options)
        try:
            error = _wait_within_limits(process, target)
        finally:
            _stop(process)
        if process.returncode in (0, 1):  # 1 means it worked, with a warning
            return
        if sys.platform == "linux" and process.returncode in (126, 127):  # the shell's codes for this
            log.error("7-Zip doesn't start: %s", error.strip())
            raise UploadRefused("7-Zip doesn't start on this server, so it only takes a .zip or a folder.")
        log.info("7-Zip can't open %r as %s: %s", name, kind, error.strip()[-300:])
        if "password" in error.lower():
            raise UploadRefused("The file is locked with a password. Unpack it yourself and drop the folder here.")
    if name.lower().endswith(".exe"):
        raise NothingUsable(f"This setup program can't be opened without running it. {FOLDER_ADVICE}")
    raise NothingUsable("The file is damaged or in a form that can't be opened. Download it again, "
                        "or unpack it yourself and drop the folder here.")


def _wait_within_limits(process: subprocess.Popen, target: Path) -> str:
    deadline = time.monotonic() + MAX_SECONDS
    while True:
        try:
            _, error = process.communicate(timeout=0.5)
            _check_size(target)
            return error.decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            _check_size(target)
            if time.monotonic() > deadline:
                raise UploadRefused("Opening the file took too long. Unpack it yourself and drop the folder here.")


def _check_size(target: Path):
    count = size = 0
    for folder, _folders, files in os.walk(target):
        for file in files:
            count += 1
            try:
                size += os.lstat(os.path.join(folder, file)).st_size
            except OSError:
                pass  # renamed or removed by 7-Zip just now
        if count > MAX_FILES or size > MAX_UNPACKED_BYTES:
            raise UploadRefused("The file holds too much to be a printer driver.")


def _stop(process: subprocess.Popen):
    """Ends 7-Zip and anything it might have started."""
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    elif process.poll() is None:
        process.kill()
    process.wait()
    process.stderr.close()


def _plain_files(root: Path) -> list[Path]:
    """Every file under root. A link could point at one of the server's own
    files, so a package with anything but plain files and folders is refused."""
    found = []
    for folder, folders, files in os.walk(root):
        for name in folders + files:
            path = Path(folder, name)
            mode = os.lstat(path).st_mode
            if stat.S_ISREG(mode):
                found.append(path)
            elif not stat.S_ISDIR(mode):
                raise UploadRefused("The file holds links, which a printer driver doesn't need, so it wasn't used.")
    return found


def _zip_drivers(entries: dict[str, Callable[[], ContextManager[BinaryIO]]], folder: Path, no_driver: str, stem: str = "") -> Path:
    """Zips the folders that hold a printer .inf, with everything below them.
    The rest, such as setup screens and other programs, only makes it bigger."""
    if len(entries) > MAX_FILES:
        raise UploadRefused("That is too many files to be a printer driver.")
    driver_folders = set()
    for name, open_file in entries.items():
        if not driver_package.is_safe_member(name) or not name.isprintable():
            raise UploadRefused("One of the files has a name that can't be used on Windows.")
        if name.lower().endswith(".inf"):
            with open_file() as file:
                data = file.read(driver_package.MAX_INF_BYTES)
            if driver_package.parse_inf(driver_package.decode(data)):
                driver_folders.add(PurePosixPath(name).parent)
    if not driver_folders:
        raise NothingUsable(no_driver)

    names = [n for n in entries if driver_folders & set(PurePosixPath(n).parents)]
    # With a single driver folder, drop what is above it: Windows limits how long a path can be.
    above = next(iter(driver_folders)).parent if len(driver_folders) == 1 else PurePosixPath(".")
    if not stem:
        stem = next(iter(sorted(driver_folders))).name or next(
            PurePosixPath(n).stem for n in sorted(names) if n.lower().endswith(".inf"))
    path = folder / f"{stem}.zip"
    size = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as zf:
        for name in names:
            info = zipfile.ZipInfo(PurePosixPath(name).relative_to(above).as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            with entries[name]() as source, zf.open(info, "w", force_zip64=True) as out:
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UNPACKED_BYTES:
                        raise UploadRefused("The files are too large to be a printer driver.")
                    out.write(chunk)
    if path.stat().st_size > MAX_PACKAGE_BYTES:
        raise UploadRefused("The driver is larger than 2 GB, which is more than a computer will download.")
    return path

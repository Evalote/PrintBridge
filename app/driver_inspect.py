"""
Real version detection for uploaded driver packages. Three strategies, tried
in order of reliability for the file type:

1. PPD header parsing — for .ppd files (the driver format CUPS/Linux/macOS
   use). PPDs are plain text with standardized fields; this reads them
   directly per the Adobe PPD spec. Fully real, no guessing.

2. Windows PE version resource — for .exe/.msi files. Windows installers
   commonly embed a version resource block; this reads it with `pefile`,
   the same way Windows Explorer's file Properties > Details tab does.
   Not all installers embed one, so this can come back empty even on a
   real file — that's expected, not a bug.

3. Filename pattern — a fallback that looks for a version-shaped substring
   in the filename itself (e.g. "hp_upd_7.2.0.exe" -> "7.2.0"). Works for
   most real-world vendor installers, which almost always version their
   filenames, and needs no file parsing at all.
"""

import re
import zipfile
from pathlib import Path

FILENAME_VERSION_RE = re.compile(r"(\d+(?:\.\d+){1,3})")

# Priority order for what counts as "the actual driver file" inside an
# extracted archive. Installers first (what you'd actually run), then PPDs
# (what CUPS/macOS use directly, no running required), then raw driver
# metadata files.
EXTENSION_PRIORITY = ["exe", "msi", "ppd", "inf", "pkg", "dmg"]

# Filenames containing these words are more likely to be the real installer
# rather than a bundled readme/uninstaller/helper tool of the same type.
GOOD_NAME_HINTS = ["setup", "install", "driver"]
BAD_NAME_HINTS = ["uninstall", "readme", "helper", "redist"]


def find_driver_in_archive(zip_path: Path, extract_dir: Path) -> Path | None:
    """
    Extracts a .zip and picks out the most likely 'real' driver file from
    whatever's inside — vendor driver downloads are almost always a zip
    containing an installer plus various support files, not a single file.

    Returns the path to the selected file, or None if nothing recognizable
    was found (the archive gets extracted either way, in case a human wants
    to look through it manually).
    """
    extract_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(zip_path) as zf:
            # Guard against zip-slip: refuse to extract any entry that would
            # land outside extract_dir.
            for member in zf.namelist():
                target = (extract_dir / member).resolve()
                if not str(target).startswith(str(extract_dir.resolve())):
                    raise ValueError(f"Unsafe path in archive: {member}")
            zf.extractall(extract_dir)
    except (zipfile.BadZipFile, ValueError):
        return None

    candidates = []
    for path in extract_dir.rglob("*"):
        if not path.is_file():
            continue
        ext = path.suffix.lower().lstrip(".")
        if ext in EXTENSION_PRIORITY:
            candidates.append(path)

    if not candidates:
        return None

    def score(path: Path) -> tuple:
        ext = path.suffix.lower().lstrip(".")
        ext_rank = EXTENSION_PRIORITY.index(ext)
        name_lower = path.name.lower()
        has_good_hint = any(hint in name_lower for hint in GOOD_NAME_HINTS)
        has_bad_hint = any(hint in name_lower for hint in BAD_NAME_HINTS)
        size = path.stat().st_size
        # Lower ext_rank = higher priority extension (sorts first).
        # Prefer good-hint names, avoid bad-hint names, then prefer larger files.
        return (ext_rank, has_bad_hint, not has_good_hint, -size)

    candidates.sort(key=score)
    return candidates[0]


def _detect_from_ppd(filepath: Path) -> dict | None:
    try:
        text = filepath.read_text(errors="ignore")
    except OSError:
        return None

    fields = {}
    for line in text.splitlines()[:200]:  # PPD headers are always near the top
        line = line.strip()
        for key in ("*FileVersion:", "*Manufacturer:", "*ModelName:", "*NickName:"):
            if line.startswith(key):
                value = line[len(key):].strip().strip('"')
                fields[key.strip("*:")] = value

    if "FileVersion" in fields:
        return {
            "version": fields["FileVersion"],
            "method": "ppd_header",
            "detail": f"Read *FileVersion from the PPD header"
            + (f" ({fields.get('Manufacturer')} {fields.get('ModelName', '')})".rstrip() if fields.get("Manufacturer") else ""),
        }
    return None


def _detect_from_pe_version_resource(filepath: Path) -> dict | None:
    try:
        import pefile
    except ImportError:
        return None

    try:
        pe = pefile.PE(str(filepath), fast_load=True)
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
    except Exception:
        return None

    if not hasattr(pe, "FileInfo"):
        return None

    for file_info_list in pe.FileInfo:
        for entry in file_info_list:
            if hasattr(entry, "StringTable"):
                for st in entry.StringTable:
                    for k, v in st.entries.items():
                        key = k.decode(errors="ignore") if isinstance(k, bytes) else k
                        if key == "ProductVersion":
                            version = v.decode(errors="ignore") if isinstance(v, bytes) else v
                            return {
                                "version": version.strip(),
                                "method": "pe_version_resource",
                                "detail": "Read ProductVersion from the Windows executable's embedded version info",
                            }
    return None


def _detect_from_filename(filename: str) -> dict | None:
    match = FILENAME_VERSION_RE.search(filename)
    if match:
        return {
            "version": match.group(1),
            "method": "filename_pattern",
            "detail": f"Guessed from a version-shaped number in the filename ('{match.group(1)}')",
        }
    return None


def detect_version(filepath: Path, filename: str) -> dict:
    """
    Returns {"version": str|None, "method": str, "detail": str}.
    Tries the most reliable method for the file's extension first, then
    falls back to filename guessing so something is usually detected.
    """
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""

    if ext == "ppd":
        result = _detect_from_ppd(filepath)
        if result:
            return result

    if ext in ("exe", "msi", "dll"):
        result = _detect_from_pe_version_resource(filepath)
        if result:
            return result

    result = _detect_from_filename(filename)
    if result:
        return result

    return {"version": None, "method": "not_detected", "detail": "Could not detect a version automatically — enter it manually"}

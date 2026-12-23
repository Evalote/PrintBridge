"""
Works out what a Windows driver package can install, by reading its .inf files.

Windows installs a printer driver by the exact name its .inf declares (for
example "HP Universal Printing PCL 6"), separately for each processor type. An
uploaded package often declares many names, so the server lists them at upload
time and an admin picks one. Nothing in the package is ever executed here.

Format reference: Microsoft Learn, "INF Manufacturer section" and "INF Models
section". Operating system version limits in an .inf are not evaluated: if a
driver needs a newer Windows, Windows refuses it and the agent falls back.
"""

import hashlib
import re
import zipfile
from pathlib import Path, PurePosixPath

PRINTER_CLASS_GUID = "{4d36e979-e325-11ce-bfc1-08002be10318}"
MAX_INF_BYTES = 8 * 1024 * 1024
MAX_INF_FILES = 200

# An .inf section with no processor type only applies to 32-bit x86.
ARCHITECTURES = {"ntamd64": "x64", "ntarm64": "arm64", "ntx86": "x86", "nt": "x86", "": "x86"}

COMPANY_ENDING = re.compile(
    r",?\s+(inc|ltd|co|corp|corporation|company|industries|limited|gmbh|llc|k\.k)\.?,?$", re.IGNORECASE)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def is_safe_member(name: str) -> bool:
    """True if a zip entry stays inside the folder it is extracted to."""
    path = PurePosixPath(name.replace("\\", "/"))
    return not path.is_absolute() and ".." not in path.parts and ":" not in name


def windows_models(zip_path: Path) -> list[dict]:
    """[{"name": driver name, "arch": "x64"|"arm64"|"x86", "inf": path in zip}, ...]
    Empty when the file isn't a zip or holds no Windows printer driver."""
    models = []
    try:
        with zipfile.ZipFile(zip_path) as zf:
            entries = zf.infolist()
            if not all(is_safe_member(e.filename) for e in entries):
                return []
            infs = [e for e in entries
                    if e.filename.lower().endswith(".inf") and e.file_size <= MAX_INF_BYTES]
            for entry in infs[:MAX_INF_FILES]:
                for name, arch in parse_inf(decode(zf.read(entry))):
                    models.append({"name": name, "arch": arch, "inf": entry.filename})
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, ValueError):
        return []  # damaged, password-protected or unsupported compression
    return models


def inf_version(path: Path) -> str | None:
    """The driver's own version, from a line such as DriverVer=06/11/2026,2.3.0.0"""
    try:
        sections = _sections(decode(path.read_bytes()))
    except OSError:
        return None
    value = dict(map(_key_value, sections.get("version", []))).get("driverver", "")
    version = value.partition(",")[2].strip()
    return version if re.fullmatch(r"\d+(\.\d+){0,3}", version) else None


def vendor_and_name(zip_path: Path, models: list[dict]) -> tuple[str, str]:
    """A readable vendor and name for a package, taken from its .inf file."""
    vendor = ""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            sections = _sections(decode(zf.read(models[0]["inf"])))
        provider = dict(map(_key_value, sections.get("version", []))).get("provider", "")
        vendor = _unquote(_expander(sections)(provider)).strip()
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, ValueError, KeyError):
        pass
    if "%" in vendor or not vendor.isprintable():
        vendor = ""
    # "Brother Industries, Ltd." -> "Brother"
    while (short := COMPANY_ENDING.sub("", vendor)) and short != vendor:
        vendor = short

    names = list(dict.fromkeys(m["name"] for m in models))
    if len(names) == 1:
        return vendor, names[0]
    # Take what all the names start with, such as "HP Universal Printing" for the
    # PCL 6 and PS versions. The vendor alone would say too little.
    shared = " ".join(_shared_start([n.split() for n in names])).rstrip(" -,(/")
    if len(shared.split()) > max(1, len(vendor.split())):
        return vendor, shared
    return vendor, f"{vendor or shared or 'Windows'} printer driver ({len(names)} models)"


def _shared_start(lists: list[list[str]]) -> list[str]:
    shared = []
    for words in zip(*lists):
        if len(set(words)) > 1:
            break
        shared.append(words[0])
    return shared


def decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def parse_inf(text: str) -> list[tuple[str, str]]:
    """Returns the (driver name, architecture) pairs a printer .inf declares."""
    sections = _sections(text)
    version = dict(_key_value(line) for line in sections.get("version", []))
    is_printer = (version.get("class", "").strip('"').lower() == "printer"
                  or version.get("classguid", "").strip('"').lower() == PRINTER_CLASS_GUID)
    if not is_printer:
        return []

    expand = _expander(sections)
    found = {}  # a dict keeps the order and drops duplicates
    for line in sections.get("manufacturer", []):
        _key, value = _key_value(line)
        base, *decorations = [part.strip() for part in (value or line).split(",")]
        for decoration in decorations or [""]:
            arch = ARCHITECTURES.get(decoration.lower().split(".")[0])
            if not arch:
                continue
            section = _unquote(expand(base)) + (f".{decoration}" if decoration else "")
            for model_line in sections.get(section.lower(), []):
                name = _unquote(expand(_split_key(model_line)[0])).strip()
                # A name in {braces} is a shared part of other drivers, not a printer.
                if name and name.isprintable() and not name.startswith("{"):
                    found[(name, arch)] = None
    return list(found)


def _expander(sections: dict[str, list[str]]):
    """A function that fills in names such as %Company% from the [Strings] section."""
    strings = {}
    for section, lines in sections.items():
        # Plain [Strings] wins over translated ones such as [Strings.0407].
        if section == "strings" or section.startswith("strings."):
            for key, value in map(_key_value, lines):
                if section == "strings" or key not in strings:
                    strings[key] = _unquote(value)

    def expand(value: str) -> str:
        return re.sub(r"%([^%]+)%", lambda m: strings.get(m.group(1).strip().lower(), m.group(0)), value)
    return expand


def _sections(text: str) -> dict[str, list[str]]:
    sections, current = {}, None
    for line in re.sub(r"\\[ \t]*\r?\n", "", text).splitlines():
        line = _strip_comment(line).strip()
        if line.startswith("[") and "]" in line:
            current = sections.setdefault(line[1:line.index("]")].strip().lower(), [])
        elif line and current is not None:
            current.append(line)
    return sections


def _strip_comment(line: str) -> str:
    quoted = False
    for i, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif char == ";" and not quoted:
            return line[:i]
    return line


def _split_key(line: str) -> tuple[str, str]:
    """Splits on the first "=" outside quotes."""
    quoted = False
    for i, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif char == "=" and not quoted:
            return line[:i].strip(), line[i + 1:].strip()
    return line.strip(), ""


def _key_value(line: str) -> tuple[str, str]:
    key, value = _split_key(line)
    return key.lower(), value


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1].replace('""', '"')
    return value

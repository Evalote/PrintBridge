"""
Gets at a driver package inside a setup program made with Inno Setup, which
7-Zip can't open. Epson, for one, wraps its drivers this way: a self-extracting
.zip inside an Inno Setup program. The program is never run.

Only the packed data is used, not Inno Setup's own list of files, because the
list differs per version. So this finds an archive inside the program, but not
loose driver files, whose names are only in that list.

Nothing is unpacked here: the packed data is given a .xz header, so that 7-Zip
can unpack it in its separate, limited process (driver_upload.py).
"""

import mmap
import re
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, Iterator

SIGNATURE = b"Inno Setup Setup Data ("
CHUNK = b"zlb\x1a"  # in front of each piece of packed data
BLOCK = 0x10000
COPY_BYTES = 1024 * 1024
MAX_CHUNKS = 20_000  # there can be one per file
MAX_PROGRAMS = 10
CALL = re.compile(rb"[\xe8\xe9]")


def packed_data_as_xz(program: Path, target: Path, max_bytes: int) -> bool:
    """Writes the packed files to `target` as a .xz. False if this isn't an Inno
    Setup program, or one with another compression than its usual LZMA2."""
    with program.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if data.find(SIGNATURE) < 0:
            return False
        found, total = False, 0
        with target.open("wb") as out:
            start = data.find(CHUNK)
            for _attempt in range(MAX_CHUNKS):
                if start < 0:
                    break
                begin = start + len(CHUNK) + 1
                dictionary = data[begin - 1] if begin <= len(data) else 255
                end, unpacked = _measure_lzma2(data, begin) if dictionary <= 40 else (0, 0)
                if end:
                    total += unpacked
                    if total > max_bytes:
                        return False
                    _write_xz(out, data, begin, end, dictionary, unpacked)
                    found = True
                    start = end if data[end:end + len(CHUNK)] == CHUNK else -1  # they follow each other
                else:
                    start = data.find(CHUNK, begin)
        return found


def _measure_lzma2(data: mmap.mmap, pos: int) -> tuple[int, int]:
    """(where the LZMA2 data ends, its size once unpacked), or (0, 0) if it isn't
    LZMA2. Each part of it starts with its own sizes, so this needs no unpacking."""
    unpacked = 0
    try:
        while control := data[pos]:
            if control >= 0x80:
                unpacked += ((control & 0x1F) << 16) + (data[pos + 1] << 8) + data[pos + 2] + 1
                pos += 5 + (control >= 0xC0) + (data[pos + 3] << 8) + data[pos + 4] + 1
            elif control <= 2:
                size = (data[pos + 1] << 8) + data[pos + 2] + 1
                unpacked += size
                pos += 3 + size
            else:
                return 0, 0
    except IndexError:
        return 0, 0
    return (pos + 1, unpacked) if unpacked else (0, 0)


def _write_xz(out: BinaryIO, data: mmap.mmap, begin: int, end: int, dictionary: int, unpacked: int):
    """Format reference: https://tukaani.org/xz/xz-file-format.txt"""
    def with_crc(part: bytes) -> bytes:
        return part + struct.pack("<I", zlib.crc32(part))

    flags = b"\0\0"  # no checksum: Inno Setup keeps its own elsewhere, and the archive inside has one
    block_header = with_crc(bytes([2, 0, 0x21, 1, dictionary, 0, 0, 0]))
    out.write(b"\xfd7zXZ\0" + flags + struct.pack("<I", zlib.crc32(flags)) + block_header)
    for pos in range(begin, end, COPY_BYTES):
        out.write(data[pos:min(pos + COPY_BYTES, end)])
    size = end - begin
    out.write(bytes(-size % 4))
    index = b"\0" + _xz_number(1) + _xz_number(len(block_header) + size) + _xz_number(unpacked)
    index = with_crc(index + bytes(-len(index) % 4))
    footer = struct.pack("<I", len(index) // 4 - 1) + flags
    out.write(index + struct.pack("<I", zlib.crc32(footer)) + footer + b"YZ")


def _xz_number(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes(out) + bytes([value])


def programs_inside(unpacked: Path, target: Path) -> Iterator[Path]:
    """Writes each program found in the unpacked data to `target`, one at a time.
    All files are in there one after the other, without a mark in between, so a
    copy runs on to the end of the data."""
    limit = MAX_PROGRAMS
    with unpacked.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        for match in re.finditer(rb"MZ", data):
            start = match.start()
            if limit and _is_program(data, start):
                limit -= 1
                with target.open("wb") as out:
                    for pos in range(start, len(data), BLOCK):
                        out.write(_restore_calls(data[pos:pos + BLOCK], pos - start))
                _cut_after_zip(target)
                yield target


def _is_program(data: mmap.mmap, start: int) -> bool:
    header = data[start + 0x3C:start + 0x40]
    if len(header) < 4:
        return False
    pe = start + struct.unpack("<I", header)[0]
    return data[pe:pe + 4] == b"PE\0\0"


def _cut_after_zip(path: Path):
    """A .zip has its list of files at the end, where 7-Zip looks for it, so
    nothing may follow. The other archive types don't mind."""
    with path.open("r+b") as f:
        size = None
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            for match in re.finditer(rb"PK\x05\x06", data):
                record = data[match.start():match.start() + 22]
                if len(record) < 22:
                    break
                list_size, _offset, comment = struct.unpack("<IIH", record[12:])
                list_start = match.start() - list_size
                if list_size and list_start > 0 and data[list_start:list_start + 4] == b"PK\x01\x02":
                    size = min(match.start() + 22 + comment, len(data))
                    break
        if size:
            f.truncate(size)


def _restore_calls(block: bytes, offset: int) -> bytes:
    """Inno Setup changes the addresses in call and jump instructions of .exe files,
    because they pack better that way. It does so for every byte that looks like one
    (E8 or E9), which damages an archive inside unless it is turned back.
    This is how versions since 5.3.9 do it."""
    out = bytearray(block)
    last = len(out) - 4
    pos = 0
    while match := CALL.search(block, pos):
        pos = match.start()
        if pos >= last:
            break
        if out[pos + 4] in (0, 0xFF):
            address = int.from_bytes(out[pos + 1:pos + 4], "little") - (offset + pos + 5) & 0xFFFFFF
            out[pos + 1:pos + 4] = address.to_bytes(3, "little")
            if address & 0x800000:
                out[pos + 4] ^= 0xFF
        pos += 5
    return bytes(out)

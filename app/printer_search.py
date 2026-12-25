"""
Finds printers on the network, for the "Find printers" card on the Printers page.

The server tries the two ports that computers print through on every address an
admin asked for, and then asks whatever answered what it is (IPP, SNMP). This
also works from a Docker container, which announcements such as Bonjour don't
reach. Nothing is ever sent to port 9100: a printer would print it.

Everything a device answers is untrusted: it is limited in size and time here,
and must be escaped wherever it is shown.
"""

import errno
import http.client
import ipaddress
import os
import re
import socket
import ssl
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import printer_status

MAX_ADDRESSES = 1024
MAX_SUGGESTED = 3
RAW_PORT, IPP_PORT, SNMP_PORT = 9100, 631, 161
CONNECT_TIMEOUT = 1.5
ANSWER_TIMEOUT = 4
SNMP_TIMEOUT = 1
MAX_ANSWER = 256 * 1024
# Newer printers use the first one. The others are from before it was a standard.
IPP_PATHS = ("/ipp/print", "/ipp", "/ipp/port1")

_one_search_at_a_time = threading.Lock()


class SearchError(ValueError):
    """The message is for the admin."""


# ---------- Which addresses ----------

def parse_networks(text: str) -> list[str]:
    """The addresses in "192.168.1.0/24, 10.0.0.5, 10.0.1.20-60"."""
    found = {}
    for part in filter(None, re.split(r"[,;\s]+", re.sub(r"\s*-\s*", "-", text))):
        try:
            first, dash, last = part.partition("-")
            if dash:
                start = ipaddress.IPv4Address(first)
                end = ipaddress.IPv4Address(last if "." in last else f"{first.rpartition('.')[0]}.{last}")
                if end < start:
                    raise ValueError
                size, addresses = int(end) - int(start) + 1, (start + i for i in range(int(end) - int(start) + 1))
            else:
                network = ipaddress.IPv4Network(part, strict=False)
                size, addresses = network.num_addresses, network.hosts()
        except ValueError:
            raise SearchError(f'"{part[:60]}" isn\'t a network. Use a form such as 192.168.1.0/24 or 192.168.1.10-60.')
        if size > MAX_ADDRESSES:
            raise SearchError(f"{part} is too large. Search at most {MAX_ADDRESSES:,} addresses at a time, such as 192.168.1.0/24.")
        for address in addresses:
            if not address.is_private:
                raise SearchError(f"{address} is on the internet. Only private networks, such as 192.168.1.0/24, can be searched.")
            found[address] = None
        if len(found) > MAX_ADDRESSES:
            raise SearchError(f"Search at most {MAX_ADDRESSES:,} addresses at a time.")
    if not found:
        raise SearchError("Enter the network to search, such as 192.168.1.0/24.")
    return [str(address) for address in found]


def in_container() -> bool:
    return any(os.path.exists(path) for path in ("/.dockerenv", "/run/.containerenv"))


def own_address() -> str | None:
    """This computer's address on its main network. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def suggest_networks(hosts: list[str | None]) -> str:
    """The networks that these hosts are on, to start the search field with.
    The first ones count most. Host names and internet addresses are skipped.

    In a container, the server's own network holds only containers, so there
    the address in the admin's browser is the best clue."""
    own = own_address()
    own_network = ipaddress.ip_network(f"{own}/16", strict=False) if own else None
    networks = {}
    for host in [*hosts, None if in_container() else own]:
        try:
            address = ipaddress.IPv4Address(host or "")
        except ValueError:
            continue
        if not address.is_private or address.is_loopback or address.is_link_local or address.is_unspecified:
            continue
        if in_container() and own_network and address in own_network:
            continue
        # A guess: nearly all small networks have this size, and the field can be changed.
        networks[str(ipaddress.ip_network(f"{address}/24", strict=False))] = None
    return ", ".join(list(networks)[:MAX_SUGGESTED])


# ---------- Searching ----------

def port_is_open(address: str, port: int) -> bool | None:
    """None if the server has no connection to that network at all."""
    try:
        socket.create_connection((address, port), timeout=CONNECT_TIMEOUT).close()
        return True
    except OSError as e:
        return None if e.errno == errno.ENETUNREACH else False


def search(networks: str, known: list[dict]) -> dict:
    """`known` are the printers that PrintBridge already has."""
    addresses = parse_networks(networks)
    if not _one_search_at_a_time.acquire(blocking=False):
        raise SearchError("A search is already running. Try again in a moment.")
    try:
        with ThreadPoolExecutor(max_workers=128) as pool:
            known_hosts = pool.submit(hosts_of, known)
            targets = [(a, port) for a in addresses for port in (RAW_PORT, IPP_PORT)]
            results = dict(zip(targets, pool.map(lambda t: port_is_open(*t), targets)))
            answered = [a for a in addresses if results[a, RAW_PORT] or results[a, IPP_PORT]]
            found = [p for p in pool.map(lambda a: identify(a, results[a, RAW_PORT], results[a, IPP_PORT]), answered) if p]
            for printer in found:
                printer["added_as"] = known_hosts.result().get(printer["address"])
    finally:
        _one_search_at_a_time.release()
    return {"printers": sorted(found, key=lambda p: not p["identified"]),
            "searched": len(addresses),
            "unreachable": all(r is None for r in results.values())}


def hosts_of(printers: list[dict]) -> dict:
    """The printers' names by IP address."""
    hosts = {}
    for printer in printers:
        places = printer_status.places_to_try((printer["printer_uri"] or "").strip())
        if places:
            hosts.setdefault(places[0], printer["name"])

    def resolve(host):
        try:
            return socket.gethostbyname(host)
        except (OSError, UnicodeError):
            return None
    with ThreadPoolExecutor(max_workers=16) as pool:
        return {address: hosts[host] for host, address in zip(hosts, pool.map(resolve, hosts)) if address}


def identify(address: str, raw_open: bool, ipp_open: bool) -> dict | None:
    """What answered at this address, or None if it isn't a printer."""
    ipp = ask_ipp(address) if ipp_open else None
    snmp = ask_snmp(address)
    if not (ipp or raw_open):
        return None  # for example a computer that shares its printers, or a web server
    about = {**(snmp or {}), **{k: v for k, v in (ipp or {}).items() if v}}
    model = about.get("model", "")
    kind = guess_kind(f"{model} {about.get('device_id', '')}")
    # Label printers print only what arrives on port 9100 (see LABEL_KINDS in the agent).
    if ipp and not (kind != "office" and raw_open):
        uri = f"ipp://{address}{'' if IPP_PORT == 631 else f':{IPP_PORT}'}{ipp['path']}"
    else:
        uri = f"socket://{address}:{RAW_PORT}"
    return {"address": address, "printer_uri": uri, "identified": bool(ipp or snmp), "model": model, "kind": kind,
            "name": about.get("name") or model or f"Printer {address}", "location": about.get("location", ""),
            # The Windows client always prints through this port.
            "raw_port_open": bool(raw_open)}


def clean(value: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:100]


def guess_kind(text: str) -> str:
    """One of PrinterKind in main.py. The admin sees it and can change it."""
    for kind, pattern in (
            ("zpl", r"\bZPL|\bZTC\b"), ("cpcl", r"\bCPCL\b"),
            ("epl", r"\bEPL2\b"),  # not EPL alone: Epson has laser printers named EPL-5800
            ("zpl", r"\bZebra\b"),
            ("label", r"\b(TSC|SATO|Godex|Bixolon|DYMO|Star (Micronics|TSP)|TM-[TLUPm]\d|QL-\d|TD-\d|Citizen C[TL])")):
        if re.search(pattern, text, re.IGNORECASE):
            return kind
    return "office"


def model_from_device_id(device_id: str) -> str:
    """Such as "MFG:Brother;CMD:PJL,PCL;MDL:MFC-L2900DW series;"."""
    fields = {}
    for part in device_id.split(";"):
        key, colon, value = part.partition(":")
        if colon:
            fields.setdefault(key.strip().upper(), value.strip())
    maker = fields.get("MFG") or fields.get("MANUFACTURER", "")
    model = fields.get("MDL") or fields.get("MODEL", "")
    maker = {"hewlett-packard": "HP", "zebra technologies": "Zebra"}.get(maker.lower(), maker)
    return clean(model if not model or model.lower().startswith(maker.lower()) else f"{maker} {model}")


# ---------- IPP: what most printers since about 2010 speak ----------

IPP_ATTRIBUTES = ("printer-make-and-model", "printer-dns-sd-name", "printer-info", "printer-location", "printer-device-id")


def ipp_attribute(tag: int, name: str, *values: str | int) -> bytes:
    """One attribute. Only the first value of a list has the name."""
    out = b""
    for i, value in enumerate(values):
        name_bytes = b"" if i else name.encode()
        value = struct.pack(">i", value) if isinstance(value, int) else value.encode()
        out += struct.pack(">BH", tag, len(name_bytes)) + name_bytes + struct.pack(">H", len(value)) + value
    return out


def ipp_request(uri: str, operation: int = 0x000B, more: bytes = b"", questions: tuple = IPP_ATTRIBUTES) -> bytes:
    """By default a Get-Printer-Attributes request (RFC 8011)."""
    return (struct.pack(">BBHIB", 1, 1, operation, 1, 0x01)
            + ipp_attribute(0x47, "attributes-charset", "utf-8")
            + ipp_attribute(0x48, "attributes-natural-language", "en")
            + ipp_attribute(0x45, "printer-uri", uri) + more
            + ipp_attribute(0x44, "requested-attributes", *questions)
            + b"\x03")


def read_ipp(data: bytes) -> tuple[int, dict[str, list[str | int | bytes]]] | None:
    """The status and every attribute in an answer, or None if it can't be read."""
    try:
        version, _, status, _ = struct.unpack_from(">BBHI", data)
        if version not in (1, 2):
            return None
        attributes, values, position = {}, [], 8
        while data[position] != 0x03:
            tag = data[position]
            position += 1
            if tag < 0x10:
                values = []  # the start of a group
                continue
            length, = struct.unpack_from(">H", data, position)
            name = data[position + 2:position + 2 + length].decode("ascii", "replace")
            position += 2 + length
            length, = struct.unpack_from(">H", data, position)
            value = data[position + 2:position + 2 + length]
            position += 2 + length
            if name:  # without one, this is another value of the same attribute
                values = []
                attributes.setdefault(name, values)
            if tag in (0x35, 0x36) and len(value) >= 2:  # these start with a language
                value = value[4 + struct.unpack_from(">H", value)[0]:]
            if tag in (0x21, 0x23) and len(value) == 4:
                values.append(struct.unpack(">i", value)[0])
            elif tag in (0x35, 0x36) or 0x41 <= tag <= 0x49:
                values.append(value.decode("utf-8", "replace"))
            elif tag == 0x32:  # a resolution
                values.append(value)
        return status, attributes
    except (struct.error, IndexError):
        return None


def parse_ipp(data: bytes) -> dict | None:
    """The texts in an answer about a printer, or None if it isn't a success."""
    answer = read_ipp(data)
    if not answer or answer[0] >= 0x0100:
        return None
    return {name: values[0] for name, values in answer[1].items() if values and isinstance(values[0], str)}


def post_ipp(address: str, path: str, encrypted: bool, request: bytes | None = None, port: int | None = None,
             timeout: float | None = None) -> bytes:
    """The answer, or nothing if the printer refused the request before reading it as IPP."""
    port, timeout = port or IPP_PORT, timeout or ANSWER_TIMEOUT
    if encrypted:
        # Printers have certificates they made themselves, and old ones only
        # know old encryption. Nothing secret is sent, so that is fine here.
        context = ssl.create_default_context()
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        context.set_ciphers("DEFAULT:@SECLEVEL=0")
        connection = http.client.HTTPSConnection(address, port, timeout=timeout, context=context)
    else:
        connection = http.client.HTTPConnection(address, port, timeout=timeout)

    def hang_up():
        # The timeout starts again with every byte, so a device that answers
        # very slowly could hold up the search forever.
        try:
            connection.sock.shutdown(socket.SHUT_RDWR)
        except (AttributeError, OSError):
            pass
    timer = threading.Timer(timeout, hang_up)
    timer.daemon = True
    try:
        timer.start()
        connection.request("POST", path, request or ipp_request(f"ipp://{address}:{port}{path}"),
                           {"Content-Type": "application/ipp"})
        response = connection.getresponse()
        return response.read(MAX_ANSWER) if response.status == 200 else b""
    finally:
        timer.cancel()
        connection.close()


def ask_ipp(address: str) -> dict | None:
    deadline = time.monotonic() + 2 * ANSWER_TIMEOUT
    for encrypted in (False, True):
        for path in IPP_PATHS:
            if time.monotonic() > deadline:
                return None
            try:
                answer = parse_ipp(post_ipp(address, path, encrypted))
            except TimeoutError:
                return None
            except (OSError, http.client.HTTPException, ValueError):
                break  # this port may only accept encrypted connections
            if answer:
                device_id = answer.get("printer-device-id", "")
                # Many add part of their hardware address: "HP LaserJet M404 [1A2B3C]".
                name = re.sub(r"\s*[\[(][0-9A-Fa-f]{6,12}[\])]$", "",
                              clean(answer.get("printer-dns-sd-name") or answer.get("printer-info", "")))
                return {"path": path, "name": name, "device_id": device_id,
                        "model": clean(answer.get("printer-make-and-model", "")) or model_from_device_id(device_id),
                        "location": clean(answer.get("printer-location", ""))}
    return None


# ---------- SNMP: older office printers, and label printers ----------

DEVICE_TYPE, IS_PRINTER = "1.3.6.1.2.1.25.3.2.1.2.1", "1.3.6.1.2.1.25.3.1.5"
DESCRIPTION = "1.3.6.1.2.1.25.3.2.1.3.1"
LOCATION = "1.3.6.1.2.1.1.6.0"
ZEBRA_MODEL = "1.3.6.1.4.1.10642.1.1.0"
DEVICE_IDS = ("1.3.6.1.4.1.2699.1.2.1.2.1.1.3.1",  # the standard one
              "1.3.6.1.4.1.11.2.3.9.1.1.7.0")  # HP, and makers that copied it
SNMP_QUESTIONS = (DEVICE_TYPE, DESCRIPTION, LOCATION, ZEBRA_MODEL, *DEVICE_IDS)


def ber(tag: int, content: bytes) -> bytes:
    size = len(content)
    return bytes([tag]) + (bytes([size]) if size < 128 else b"\x82" + struct.pack(">H", size)) + content


def encode_oid(oid: str) -> bytes:
    first, second, *rest = map(int, oid.split("."))
    out = bytearray([first * 40 + second])
    for number in rest:
        groups = [number & 0x7F]
        while number := number >> 7:
            groups.append(number & 0x7F | 0x80)
        out += bytes(reversed(groups))
    return bytes(out)


def snmp_request(number: int, oid: str) -> bytes:
    """A version 1 question. Every printer with SNMP knows that version, and
    asking for one thing at a time keeps a missing one from spoiling the rest."""
    question = ber(0x30, ber(0x30, ber(0x06, encode_oid(oid)) + b"\x05\x00"))
    pdu = ber(0xA0, ber(0x02, bytes([number])) + b"\x02\x01\x00" * 2 + question)
    return ber(0x30, b"\x02\x01\x00" + ber(0x04, b"public") + pdu)


def read_ber(data: bytes) -> tuple[int, bytes, bytes]:
    """The tag and content of the first item, and what comes after it."""
    tag, size, start = data[0], data[1], 2
    if size & 0x80:
        start += size & 0x7F
        size = int.from_bytes(data[2:start], "big")
    if len(data) < start + size:
        raise IndexError("incomplete")
    return tag, data[start:start + size], data[start + size:]


def parse_snmp(data: bytes) -> tuple[int, bytes | None]:
    """The number of the question, and the answer if there is one."""
    _, message, _ = read_ber(data)
    _, _version, rest = read_ber(message)
    _, _community, rest = read_ber(rest)
    tag, pdu, _ = read_ber(rest)
    if tag != 0xA2:
        raise ValueError("not an answer")
    _, number, rest = read_ber(pdu)
    _, error, rest = read_ber(rest)
    _, _index, rest = read_ber(rest)
    _, variables, _ = read_ber(rest)
    if any(error):
        return int.from_bytes(number, "big"), None
    _, variable, _ = read_ber(variables)
    _, _oid, rest = read_ber(variable)
    tag, value, _ = read_ber(rest)
    return int.from_bytes(number, "big"), value if tag in (0x04, 0x06) else None


def ask_snmp(address: str) -> dict | None:
    """What a printer says about itself, or None if this isn't one."""
    answers, waiting = {}, dict(enumerate(SNMP_QUESTIONS, 1))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((address, SNMP_PORT))
            for _attempt in range(2):  # packets can get lost
                for number, oid in waiting.items():
                    s.send(snmp_request(number, oid))
                deadline = time.monotonic() + SNMP_TIMEOUT
                while waiting and (left := deadline - time.monotonic()) > 0:
                    s.settimeout(left)
                    try:
                        number, value = parse_snmp(s.recv(4096))
                    except TimeoutError:
                        break
                    except (IndexError, ValueError):
                        continue
                    if number in waiting:
                        answers[waiting.pop(number)] = value
                if not waiting:
                    break
        except OSError:
            pass  # nothing listens there
    text = {oid: value.decode("utf-8", "replace") for oid, value in answers.items() if value}
    device_id = next((text[oid] for oid in DEVICE_IDS if oid in text), "")
    zebra = clean(text.get(ZEBRA_MODEL, ""))
    if zebra and "zebra" not in zebra.lower():
        zebra = f"Zebra {zebra.removeprefix('ZTC ')}"
    if not (device_id or zebra or answers.get(DEVICE_TYPE) == encode_oid(IS_PRINTER)):
        return None  # for example a server that uses port 9100 for something else
    return {"model": zebra or model_from_device_id(device_id) or clean(text.get(DESCRIPTION, "")),
            "device_id": device_id, "location": clean(text.get(LOCATION, ""))}

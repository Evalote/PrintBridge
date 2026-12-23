#!/usr/bin/env bash
# End-to-end: start a throwaway server and a virtual IPP printer, let the REAL
# agent install it as a REAL CUPS queue, print a page, and check that the page
# reached the printer and the job was reported to the server.
# Requires: cupsd and avahi-daemon running, ippeveprinter (package
# cups-ipp-utils), rights to use lpadmin, and the venv from `make setup`.
set -euo pipefail
PORT=${PORT:-8899}; PRINTER_PORT=${PRINTER_PORT:-8898}
DATA=$(mktemp -d); BASE=http://127.0.0.1:$PORT; PIDS=()
PY=${PY:-.venv/bin/python}
cleanup() {
  kill "${PIDS[@]}" 2>/dev/null || true
  lpadmin -x PB_E2E 2>/dev/null || true
  lpadmin -x PB_Label 2>/dev/null || true
  rm -rf "$DATA"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; tail -n 20 "$DATA"/*.log >&2; exit 1; }
wait_for() { for _ in $(seq 60); do "$@" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1; }

mkdir "$DATA/spool"
PRINTBRIDGE_DATA_DIR=$DATA $PY -m uvicorn app.main:app --port "$PORT" >"$DATA/server.log" 2>&1 & PIDS+=($!)
ippeveprinter -k -p "$PRINTER_PORT" -d "$DATA/spool" "PB E2E $$" >"$DATA/printer.log" 2>&1 & PIDS+=($!)
URI=ipp://127.0.0.1:$PRINTER_PORT/ipp/print
wait_for curl -fs "$BASE/api/printers" || fail "server did not start"
wait_for ipptool -q "$URI" get-printer-attributes.test || fail "virtual printer did not start"

CODE=$(curl -fsS -X POST "$BASE/api/printers" -H 'content-type: application/json' \
  -d "{\"name\":\"PB E2E\",\"printer_uri\":\"$URI\"}" | $PY -c 'import sys,json;print(json.load(sys.stdin)["quick_code"])')
PYTHONUNBUFFERED=1 $PY agent/printbridge_agent.py --server "$BASE" --code "$CODE" --device-name e2e-box \
  --watch-jobs --interval 1 >"$DATA/agent.log" 2>&1 & PIDS+=($!)

wait_for lpstat -p PB_E2E || fail "queue PB_E2E was not created"
echo "OK: queue PB_E2E exists"
wait_for grep -q "driverless IPP Everywhere" "$DATA/agent.log" || fail "agent did not use IPP Everywhere"
echo "OK: installed driverless"
curl -fsS "$BASE/api/devices" | grep -q e2e-box || fail "device not recorded"
echo "OK: device recorded on server"

echo "PrintBridge end-to-end test page" | lp -d PB_E2E >/dev/null
printed() { [ -n "$(find "$DATA/spool" -type f -size +0)" ]; }
wait_for printed || fail "nothing reached the printer"
echo "OK: page reached the printer"
reported() { curl -fsS "$BASE/api/print-jobs" | grep -q PB_E2E; }
wait_for reported || fail "job was not reported to the server"
echo "OK: job reported to the server"

# A label printer: a stand-in that only records what arrives on its raw port.
LABEL_PORT=${LABEL_PORT:-8897}
$PY - "$LABEL_PORT" "$DATA/label.out" <<'EOF' >"$DATA/label.log" 2>&1 & PIDS+=($!)
import socket, sys
listener = socket.create_server(("127.0.0.1", int(sys.argv[1])))
while True:
    connection, _ = listener.accept()
    with connection, open(sys.argv[2], "ab") as out:
        while data := connection.recv(65536):
            out.write(data)
EOF
CODE=$(curl -fsS -X POST "$BASE/api/printers" -H 'content-type: application/json' \
  -d "{\"name\":\"PB Label\",\"kind\":\"zpl\",\"printer_uri\":\"127.0.0.1:$LABEL_PORT\"}" | $PY -c 'import sys,json;print(json.load(sys.stdin)["quick_code"])')
$PY agent/printbridge_agent.py --server "$BASE" --code "$CODE" --device-name e2e-box >"$DATA/label-agent.log" 2>&1 || fail "label printer was not added"
grep -q "ZPL label driver" "$DATA/label-agent.log" || fail "agent did not use the label driver"
echo "PrintBridge label" | lp -d PB_Label >/dev/null
label_printed() { grep -aq '^\^XZ' "$DATA/label.out"; }
wait_for label_printed || fail "no ZPL reached the label printer"
echo "OK: a document reached the label printer as ZPL"
printf '^XA^FDsent by a program^FS^XZ\n' | lp -d PB_Label -o raw >/dev/null
raw_printed() { grep -aqF '^XA^FDsent by a program^FS^XZ' "$DATA/label.out"; }
wait_for raw_printed || fail "ZPL from a program was changed"
echo "OK: ZPL from a program arrived unchanged"

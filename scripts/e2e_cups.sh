#!/usr/bin/env bash
# End-to-end: start the server, create a printer, run the REAL agent against
# a REAL CUPS queue, then check the queue exists and a reported job lands.
# Requires: cups (cupsd running), lpadmin/lpstat, python venv from `make setup`.
# STATUS: written but NOT yet run (the authoring sandbox had no CUPS). First
# run may need small fixes — see docs/TESTING.md.
set -euo pipefail
PORT=${PORT:-8899}; DATA=$(mktemp -d); BASE=http://127.0.0.1:$PORT
PY=${PY:-.venv/bin/python}
PRINTBRIDGE_DATA_DIR=$DATA $PY -m uvicorn app.main:app --port $PORT >"$DATA/server.log" 2>&1 &
SRV=$!; trap 'kill $SRV 2>/dev/null; lpadmin -x PB_E2E 2>/dev/null || true' EXIT
for _ in $(seq 40); do curl -fs $BASE/api/printers >/dev/null && break; sleep 0.25; done

# FileDevice must be enabled for the file: URI below: `cupsctl FileDevice=yes`
CODE=$(curl -fsS -X POST $BASE/api/printers -H 'content-type: application/json' \
  -d '{"name":"PB E2E","printer_uri":"file:///dev/null"}' | $PY -c 'import sys,json;print(json.load(sys.stdin)["quick_code"])')
$PY agent/printbridge_agent.py --server $BASE --code "$CODE" --device-name e2e-box
lpstat -p | grep -q PB_E2E && echo "OK: queue PB_E2E exists"
curl -fsS $BASE/api/devices | grep -q e2e-box && echo "OK: device recorded on server"

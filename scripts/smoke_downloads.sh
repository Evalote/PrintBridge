#!/usr/bin/env bash
# Tests the downloadable Linux programs on this distribution, without Python:
# the server starts and keeps its data, and the agent adds a printer to CUPS.
# Run as root on a disposable machine or container that has CUPS and curl:
#     bash scripts/smoke_downloads.sh <server program> <client program>
set -euo pipefail
SERVER=$(realpath "$1"); AGENT=$(realpath "$2")
PORT=${PORT:-8897}; BASE=http://127.0.0.1:$PORT; DATA=$(mktemp -d); export HOME=$DATA
unset XDG_DATA_HOME XDG_CONFIG_HOME PRINTBRIDGE_DATA_DIR
SERVER_PID=""
cleanup() { [ -z "$SERVER_PID" ] || kill "$SERVER_PID" 2>/dev/null || true; lpadmin -x PB_Smoke 2>/dev/null || true; rm -rf "$DATA"; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; tail -n 30 "$DATA"/*.log >&2; exit 1; }
wait_for() { for _ in $(seq 60); do "$@" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1; }
start_server() {
  "$SERVER" --host 127.0.0.1 --port "$PORT" >>"$DATA/server.log" 2>&1 & SERVER_PID=$!
  wait_for curl -fs "$BASE/api/printers" || fail "the server did not start"
}

"$SERVER" --version; "$AGENT" --version
lpstat -r 2>/dev/null | grep -q "is running" || cupsd
wait_for sh -c 'lpstat -r | grep -q "is running"' || fail "CUPS did not start"

start_server
# Not piped into grep -q: that stops reading early, and then curl reports an error on a long page.
curl -fsS "$BASE/" -o "$DATA/page.html" && grep -q "Version " "$DATA/page.html" || fail "the console page is broken"
grep -q "Asia/Tokyo" "$DATA/page.html" || fail "the list of time zones is missing"
curl -fsS "$BASE/static/style.css" >/dev/null || fail "the console's stylesheet is missing"
CODE=$(curl -fsS -X POST "$BASE/api/printers" -H 'content-type: application/json' \
  -d '{"name":"PB Smoke","printer_uri":"socket://127.0.0.1:9100"}' | grep -oE '"quick_code": ?"[^"]+"' | cut -d'"' -f4)
echo "OK: the server runs"
curl -fsS -F "file=@$(dirname "$0")/../tests/packages/driver.7z" "$BASE/api/drivers" | grep -q "PrintBridge Test Driver" \
  || fail "the server can't open a .7z driver package"
echo "OK: the server opens a .7z driver package"

"$AGENT" --server "$BASE" --code "$CODE" --device-name smoke-box 2>&1 | tee "$DATA/agent.log" || fail "the agent failed"
lpstat -p PB_Smoke || fail "the printer is not in CUPS"
echo "OK: the agent added the printer"

# CUPS shares its own queues over IPP, so it can stand in for a printer.
curl -fsS -X POST "$BASE/api/printers" -H 'content-type: application/json' \
  -d '{"name":"Test page","printer_uri":"ipp://127.0.0.1:631/printers/PB_Smoke"}' -o "$DATA/printer.json"
ID=$(grep -oE '"id": ?[0-9]+' "$DATA/printer.json" | grep -oE '[0-9]+')
curl -sS -X POST "$BASE/api/printers/$ID/test-page" -o "$DATA/test-page.json"
grep -qE "accepted the page|has the page|page is printed" "$DATA/test-page.json" || fail "no test page: $(cat "$DATA/test-page.json")"
echo "OK: the server prints a test page"

kill "$SERVER_PID"; wait "$SERVER_PID" 2>/dev/null || true
start_server
curl -fsS "$BASE/api/devices" | grep -q smoke-box || fail "the server lost its data after a restart"
echo "OK: the data is still there after a restart"

post() { curl -fsS -b "$DATA/cookies" -c "$DATA/cookies" -X "$1" "$BASE$2" -H 'content-type: application/json' -d "$3" -o /dev/null; }
post POST /api/users '{"username":"admin","password":"smoke-test-1"}'
post POST /auth/login/local '{"username":"admin","password":"smoke-test-1"}'
post PUT /api/settings/https '{"addresses":"192.168.1.10"}' || fail "HTTPS can't be turned on"
curl -fsS "$BASE/certificate.crt" -o "$DATA/ca.crt"
curl -fsS --cacert "$DATA/ca.crt" "${BASE/http:/https:}/login" -o /dev/null || fail "HTTPS doesn't work"
"$AGENT" --server "$BASE" --code "$CODE" --device-name smoke-box 2>&1 | tee "$DATA/agent.log" || fail "the agent failed"
grep -q "connection is encrypted" "$DATA/agent.log" || fail "the agent didn't switch to HTTPS"
echo "OK: the agent switched to HTTPS"

# Any answer will do. This only checks that HTTPS certificates are found.
"$AGENT" --server https://example.com --code AAAAAA >"$DATA/https.log" 2>&1 || true
! grep -qi certificate "$DATA/https.log" || fail "HTTPS certificates are not trusted"
cat "$DATA/https.log"
echo "PASSED on $(. /etc/os-release && echo "$PRETTY_NAME")"

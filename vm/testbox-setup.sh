#!/usr/bin/env bash
# Turn a fresh Ubuntu 24.04 machine into a PrintBridge test box: the server in
# Docker, CUPS, and virtual printers that save what they print. Safe to run
# again; the `pb-update` command it installs does so. Test networks only.
# See docs/TEST_VM.md.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo." >&2; exit 1; }

APP=$(cd "$(dirname "$0")/.." && pwd)
OUT=/var/lib/printbridge-testbox
export DEBIAN_FRONTEND=noninteractive

apt-get update -q
apt-get install -y -q docker.io docker-compose-v2 git curl make python3-venv socat \
  cups cups-client cups-ipp-utils avahi-daemon
systemctl enable --now docker cups avahi-daemon

# ---------- virtual printers ----------
id pbprinter >/dev/null 2>&1 || useradd --system --home-dir "$OUT" --shell /usr/sbin/nologin pbprinter
install -d -o pbprinter -g pbprinter "$OUT" "$OUT/ipp" "$OUT/raw"
rm -f "$OUT/ready.txt"

cat > /usr/local/bin/pb-save-raw-job <<SCRIPT
#!/bin/sh
file="$OUT/raw/job-\$(date +%Y%m%d-%H%M%S)-\$\$.prn"
cat > "\$file"
# The server's online check connects without sending anything.
[ -s "\$file" ] || rm "\$file"
SCRIPT
chmod 755 /usr/local/bin/pb-save-raw-job

# unit NAME DESCRIPTION COMMAND
unit() {
  cat > "/etc/systemd/system/$1.service" <<UNIT
[Unit]
Description=PrintBridge test box: $2
After=network-online.target avahi-daemon.service
Wants=network-online.target avahi-daemon.service

[Service]
User=pbprinter
ExecStart=$3
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
}
unit pb-ipp-printer "virtual IPP printer" \
  "/usr/sbin/ippeveprinter -2 -k -f application/pdf,image/jpeg,image/pwg-raster -p 8631 -d $OUT/ipp \"PrintBridge Virtual Printer\""
unit pb-raw-printer "virtual raw printer" \
  "/usr/bin/socat -u TCP-LISTEN:9100,reuseaddr,fork EXEC:/usr/local/bin/pb-save-raw-job"
unit pb-output "printed files in the browser" \
  "/usr/bin/python3 -m http.server 8088 --directory $OUT"
# "Find printers" looks for IPP printers on the usual port, 631. CUPS has that
# port only on 127.0.0.1, so it is free on the VM's own address. The + lets this
# one command use a port below 1024.
IP=$(ip -4 route get 1.1.1.1 | grep -oP 'src \K[0-9.]+')
unit pb-ipp-usual-port "virtual IPP printer on port 631" \
  "+/usr/bin/socat TCP-LISTEN:631,bind=$IP,reuseaddr,fork TCP:127.0.0.1:8631"
systemctl daemon-reload
systemctl enable pb-ipp-printer pb-raw-printer pb-output pb-ipp-usual-port
systemctl restart pb-ipp-printer pb-raw-printer pb-output pb-ipp-usual-port

# ---------- PrintBridge ----------
cat > /usr/local/bin/pb-update <<SCRIPT
#!/usr/bin/env bash
# pb-update            update to the newest code of the current branch
# pb-update <branch>   switch to another branch
set -euo pipefail
[ "\$(id -u)" = 0 ] || exec sudo "\$0" "\$@"
cd "$APP"
REF=\${1:-\$(git rev-parse --abbrev-ref HEAD)}
git fetch origin "\$REF"
git checkout -B "\$REF" FETCH_HEAD
exec bash vm/testbox-setup.sh
SCRIPT
chmod 755 /usr/local/bin/pb-update

cd "$APP"
docker compose up -d --build
for _ in $(seq 60); do curl -fs -o /dev/null http://127.0.0.1:8000/ && break; sleep 1; done
curl -fsS -o /dev/null http://127.0.0.1:8000/

# Add the virtual printers once. This works only while no login exists yet.
if PRINTERS=$(curl -fs http://127.0.0.1:8000/api/printers); then
  add_printer() {
    grep -qF "\"$1\"" <<<"$PRINTERS" || curl -fsS -o /dev/null http://127.0.0.1:8000/api/printers \
      -H 'content-type: application/json' \
      -d "{\"name\":\"$1\",\"location\":\"Test VM\",\"printer_uri\":\"$2\"}"
  }
  add_printer "Virtual IPP" "ipp://$IP:8631/ipp/print"
  add_printer "Virtual RAW" "socket://$IP:9100"
else
  echo "A login is set up, so the printers were left as they are."
fi

# Only report ready when the virtual printers really answer.
ipp_ready() { ipptool -q ipp://127.0.0.1:8631/ipp/print get-printer-attributes.test >/dev/null 2>&1; }
for _ in $(seq 30); do ipp_ready && break; sleep 1; done
ipp_ready || { echo "The virtual IPP printer did not start: journalctl -u pb-ipp-printer" >&2; exit 1; }
systemctl is-active --quiet pb-raw-printer pb-output

date > "$OUT/ready.txt"
echo "PrintBridge: http://$IP:8000   Printed output: http://$IP:8088"

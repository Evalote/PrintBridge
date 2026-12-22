#!/usr/bin/env bash
# Create a disposable PrintBridge test VM. Run this on the Proxmox host, as root.
#
#   bash proxmox-create.sh                      # defaults, builds the main branch
#   REF=my-branch bash proxmox-create.sh        # test another branch
#   SSH_KEY=~/my-key.pub VMID=950 STORAGE=local-zfs bash proxmox-create.sh
#
# It downloads the official Ubuntu 24.04 cloud image, creates one new VM and lets
# cloud-init run vm/testbox-setup.sh inside it. Existing VMs and Proxmox settings
# are not changed. See docs/TEST_VM.md.
set -euo pipefail

NAME=${NAME:-printbridge-test}
REPO=${REPO:-https://github.com/Evalote/PrintBridge.git}
REF=${REF:-main}
BRIDGE=${BRIDGE:-vmbr0}
MEMORY=${MEMORY:-4096}   # MB
CORES=${CORES:-2}
DISK=${DISK:-24G}
SSH_KEY=${SSH_KEY:-}     # path to a public key; without one, log in on the VM console
ISO_STORAGE=${ISO_STORAGE:-local}
WAIT_MINUTES=${WAIT_MINUTES:-20}
IMAGE_URL=https://cloud-images.ubuntu.com/noble/current
IMAGE_FILE=noble-server-cloudimg-amd64.img

die() { echo "Error: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run this as root on the Proxmox host."
for tool in qm pvesm pvesh genisoimage openssl curl; do
  command -v "$tool" >/dev/null || die "'$tool' not found. This script runs on the Proxmox host, not inside a VM."
done
# These values are written into the VM's setup file, so keep them to plain characters.
[[ $NAME =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$ ]] || die "NAME may only use letters, digits and dashes."
[[ $REF =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || die "REF is not a plain branch or tag name."
[[ $REPO =~ ^https://[A-Za-z0-9._/-]+$ ]] || die "REPO must be a plain https:// address."
KEYS=
if [ -n "$SSH_KEY" ]; then
  KEYS=$(grep -E '^(ssh|ecdsa|sk)-' "$SSH_KEY") || die "no public key found in $SSH_KEY."
fi

VMID=${VMID:-$(pvesh get /cluster/nextid)}
[[ $VMID =~ ^[0-9]+$ ]] || die "VMID must be a number."
if qm status "$VMID" >/dev/null 2>&1; then die "VM $VMID already exists. Choose another VMID."; fi

# First active storage that can hold VM disks, unless one was named.
STORAGE=${STORAGE:-$(pvesm status --content images | awk 'NR > 1 && $3 == "active" && !n++ { print $1 }')}
[ -n "$STORAGE" ] || die "no storage for VM disks found. Set STORAGE=<name>."

# Keep a copy of the output: it holds the VM's password, so only root can read it.
LOG=/root/$NAME-$VMID.log
(umask 077 && : > "$LOG")
exec > >(tee -a "$LOG") 2>&1

WORK=$(mktemp -d /var/tmp/printbridge.XXXXXX)
trap 'rm -rf "$WORK"' EXIT

echo "Downloading Ubuntu 24.04 (about 600 MB) ..."
curl -fsSL -o "$WORK/$IMAGE_FILE" "$IMAGE_URL/$IMAGE_FILE"
curl -fsS -o "$WORK/SHA256SUMS" "$IMAGE_URL/SHA256SUMS"
(cd "$WORK" && sha256sum --quiet --ignore-missing -c SHA256SUMS) || die "the download is damaged. Run the script again."
mv "$WORK/$IMAGE_FILE" "$WORK/disk.qcow2"

# The setup file travels on a small CD image, so no "snippets" storage is needed.
PASSWORD=$(openssl rand -hex 8)
mkdir "$WORK/seed"
printf 'instance-id: %s-%s-%s\nlocal-hostname: %s\n' "$NAME" "$VMID" "$(date +%s)" "$NAME" > "$WORK/seed/meta-data"
{
  cat <<YAML
#cloud-config
password: '$(openssl passwd -6 "$PASSWORD")'
chpasswd: {expire: false}
packages: [git, qemu-guest-agent]
runcmd:
  - [systemctl, start, qemu-guest-agent]
  - [git, clone, --branch, '$REF', '$REPO', /opt/printbridge]
  - [bash, /opt/printbridge/vm/testbox-setup.sh]
YAML
  if [ -n "$KEYS" ]; then
    echo "ssh_authorized_keys:"
    sed "s/'/''/g; s/.*/  - '&'/" <<<"$KEYS"
  fi
} > "$WORK/seed/user-data"

SEED="$ISO_STORAGE:iso/$NAME-$VMID-setup.iso"
SEED_PATH=$(pvesm path "$SEED")
mkdir -p "$(dirname "$SEED_PATH")"
(umask 077 && genisoimage -quiet -output "$SEED_PATH" -volid cidata -joliet -rock "$WORK/seed")

echo "Creating VM $VMID ($NAME) on $STORAGE ..."
# One command, so a failed disk import can't leave a VM without a disk behind.
qm create "$VMID" --name "$NAME" --memory "$MEMORY" --cores "$CORES" --ostype l26 \
  --net0 "virtio,bridge=$BRIDGE" --scsihw virtio-scsi-pci --agent enabled=1 --serial0 socket \
  --scsi0 "$STORAGE:0,import-from=$WORK/disk.qcow2" --ide2 "$SEED,media=cdrom" --boot order=scsi0 \
  || die "Proxmox could not create the VM on '$STORAGE'. The lines above say why. To use another storage: STORAGE=<name> bash $0"
qm config "$VMID" | grep -q '^scsi0:' || die "VM $VMID was created without its disk. Remove it with: qm destroy $VMID --purge"
qm disk resize "$VMID" scsi0 "$DISK" || die "could not enlarge the disk of VM $VMID. Remove it with: qm destroy $VMID --purge"
qm start "$VMID"

cat <<TEXT

VM $VMID is starting.
  Console login: ubuntu / $PASSWORD   (this output is saved in $LOG)
  Remove later:  qm stop $VMID && qm destroy $VMID --purge && pvesm free $SEED

Waiting up to $WAIT_MINUTES minutes for PrintBridge to be ready ...
TEXT

IP=
for _ in $(seq $((WAIT_MINUTES * 6))); do
  if [ -z "$IP" ]; then
    IP=$(qm guest cmd "$VMID" network-get-interfaces 2>/dev/null \
      | grep -oE '"ip-address" *: *"[0-9]+(\.[0-9]+){3}"' | grep -oE '[0-9]+(\.[0-9]+){3}' \
      | grep -vm1 '^127\.' || true)
    [ -z "$IP" ] || echo "The VM's address is $IP. Installing PrintBridge ..."
  fi
  if [ -n "$IP" ] && curl -fs -o /dev/null --max-time 5 "http://$IP:8088/ready.txt"; then
    echo "Ready."
    echo "  PrintBridge:    http://$IP:8000"
    echo "  Printed output: http://$IP:8088"
    exit 0
  fi
  sleep 10
done
echo "Not ready yet. Open the VM's console in Proxmox, log in and run:"
echo "  sudo tail -n 50 /var/log/cloud-init-output.log"
exit 1

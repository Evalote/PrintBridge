# The PrintBridge test VM

One disposable Ubuntu 24.04 VM that has everything needed to try PrintBridge,
even without a real printer:

| Address | What it is |
|---|---|
| `http://<vm-ip>:8000` | PrintBridge, built from the branch you choose |
| `http://<vm-ip>:8088` | The files the virtual printers received (`ipp/` and `raw/`) |
| `ipp://<vm-ip>:8631/ipp/print` | Virtual IPP printer, listed in PrintBridge as "Virtual IPP" |
| `socket://<vm-ip>:9100` | Virtual raw printer, listed as "Virtual RAW" |

Keep it on a trusted network. PrintBridge has no login until you create the
first account, and anyone on the network can open the printed files.

## Create it on Proxmox

Open your Proxmox node, click **Shell**, and run:

```bash
curl -fsSLO https://raw.githubusercontent.com/Evalote/PrintBridge/main/vm/proxmox-create.sh
bash proxmox-create.sh
```

The script creates one new VM (2 cores, 4 GB memory, 24 GB disk, DHCP on
`vmbr0`), prints a console password, and waits until PrintBridge answers.
The output, password included, is also saved in
`/root/printbridge-test-<vmid>.log`. It needs internet access and about 1 GB of free space in `/var/tmp`.

Change the defaults by putting settings in front of `bash`:

| Setting | Default | Meaning |
|---|---|---|
| `REF` | `main` | Branch to test |
| `STORAGE` | first one that holds VM disks | Storage for the VM's disk |
| `BRIDGE` | `vmbr0` | Network bridge |
| `VMID` | next free number | VM number |
| `SSH_KEY` | none | Path to a public key, to allow SSH as `ubuntu` |
| `ISO_STORAGE` | `local` | Storage that accepts ISO images |

Example: `REF=my-branch STORAGE=local-zfs bash proxmox-create.sh`

If the VM's console says `Nothing to boot` or `No more network devices`, the VM
has no disk. Check with `qm config <vmid>`: there must be a `scsi0:` line. Remove
that VM with `qm destroy <vmid> --purge` and run the script again.

## Create it somewhere else

Any fresh Ubuntu 24.04 machine works, for example VirtualBox, Hyper-V or a spare PC:

```bash
sudo git clone https://github.com/Evalote/PrintBridge.git /opt/printbridge
sudo bash /opt/printbridge/vm/testbox-setup.sh
```

## Use it

- **Take a snapshot** in Proxmox once it is ready, so you can always go back.
- **Get new code:** run `pb-update` in the VM, or `pb-update <branch>` to switch branch. The database is kept.
- **Start with an empty database:** in `/opt/printbridge`, run
  `sudo docker compose down && sudo rm -r data && pb-update`.
- **Run the automated tests:** in `/opt/printbridge`, run `sudo make setup`, then
  `sudo make test` and `sudo make e2e-cups`.
- **Try "Find printers":** delete both virtual printers on the Printers page, then
  search. The two are on one address, so they appear as one printer, "PrintBridge Virtual Printer".
  Without deleting them, the search shows that address as already added.
- **Try "Print test page":** press it for both virtual printers, then look in `ipp/` and
  `raw/` at `http://<vm-ip>:8088`.
- **Test from another computer:** copy a quick code from the console, then run the agent there:
  `python agent/printbridge_agent.py --server http://<vm-ip>:8000 --code <CODE>`.
  On Windows, use an Administrator prompt.

The printer addresses contain the VM's IP. Reserve that IP in your router, or
edit the two printers if it changes.

## Known limits

- For `ipp://` addresses the Windows agent uses only the host part and
  connects to port 9100. On Windows, "Virtual IPP" therefore arrives at the raw
  printer: look for its output in `raw/`, not `ipp/`.
- The virtual printers save files. They cannot show problems with paper, trays,
  stapling or vendor drivers, which still need a real printer.

## Remove it

The create script prints the exact command, which looks like this:

```bash
qm stop <vmid> && qm destroy <vmid> --purge && pvesm free local:iso/printbridge-test-<vmid>-setup.iso
```

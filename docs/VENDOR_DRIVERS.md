# Vendor drivers: design and status

How a driver uploaded to PrintBridge gets installed on computers.
**Windows works now. Mac and Linux are designed below but not built.**
Lines marked **GUESS** have not been checked against real equipment.

## Why Windows first
- On Windows, an older printer without a matching driver doesn't work at all. On Mac and Linux
  most network printers work without a vendor driver, and the agent already tries that first.
- Windows has one standard, silent way to add a driver (an `.inf` file added to its driver store). Vendor
  Mac packages each behave differently.
- It has a future. Microsoft is winding down vendor drivers on Windows Update, but
  [says separate vendor packages stay installable][ms-plan]. CUPS, the print system on Mac and
  Linux, [says driver files (PPDs) will stop working in a future version][cups].

## Using it (Windows)
1. Download the vendor's driver. The version called "basic", "INF" or "IT administrator" is best.
2. Upload it on **Drivers**. "Installs on" should say **Windows**.
3. On **Printers**, assign it. If the package holds several drivers, choose one.
4. Run the agent as usual, from an **Administrator** window.

To remove an upload, use the bin button on **Drivers**. Its files are deleted from the server, and
printers that used it have no driver assigned. Computers that already installed it keep it.

## How each platform works

| | Windows (built) | Linux (planned) | Mac (planned) |
|---|---|---|---|
| Package | `.zip` with `.inf` files | `.ppd`; later `.deb`/`.rpm` | `.pkg`, or a `.ppd` |
| Install | `SetupCopyOEMInf`, `Add-PrinterDriver`, `Add-Printer` | `lpadmin -P file.ppd` | `installer -pkg … -target /`, then `lpadmin -P` |
| Integrity | SHA-256, then Windows checks the signature | SHA-256 only: a PPD has no signature | SHA-256, then `pkgutil --check-signature` |
| Privileges | Administrator | root or the `lpadmin` group; root for packages | an administrator (`sudo`) |
| If it can't be used | Microsoft IPP Class Driver | driverless, then a raw queue | driverless, then a raw queue |
| Main risk | Package only offered as `.exe` | A PPD can name a helper program (filter) that isn't installed | Package may show windows or need Rosetta |

For Mac and Linux, driverless should stay the **first** choice and the vendor driver the second.
On Windows an assigned driver is tried first, because an admin chose it on purpose.

## What can be uploaded
| Upload | What happens |
|---|---|
| `.zip` with the driver's `.inf` file | Kept as it is |
| `.7z`, `.rar`, `.cab`, setup `.exe` | Opened with 7-Zip; the folder with the printer's `.inf` goes into a new `.zip` |
| A folder, or several files | Put in a `.zip` the same way |
| `.ppd`, `.pkg`, `.dmg`, `.deb`, `.rpm`, or a `.zip` with one of these | Stored, not installed |
| A lone `.inf`, `.msi`, anything else | Refused, with advice |

The files themselves aren't changed, so the vendor's signature stays valid. The name, vendor and version come from the `.inf`
and can be changed with the pencil button.

**7-Zip** opens files from outside, and it has had security bugs. So it runs as a separate process that may only try
those archive types, with limits on time, memory (Linux) and size. When the server runs as root, as in Docker, 7-Zip runs as a user
without rights and can't read the database. On Windows it has the same rights as the server. `scripts/get_7zip.py`
fetches a fixed version and checks it. Without 7-Zip, `.zip` files and folders still work.

## What the agent does on Windows
1. `/api/pair` returns `driver_package`: size, SHA-256, driver name, and the `.inf` for each
   processor type. If it can't be installed, `problem` says why.
2. The agent checks for a matching processor type (x64, ARM64, x86) and Administrator rights.
3. It downloads from `GET /api/agent/drivers/{id}` using the computer's own key. The server only
   sends drivers assigned to a printer that computer is paired with.
4. It checks size and SHA-256, and unpacks to a temporary folder, refusing unsafe paths.
5. It adds the driver with Windows' `SetupCopyOEMInf`, with prompts turned off. **Windows refuses
   unsigned or altered packages here**, and ones whose publisher Windows can't identify.
   `pnputil` was tried first, but on an altered package it hung instead of refusing.
   Some vendors, Brother for one, sign drivers themselves instead of through Microsoft. Windows
   then wants the publisher approved, so the agent shows the publisher's name and asks
   `Install it? [y/N]`. For unattended installs, use `--trust-publisher "Brother Industries, Ltd."`.
   The approval is removed again right after the driver is added.
6. It creates the printer, or updates it if it exists. Driver names are passed to PowerShell
   as data, never as script.

Any failure prints the reason and moves on to the standard Windows driver, except for label and receipt printers.

## Label and receipt printers
Zebra and other label printers, and receipt printers, have a language of their own (ZPL, EPL, ESC/POS…). They can't
print the PDF that the standard Windows driver sends. So choose their type on **Printers**. That changes three things:

- **Windows:** only the assigned driver is used. If it can't be, the client says why and adds nothing.
- **Linux and Mac:** for ZPL, EPL2 and CPCL the client uses the label driver that comes with CUPS. Other types get a
  queue without a driver, which only suits programs that send the printer's own language.
- **Address:** a plain IP address means port 9100 instead of IPP. For another port, add it: `192.168.1.50:6101`.

On Linux, set the label size in the printer's settings, and the resolution if it isn't 203 dpi. A program that sends
ZPL itself has to print "raw" (`lp -o raw`), or the commands are printed as text.

Clients from version 0.1.0 don't know these types and still use the standard driver. PrintBridge only
manages network printers. USB printers are left out on purpose.

**Tested** by hand in December 2026, with a stand-in for the printer: 13 driver packages from the
[Microsoft Update Catalog](https://catalog.update.microsoft.com) were read, and those for Zebra (two), TSC, SATO, Brother TD
and Star were installed on Windows Server and sent the right language. Epson's own setup program for the ET-2800 (3.80.05) was
uploaded as it is, installed on Windows Server and sent Epson's printer language. **Not tested:** a real label printer, Epson
receipt printers, Zebra's own `.exe` download, and Mac.

## Limits to know about
- **Setup programs are never run.** The server only looks for a driver inside a `.exe`. It can open
  ones made as a self-extracting archive or with NSIS, and ones made with Inno Setup that hold such an archive, as
  Epson's do. InstallShield programs, Inno Setup programs with loose driver files, and `.msi` files can't be opened;
  the console then says to drop the unpacked folder instead.
- **Small setup programs often hold no driver.** Epson's "Combo Package Installer" (2 MB) downloads it while it runs.
  Upload the larger "Printer Driver" file from the same page instead.
- **The checksum catches damage, not an attacker on plain HTTP**, since it travels with the
  file. The signature is the real protection. Use HTTPS where you can.
- **Anyone with a quick code can pair, and so download that printer's driver.**
- Check the vendor's licence before sharing drivers outside your organisation.
- One printer has one assigned driver, for all platforms. Mac and Linux support needs one per platform.
- The server doesn't yet record which driver a computer ended up using.

## Tested, and still to test
Automatic, on each change: the whole path on a disposable GitHub Windows machine
(`.github/workflows/windows-driver.yml`) with a small test driver and a stand-in printer. It
checks that a signed package installs and prints, that altered, unsigned or unapproved ones are refused, and
that approving the publisher later replaces the standard driver on the same printer.

That machine runs Windows Server in a test-signing mode, so an office PC may be stricter.

**Needs a real Windows PC and printer:**
- [ ] A real vendor package (HP, Brother, Canon…) installs, and paper comes out right.
- [ ] Vendor features work: trays, stapling, two-sided.
- [ ] **GUESS:** for `ipp://` printers the agent sends vendor output to port 9100 on the same
      address. Common, but it can be switched off on the printer.
- [ ] Answering `y` to the publisher question. Only `--trust-publisher` is tested on real Windows.
- [ ] **GUESS:** with Windows protected print mode on, vendor drivers are blocked and the agent
      falls back to the standard driver.
- [ ] ARM64 Windows. Only x64 is tested.

## Next steps
1. Try one real vendor package on a real PC and printer.
2. Record the driver used per computer and show it on **Devices**.
3. Let a printer have a separate driver for each platform.
4. Linux: `.ppd` through `lpadmin -P`, after checking the filters it needs are present.
5. Mac: signed `.pkg`, only when driverless fails.

[ms-plan]: https://learn.microsoft.com/en-us/windows-hardware/drivers/print/end-of-servicing-plan-for-third-party-printer-drivers-on-windows
[cups]: https://man7.org/linux/man-pages/man8/lpadmin.8.html

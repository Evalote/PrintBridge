## Which file do I need?

The **app** (or the command line **client**) goes on every computer that needs a
printer. The **server** goes on one computer, for the person who manages the
printers. None of them needs Python or anything else installed first.

| Your computer | App or client | Server |
|---|---|---|
| **Windows** | `printbridge-desktop-…-windows-x64-setup.exe` | `printbridge-server-…-windows-x64.exe` |
| Windows on ARM | `printbridge-desktop-…-windows-arm64-setup.exe` | `printbridge-server-…-windows-arm64.exe` |
| **Linux** | `printbridge-client-…-linux-x64` | `printbridge-server-…-linux-x64` |
| Linux on ARM | `printbridge-client-…-linux-arm64` | `printbridge-server-…-linux-arm64` |

Not sure about ARM? Choose plain Windows or Linux.

**Windows app:** double-click the file to install PrintBridge, then open it from
the desktop or the Start menu. The first time, it asks for the server's address.
Sign in with your PrintBridge account, press **Add a printer** and type the
printer's quick code. Windows asks for an administrator's permission for each
printer. The app and the server have to be the same version or close to it: a
server from before the app existed doesn't work with it. The programs aren't
signed with a paid certificate yet, so Windows may say it "protected your PC":
choose **More info**, then **Run anyway**.

**Windows command line client:** `printbridge-client-…-windows-x64.exe` does the
same without a window of its own, for scripts and for people who prefer it. It
asks for the server's address and a quick code, and needs no account.

**Linux client:** allow the file to run, then start it. It needs CUPS, which most
desktop distributions already have.

```bash
chmod +x printbridge-client-*
sudo ./printbridge-client-* --server http://<server>:8000 --code <CODE>
```

**Server:** start it, then open `http://127.0.0.1:8000/`. On Linux, allow the file
to run first, with `chmod +x printbridge-server-*`. It is open to everyone
who can reach it until you create the first account, which is the first step of
the setup guide it opens with. For a
server that runs all the time, the Docker image `ghcr.io/evalote/printbridge` is
the better choice, because it starts again by itself after a reboot.

`SHA256SUMS.txt` lists each file's checksum, so you can check that a download is
complete.

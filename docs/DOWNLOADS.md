## Which file do I need?

The **client** goes on every computer that needs a printer. The **server** goes
on one computer, for the person who manages the printers. Neither needs Python
or anything else installed first.

| Your computer | Client | Server |
|---|---|---|
| **Windows** | `printbridge-client-…-windows-x64.exe` | `printbridge-server-…-windows-x64.exe` |
| Windows on ARM | `printbridge-client-…-windows-arm64.exe` | `printbridge-server-…-windows-arm64.exe` |
| **Linux** | `printbridge-client-…-linux-x64` | `printbridge-server-…-linux-x64` |
| Linux on ARM | `printbridge-client-…-linux-arm64` | `printbridge-server-…-linux-arm64` |

Not sure about ARM? Choose plain Windows or Linux.

**Windows client:** double-click the file. It asks for administrator rights,
then for the server's address and the printer's quick code. The programs aren't
signed with a paid certificate yet, so Windows may say it "protected your PC":
choose **More info**, then **Run anyway**.

**Linux client:** allow the file to run, then start it. It needs CUPS, which most
desktop distributions already have.

```bash
chmod +x printbridge-client-*
sudo ./printbridge-client-* --server http://<server>:8000 --code <CODE>
```

**Server:** start it, then open `http://127.0.0.1:8000/`. It is open to everyone
who can reach it until you create the first account on its **Users** page. For a
server that runs all the time, the Docker image `ghcr.io/evalote/printbridge` is
the better choice, because it starts again by itself after a reboot.

`SHA256SUMS.txt` lists each file's checksum, so you can check that a download is
complete.

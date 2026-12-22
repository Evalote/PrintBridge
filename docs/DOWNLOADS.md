## Which file do I need?

Neither program needs Python or anything else installed first.

| You want to | Windows | Windows on ARM | Linux (Intel/AMD) | Linux on ARM |
|---|---|---|---|---|
| Add a printer to a computer | `printbridge-agent-…-windows-x64.exe` | `printbridge-agent-…-windows-arm64.exe` | `printbridge-agent-…-linux-x64` | `printbridge-agent-…-linux-arm64` |
| Run the server | `printbridge-server-…-windows-x64.exe` | `printbridge-server-…-windows-arm64.exe` | `printbridge-server-…-linux-x64` | `printbridge-server-…-linux-arm64` |

Not sure about ARM? Choose Windows or Linux (Intel/AMD).

**Windows:** double-click the file. The agent asks for administrator rights,
then for the server's address and the printer's quick code. The programs aren't
signed with a paid certificate yet, so Windows may say it "protected your PC":
choose **More info**, then **Run anyway**.

**Linux:** allow the file to run, then start it. The agent needs CUPS, which most
desktop distributions already have.

```bash
chmod +x printbridge-agent-*
sudo ./printbridge-agent-* --server http://<server>:8000 --code <CODE>
```

**The server** opens on `http://127.0.0.1:8000/`. It is open to everyone who can
reach it until you create the first account on its **Users** page. For a server
that runs all the time, the Docker image `ghcr.io/evalote/printbridge` is the
better choice, because it starts again by itself after a reboot.

`SHA256SUMS.txt` lists each file's checksum, so you can check that a download is
complete.

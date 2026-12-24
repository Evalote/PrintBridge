# Making a release

The Windows **desktop app** (`agent/printbridge_desktop.py`) comes as an
installer. The other downloads are single programs. They call the agent the **client**, because that is what people look for.

A release puts ready-to-run programs for Windows and Linux on the
[Releases page](https://github.com/Evalote/PrintBridge/releases). GitHub builds
and tests them; you decide when they become public.

1. Look for a [newer 7-Zip](https://github.com/ip7z/7zip/releases). If there is one, put its version and
   checksums in `scripts/get_7zip.py`. The server uses it to open driver packages.
1. Set the new number in `app/__init__.py` and in `agent/printbridge_agent.py`
   (`__version__`, the same in both), and merge that to `main`.
2. On GitHub, open **Actions**, then
   [**Downloads**](https://github.com/Evalote/PrintBridge/actions/workflows/downloads.yml).
   Press **Run workflow**, tick **Create a draft release**, and press the green
   **Run workflow** button.
3. Wait 5 to 10 minutes. The workflow builds everything, tests it, and creates a
   **draft** release that only maintainers can see. If any test fails, there is
   no draft. When only an **opensuse** test failed, it is usually openSUSE's own
   package download that hung ("Trying to exit gracefully" in its log). Open the
   run, press **Re-run jobs**, then **Re-run failed jobs**: the draft is made once
   they pass.
4. Open the draft on the [Releases page](https://github.com/Evalote/PrintBridge/releases),
   try the programs, and press **Publish release**. That makes them public,
   creates the tag (such as `v0.1.0`), and publishes the Docker image with the
   same number, such as `ghcr.io/evalote/printbridge:0.1.0`.

Never replace the files of a published release. Fix the problem and publish the
next number.

**Numbers:** `0.1.1` for fixes, `0.2.0` for new features, `1.0.0` when it is
ready for production.

## Trying a build without a release

Every pull request that changes the code builds the programs too. Open its
**Downloads** check, and find them under **Artifacts** on the summary page
(you need to be signed in to GitHub).

## Building on your own computer

```bash
pip install -r requirements.txt -r requirements-build.txt
python scripts/build_downloads.py
```

On Windows, first install [Inno Setup 6](https://jrsoftware.org/isinfo.php) and run
`pip install -r requirements-desktop.txt`, for the desktop app's installer.

The programs appear in `dist/`, for the system you built them on. On Linux, a
build made with the distribution's own Python only runs on that version or newer.
The workflow uses a portable Python to avoid that.

## What is tested

- **Windows Server (x64):** the server starts, the agent adds a printer, installs
  a signed vendor driver and refuses unsigned ones, and a page is printed.
- **Windows 11 (ARM):** the server starts and the agent adds a printer.
- **Desktop app, both Windows versions:** it installs, adds a printer, reports a
  printed page, updates, opens and uninstalls. Each run also has pictures of every screen, under **Artifacts**.
- **Linux, x64 and ARM:** the same on Ubuntu 22.04 and 24.04, Debian 12 and 13,
  Rocky Linux 8 and 9, Fedora and openSUSE Leap 15.6, in containers.

Not tested automatically: double-clicking the Windows programs, the administrator
prompt, and Windows' warning about unsigned programs.

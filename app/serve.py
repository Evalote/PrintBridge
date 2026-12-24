"""
Starts the server without needing uvicorn's command line. This is what the
downloadable server program runs; `python -m app.serve` does the same.
"""

import argparse
import getpass
import os
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__

PACKAGED = getattr(sys, "frozen", False)


def user_data_dir() -> Path:
    """Where the downloadable program keeps its database. It unpacks itself into
    a temporary folder on every start, so data can't live next to the code."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "PrintBridge Server"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PrintBridge Server"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "printbridge-server"


def owns_console() -> bool:
    """True if this program was double-clicked on Windows, so that its window
    closes, and takes any error message with it, as soon as the program ends."""
    if not (PACKAGED and sys.platform == "win32" and sys.stdin and sys.stdin.isatty()):
        return False
    import ctypes
    # The packaged program is two processes; a terminal would be a third.
    return ctypes.windll.kernel32.GetConsoleProcessList((ctypes.c_uint * 4)(), 4) <= 2


def set_admin(login: str) -> str | None:
    """Ask for a password and store it. Returns an error message, or None."""
    from . import auth, database

    database.init_db()
    print(f"Data folder: {database.DATA_DIR.resolve()}")
    password = getpass.getpass(f"New password for {login}: ")
    if getpass.getpass("The same password again: ") != password:
        return "The passwords aren't the same. Nothing was changed."
    try:
        print(auth.set_local_admin(login, password))
    except ValueError as e:
        return f"{e}. Nothing was changed."


def main():
    parser = argparse.ArgumentParser(prog="printbridge-server", description="PrintBridge server")
    parser.add_argument("--host", default="0.0.0.0", help="Address to listen on (default: every network interface)")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default: 8000)")
    parser.add_argument("--data-dir", help="Folder for the database and uploads (default: PRINTBRIDGE_DATA_DIR)")
    parser.add_argument("--forwarded-allow-ips", help="Address of your reverse proxy, if you use one")
    parser.add_argument("--set-admin", metavar="USERNAME",
                        help="Give this username or email an admin account, or a new password if it has one, then stop")
    parser.add_argument("--version", action="version", version=f"PrintBridge server {__version__}")
    args = parser.parse_args()

    # The app reads this when it is imported, so set it first.
    if args.data_dir:
        os.environ["PRINTBRIDGE_DATA_DIR"] = args.data_dir
    elif PACKAGED:
        os.environ.setdefault("PRINTBRIDGE_DATA_DIR", str(user_data_dir()))

    if args.set_admin:
        sys.exit(set_admin(args.set_admin))

    double_clicked = owns_console()
    try:
        import uvicorn
        from . import database, https
        from .main import app

        print(f"PrintBridge server {__version__}")
        print(f"Data folder:  {database.DATA_DIR.resolve()}")
        print(f"Console:      http://127.0.0.1:{args.port}/")
        print("Press Ctrl+C to stop.\n", flush=True)
        if double_clicked:
            opener = threading.Timer(2, webbrowser.open, [f"http://127.0.0.1:{args.port}/"])
            opener.daemon = True
            opener.start()
        https.available = True
        if https.set_by_environment() and not https.is_on():
            sys.exit("PRINTBRIDGE_HTTPS_CERTIFICATE is set, but that certificate can't be used. The reason is above.")
        uvicorn.run(app, host=args.host, port=args.port, forwarded_allow_ips=args.forwarded_allow_ips, http=https.Listener)
    finally:
        if double_clicked:
            input("\nThe server has stopped. Press Enter to close this window.")


if __name__ == "__main__":
    main()

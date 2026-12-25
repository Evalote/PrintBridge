#!/usr/bin/env python3
"""
PrintBridge desktop app: connect to a server once, sign in each time the app
opens, see the PrintBridge printers on this computer and add one by quick code.

    pip install -r requirements-desktop.txt
    python agent/printbridge_desktop.py

This file only draws the windows. The work happens in desktop_client.py.
"""

import gc
import platform
import queue
import sys
import threading
import time
import webbrowser
from pathlib import Path

import desktop_client as client
import job_reports
import printbridge_agent as agent

if __name__ == "__main__" and sys.argv[1:2] == ["--add-printer"]:
    # The administrator copy shows no window, so don't load any of that.
    client.run_as_helper(*sys.argv[2:7])
    sys.exit()
if __name__ == "__main__" and sys.argv[1:2] in (["--report-jobs"], ["--set-up-job-reports"]):
    sys.exit(job_reports.run(sys.argv[1]))

import customtkinter as ctk  # noqa: E402
from PIL import Image  # noqa: E402

ASSETS = Path(__file__).resolve().parent / "assets"

# (light, dark), the same colors as the admin console.
BACKGROUND = ("#F7F9FB", "#0B1013")
SURFACE = ("#FFFFFF", "#141D24")
BORDER = ("#CFD8DF", "#34444F")
TEXT = ("#0F1B2D", "#E9EEF2")
MUTED = ("#5A6779", "#93A1AE")
ACCENT = ("#0C7F76", "#2DD9BE")
ACCENT_HOVER = ("#0A6B63", "#5CE4CF")
ACCENT_SOFT = ("#E3F8F4", "#11352F")
ON_ACCENT = ("#FFFFFF", "#06211D")
DANGER = ("#C02F2F", "#F47C7C")
GOOD = ("#14713F", "#4ADE80")

PROVIDERS = {"google": "Google", "microsoft": "Microsoft"}
FAMILY = "Segoe UI" if platform.system() == "Windows" else None


def font(size=14, weight="normal"):
    return ctk.CTkFont(family=FAMILY, size=size, weight=weight)


def label(parent, text="", size=14, color=TEXT, weight="normal", **options):
    return ctk.CTkLabel(parent, text=text, text_color=color, font=font(size, weight), **options)


def primary_button(parent, text, command, **options):
    return ctk.CTkButton(parent, text=text, command=command, height=42, corner_radius=8, font=font(14, "bold"),
                         fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=ON_ACCENT,
                         text_color_disabled=ON_ACCENT, **options)


def plain_button(parent, text, command, **options):
    return ctk.CTkButton(parent, text=text, command=command, **{
        "height": 42, "corner_radius": 8, "font": font(14), "fg_color": SURFACE, "hover_color": ACCENT_SOFT,
        "text_color": TEXT, "border_width": 1, "border_color": BORDER, **options})


def link_button(parent, text, command):
    return plain_button(parent, text, command, height=28, width=20, font=font(13), fg_color="transparent",
                        text_color=ACCENT, border_width=0)


def entry(parent, **options):
    return ctk.CTkEntry(parent, **{"height": 42, "corner_radius": 8, "font": font(14), "fg_color": SURFACE,
                                   "border_width": 1, "border_color": BORDER, "text_color": TEXT, **options})


def picture(light, dark, size):
    return ctk.CTkImage(Image.open(ASSETS / light), Image.open(ASSETS / dark), size=size)


def set_icon(window):
    if platform.system() == "Windows":
        window.iconbitmap(str(ASSETS / "icon.ico"))


def soon(widget, milliseconds, function):
    """Calls function() a moment later, unless `widget` is gone by then."""
    widget.after(milliseconds, lambda: function() if widget.winfo_exists() else None)


class App(ctk.CTk):
    def __init__(self):
        # Python may clean up in whichever thread happens to be running, but
        # tkinter's objects crash the program unless their own thread frees
        # them. So the automatic cleanup is off, and _clean_up does it here.
        gc.disable()
        super().__init__(fg_color=BACKGROUND)
        self.title("PrintBridge")
        self.geometry("440x620")
        self.minsize(400, 560)
        set_icon(self)
        self.server: client.Server | None = None
        self.view = None
        self._finished: queue.Queue = queue.Queue()
        self._deliver()
        self._clean_up()

        address = client.load_settings().get("server")
        if address:
            self.show(Connecting, address)
        else:
            self.show(Setup)

    def show(self, view, *args):
        if self.view:
            self.view.destroy()
        self.view = view(self, *args)
        self.view.pack(fill="both", expand=True)

    def background(self, owner, work, done, failed):
        """Runs `work` without freezing the window, then calls done(result) or
        failed(error), unless `owner` is gone from the screen by then."""
        def run():
            try:
                outcome = (done, work())
            except client.ClientError as e:
                outcome = (failed, e)
            except Exception as e:
                outcome = (failed, client.ClientError(f"Something went wrong: {e}"))
            self.later(owner, *outcome)
        threading.Thread(target=run, daemon=True).start()

    def later(self, owner, function, value):
        """Calls function(value) in the window's own thread; safe from any thread."""
        self._finished.put((owner, function, value))

    def _deliver(self):
        try:
            while True:
                owner, function, value = self._finished.get_nowait()
                if owner.winfo_exists():
                    function(value)
        except queue.Empty:
            pass
        finally:
            self.after(50, self._deliver)

    def _clean_up(self):
        gc.collect()
        self.after(10_000, self._clean_up)

    def connected(self, server: client.Server):
        self.server = server
        if server.login_required:
            self.show(SignIn)
        else:
            self.show(Printers, "")

    def signed_out(self, message=""):
        self.server.sign_out()
        self.show(SignIn, message)


class CenteredView(ctk.CTkFrame):
    """The logo, a title and a form in the middle of the window."""

    def __init__(self, app: App, title: str, subtitle: str):
        super().__init__(app, fg_color="transparent")
        self.app = app
        self.form = ctk.CTkFrame(self, fg_color="transparent", width=320)
        self.form.place(relx=0.5, rely=0.47, anchor="center")
        ctk.CTkLabel(self.form, text="", image=picture("logo.png", "logo.png", (103, 46))).pack(pady=(0, 14))
        label(self.form, title, 22, weight="bold").pack()
        label(self.form, subtitle, 13, MUTED, wraplength=310).pack(pady=(4, 20))

    def add_error(self, message=""):
        self.error = label(self.form, message, 13, DANGER, wraplength=310)
        self.error.pack(pady=(10, 0))

    def submit_button(self, text, command):
        self.button_text = text
        self.button = primary_button(self.form, text, command, width=320)
        self.button.pack(pady=(14, 0))

    def busy(self, text):
        self.error.configure(text="")
        self.button.configure(state="disabled", text=text)

    def failed(self, error):
        self.button.configure(state="normal", text=self.button_text)
        self.error.configure(text=str(error))


class Setup(CenteredView):
    def __init__(self, app: App, address=""):
        super().__init__(app, "Welcome to PrintBridge",
                         "Enter your print server's address. You only need to do this once.")
        label(self.form, "Server address", 13, weight="bold").pack(anchor="w")
        self.address = entry(self.form, width=320, placeholder_text="e.g. 192.168.1.10:8000")
        self.address.pack(pady=(4, 0))
        if address:
            self.address.insert(0, address)
        self.address.bind("<Return>", lambda _: self.connect())
        self.submit_button("Connect", self.connect)
        self.add_error()
        label(self.form, "Not sure? Ask whoever manages your printers.", 12, MUTED).pack(pady=(6, 0))
        soon(self.address, 100, self.address.focus_set)

    def connect(self):
        if self.button.cget("state") == "disabled":
            return
        text = self.address.get()
        self.busy("Connecting...")

        def work():
            server = client.connect(text)
            server.remember()
            return server
        self.app.background(self, work, self.app.connected, self.failed)

    def failed(self, error):
        if isinstance(error, client.UntrustedServer):
            return self.app.show(TrustServer, error)
        super().failed(error)


class Connecting(CenteredView):
    """Shown while the remembered server is contacted when the app opens."""

    def __init__(self, app: App, address: str):
        super().__init__(app, "PrintBridge", address)
        self.address = address
        self.submit_button("Try again", self.connect)
        self.add_error()
        link_button(self.form, "Use another server", lambda: app.show(Setup, address)).pack(pady=(6, 0))
        self.connect()

    def connect(self):
        self.busy("Connecting...")

        def work():
            server = client.connect(self.address)
            server.remember()  # it may offer HTTPS since the last time
            return server
        self.app.background(self, work, self.app.connected, self.failed)

    def failed(self, error):
        if isinstance(error, client.UntrustedServer):
            return self.app.show(TrustServer, error)
        super().failed(error)


class TrustServer(CenteredView):
    """The server made its own certificate, so nobody but the admin can say that it's the right one."""

    def __init__(self, app: App, untrusted: client.UntrustedServer):
        super().__init__(app, "Certificate changed" if untrusted.changed else "Trust this server?", untrusted.address)
        text = ("This server shows another certificate than before. Continue only if your admin says they replaced it."
                if untrusted.changed else
                "This server made its own certificate for the encrypted connection. Check with your admin that this is "
                "its fingerprint:")
        label(self.form, text, 13, wraplength=310, justify="left").pack(anchor="w")
        pairs = untrusted.fingerprint.split(":")
        label(self.form, "\n".join(" ".join(pairs[i:i + 8]) for i in range(0, 32, 8)), 13,
              justify="left").pack(pady=(12, 0))

        def trust():
            self.busy("Connecting...")
            client.remember_certificate(untrusted.address, untrusted.certificate)
            app.show(Connecting, untrusted.address)
        self.submit_button("Trust this server", trust)
        self.add_error()
        link_button(self.form, "Use another server", lambda: app.show(Setup, untrusted.address)).pack(pady=(6, 0))


class SignIn(CenteredView):
    def __init__(self, app: App, message=""):
        super().__init__(app, "Sign in", app.server.address)
        self.browser: client.BrowserSignIn | None = None
        providers = app.server.providers
        if providers:
            row = ctk.CTkFrame(self.form, fg_color="transparent")
            row.pack()
            width = 320 if len(providers) == 1 else 155
            for i, provider in enumerate(providers):
                plain_button(row, f"Use {PROVIDERS[provider]}", lambda p=provider: self.use_browser(p),
                             width=width).pack(side="left", padx=(10 if i else 0, 0))
            label(self.form, "or with your PrintBridge account", 12, MUTED).pack(pady=(8, 4))
        label(self.form, "Username or email", 13, weight="bold").pack(anchor="w")
        self.username = entry(self.form, width=320)
        self.username.pack(pady=(4, 10))
        label(self.form, "Password", 13, weight="bold").pack(anchor="w")
        self.password = entry(self.form, width=320, show="•")
        self.password.pack(pady=(4, 0))
        self.username.bind("<Return>", lambda _: self.password.focus_set())
        self.password.bind("<Return>", lambda _: self.sign_in())
        self.submit_button("Sign in", self.sign_in)
        self.add_error(message)
        if app.server.password_reset:
            link_button(self.form, "Forgot your password?",
                        lambda: webbrowser.open(f"{app.server.address}/forgot-password")).pack(pady=(6, 0))
        self.other = link_button(self.form, "Use another server", self.use_another_server)
        self.other.pack(pady=(6, 0))

        settings = client.load_settings()
        username = settings.get("username") or settings.get("email") or ""  # "email" up to 0.1.0
        self.username.insert(0, username)
        first = self.password if username else self.username
        soon(first, 100, first.focus_set)

    def sign_in(self):
        if self.button.cget("state") == "disabled":
            return
        username, password = self.username.get().strip(), self.password.get()
        if not username or not password:
            return self.failed("Enter your username and password.")
        self.busy("Signing in...")
        server = self.app.server

        def work():
            server.sign_in(username, password)
            client.save_settings(username=username)
            return server.person()
        self.app.background(self, work, self.signed_in, self.wrong_password)

    def wrong_password(self, error):
        self.failed(error)
        self.password.delete(0, "end")
        self.password.focus_set()

    def use_browser(self, provider):
        if self.button.cget("state") == "disabled":
            return
        self.busy("Finish signing in in your browser")
        self.other.configure(text="Cancel", command=self.cancel_browser)
        server = self.app.server
        self.browser = browser = client.BrowserSignIn(server, provider)
        self.app.background(self, lambda: server.person() if browser.run() else None,
                            self.browser_done, self.browser_failed)

    def cancel_browser(self):
        self.browser.cancel()

    def browser_done(self, person):
        if person is None:
            self.browser_failed("")
        else:
            self.signed_in(person)

    def browser_failed(self, error):
        self.other.configure(text="Use another server", command=self.use_another_server)
        self.failed(error)

    def signed_in(self, person):
        self.app.show(Printers, person)
        # Coming back from a browser, the app would stay behind it.
        self.app.lift()
        self.app.focus_force()

    def use_another_server(self):
        self.app.show(Setup, self.app.server.address)

    def destroy(self):
        if self.browser:
            self.browser.cancel()
        super().destroy()


class Printers(ctk.CTkFrame):
    REFRESH_SECONDS = 5

    def __init__(self, app: App, person: str):
        super().__init__(app, fg_color="transparent")
        self.app = app
        self.known: list[dict] = []
        self.shown: list[dict] | None = None
        self.assigned: list[int] = []
        self.waiting: list[dict] = []
        self.next_refresh = 0.0

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(16, 0))
        ctk.CTkLabel(header, text="", image=picture("logo.png", "logo.png", (45, 20))).pack(side="left")
        if app.server.login_required:
            link_button(header, "Sign out", app.signed_out).pack(side="right")
            label(header, person if len(person) <= 28 else person[:27] + "…", 13, MUTED).pack(side="right", padx=(0, 6))

        label(self, "Your printers", 22, weight="bold").pack(anchor="w", padx=20, pady=(16, 0))
        self.status = label(self, "Looking for printers...", 13, MUTED, wraplength=390, justify="left")
        self.status.pack(anchor="w", padx=20)
        self.add_button = primary_button(self, "Add a printer", self.open_dialog)
        self.add_button.pack(side="bottom", fill="x", padx=20, pady=20)
        self.list = ctk.CTkScrollableFrame(self, fg_color="transparent", scrollbar_button_color=BACKGROUND)
        self.list.pack(fill="both", expand=True, padx=(14, 6), pady=(10, 0))

        self.focus_binding = app.bind("<FocusIn>", lambda _: self.refresh(), add="+")
        self.refresh()

    def destroy(self):
        self.app.unbind("<FocusIn>", self.focus_binding)
        super().destroy()

    def refresh(self, now=False):
        """Coming back to the window refreshes it, but not on every click."""
        if not now and time.monotonic() < self.next_refresh:
            return
        self.next_refresh = time.monotonic() + self.REFRESH_SECONDS
        server = self.app.server

        def work():
            problem = None
            try:
                known, assigned = server.printers(), server.assigned()
            except client.SignedOut:
                raise
            except client.ClientError as e:
                known, assigned, problem = self.known, self.assigned, e  # printing doesn't need the server
            return known, assigned, client.added_printers(known), problem
        self.app.background(self, work, self.loaded, self.failed)

    def failed(self, error):
        if isinstance(error, client.SignedOut):
            self.app.signed_out("Please sign in again.")
        else:
            self.status.configure(text=str(error), text_color=DANGER)

    def loaded(self, result):
        self.known, self.assigned, printers, problem = result
        waiting = client.waiting_printers(self.known, self.assigned, printers)
        if problem:
            self.status.configure(text=str(problem), text_color=DANGER)
        else:
            count = len(printers)
            self.status.configure(text_color=MUTED, text="No printers added on this computer yet" if not count else
                                  f"{count} printer{'s' if count != 1 else ''} on this computer")
        # The rest of what the server says about a printer changes all the time.
        waiting = [{key: p.get(key) for key in ("name", "location", "quick_code")} for p in waiting]
        if (printers, waiting) == (self.shown, self.waiting):
            return  # redrawing would make the list flicker
        self.shown, self.waiting = printers, waiting
        for child in self.list.winfo_children():
            child.destroy()
        if waiting:
            label(self.list, "Assigned to you", 13, MUTED, weight="bold").pack(anchor="w", padx=6, pady=(0, 4))
            for printer in waiting:
                self.add_row(printer, waiting=True)
            if printers:
                label(self.list, "On this computer", 13, MUTED, weight="bold").pack(anchor="w", padx=6, pady=(8, 4))
        elif not printers:
            label(self.list, "Press \"Add a printer\" and type the quick code\nyour admin gave you.",
                  14, MUTED).pack(pady=60)
        for printer in printers:
            self.add_row(printer)
        # The scroll bar is always there; only show it when there is something to scroll.
        self.list.configure(scrollbar_button_color=BORDER if len(printers) + len(waiting) > 4 else BACKGROUND)

    def add_row(self, printer, waiting=False):
        row = ctk.CTkFrame(self.list, fg_color=SURFACE, corner_radius=10, border_width=1, border_color=BORDER)
        row.pack(fill="x", padx=(6, 8), pady=(0, 8))
        icon = ctk.CTkFrame(row, fg_color=ACCENT_SOFT, corner_radius=8, width=40, height=40)
        icon.pack(side="left", padx=12, pady=12)
        icon.pack_propagate(False)
        ctk.CTkLabel(icon, text="", image=picture("printer-light.png", "printer-dark.png", (22, 22))).pack(expand=True)
        if waiting:
            plain_button(row, "Add", lambda: self.open_dialog(printer), width=64, height=34).pack(
                side="right", padx=(0, 12))
        width = 210 if waiting else 290
        text = ctk.CTkFrame(row, fg_color="transparent")
        text.pack(side="left", fill="x", expand=True, padx=(0, 12), pady=8)
        label(text, printer["name"], 14, weight="bold", anchor="w", justify="left",
              wraplength=width, height=22).pack(anchor="w")
        if printer["location"]:
            label(text, printer["location"], 12, MUTED, anchor="w", justify="left",
                  wraplength=width, height=18).pack(anchor="w")

    def open_dialog(self, printer=None):
        AddPrinter(self, printer)


class AddPrinter(ctk.CTkToplevel):
    """The box for adding a printer by quick code. For an assigned `printer` it
    fills in the code and starts right away."""

    def __init__(self, printers: Printers, printer: dict | None = None):
        super().__init__(printers, fg_color=BACKGROUND)
        self.printers, self.app, self.assigned = printers, printers.app, printer
        self.working = False
        self.title("Add a printer")
        self.resizable(False, False)
        app = self.app
        app.update_idletasks()
        self.geometry(f"380x330+{app.winfo_rootx() + 30}+{app.winfo_rooty() + 110}")
        self.transient(app)
        soon(self, 250, lambda: set_icon(self))  # customtkinter sets its own icon first
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())

        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(fill="both", expand=True, padx=24, pady=20)
        self.heading = label(self.body, "Add a printer", 18, weight="bold", wraplength=330)
        self.heading.pack()
        self.hint = label(self.body, "Type the printer's 6-character quick code.", 13, MUTED, wraplength=330)
        self.hint.pack(pady=(2, 14))
        self.code = entry(self.body, width=230, height=54, justify="center",
                          font=ctk.CTkFont(family="Consolas" if FAMILY else "monospace", size=26, weight="bold"))
        self.code.pack()
        self.code.bind("<KeyRelease>", self.tidy_code)
        self.code.bind("<Return>", lambda _: self.add())
        self.message = label(self.body, "", 13, DANGER, wraplength=330)
        self.message.pack(pady=(12, 0))
        self.buttons = ctk.CTkFrame(self.body, fg_color="transparent")
        self.buttons.pack(side="bottom", fill="x")
        self.cancel = plain_button(self.buttons, "Cancel", self.close, width=120)
        self.cancel.pack(side="left")
        self.button = primary_button(self.buttons, "Add printer", self.add, width=196)
        self.button.pack(side="right")
        soon(self.code, 100, self.start)

    def start(self):
        self.grab_set()
        self.lift()
        self.code.focus_set()
        if self.assigned:
            self.code.insert(0, self.assigned["quick_code"])
            self.add()

    def close(self):
        if not self.working:  # it would go on without telling how it ended
            self.destroy()

    def tidy_code(self, _event=None):
        typed = self.code.get()
        code = client.clean_code(typed)
        if code != typed:
            self.code.delete(0, "end")
            self.code.insert(0, code)

    def add(self):
        if self.working:
            return
        self.tidy_code()
        code, server = self.code.get(), self.app.server
        self.set_working(True)
        self.progress("Checking the code...")

        def work():
            printer = client.check_code(code, server.printers())
            waiting = "Windows will ask for permission..." if platform.system() == "Windows" else "Adding it..."
            self.app.later(self, self.progress, f"Found {printer['name']}. {waiting}")
            return client.add_printer(server.address, code, lambda line: self.app.later(self, self.progress, line),
                                      certificate=server.certificate)
        self.app.background(self, work, self.finished, self.failed)

    def progress(self, text):
        self.message.configure(text=text, text_color=MUTED)

    def set_working(self, working):
        self.working = working
        state = "disabled" if working else "normal"
        for widget in (self.code, self.button, self.cancel):
            widget.configure(state=state)
        self.button.configure(text="Adding..." if working else "Add printer")

    def failed(self, error):
        self.set_working(False)
        if isinstance(error, client.SignedOut):
            self.destroy()
            self.app.signed_out("Please sign in again.")
            return
        self.message.configure(text=str(error), text_color=DANGER)
        self.code.focus_set()

    def finished(self, result):
        self.set_working(False)
        self.printers.refresh(now=True)
        if result["ok"]:
            self.show_result("Printer added", result["message"], GOOD, [result["note"]] if result.get("note") else [])
        elif result["log"]:
            self.show_result("Printer not added", result["message"], DANGER, result["log"])
        else:
            self.failed(result["message"])

    def show_result(self, heading, message, color, details):
        for widget in (self.hint, self.code, self.cancel, self.button):
            widget.destroy()
        self.heading.configure(text=heading)
        self.message.configure(text=message, text_color=color)
        if details:
            box = ctk.CTkTextbox(self.body, height=150, font=font(12), text_color=TEXT, fg_color=SURFACE,
                                 border_width=1, border_color=BORDER, corner_radius=8, wrap="word")
            box.pack(fill="both", expand=True, pady=(12, 14))
            box.insert("1.0", "\n".join(details))
            box.configure(state="disabled")
        done = primary_button(self.buttons, "Done", self.close)
        done.pack(fill="x")
        self.bind("<Return>", lambda _: self.close())
        done.focus_set()


def main():
    if "--version" in sys.argv:
        print(f"PrintBridge desktop {agent.__version__}")
        return
    if platform.system() == "Windows":
        import ctypes
        # Otherwise Windows groups the app with Python in the taskbar.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PrintBridge.Desktop")
    App().mainloop()


if __name__ == "__main__":
    main()

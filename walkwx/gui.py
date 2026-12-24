"""The setup window: double-click walkwx.exe, or run `python -m walkwx setup`.

What it saves goes through settings.py (tested on its own); its buttons run
the same code as the commands `check`, `test-sms` and `autorun`.
"""
import io
import os
import queue
import threading
import traceback
import webbrowser
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__, cli, files, settings, windows
from . import config as configlib

TEMPLATE_URL = "https://github.com/RustyJCode/walk-weather-app/raw/main/sheet/walk-schedule.xlsx"
GUIDE_URL = "https://github.com/RustyJCode/walk-weather-app/blob/main/WINDOWS.md"
CLICKSEND_URL = "https://www.clicksend.com/"
HIDDEN = "•"            # what the API key shows as while hidden
GREY = "#555555"


class SetupWindow:
    def __init__(self, root, config_path=None):
        self.root = root
        self.path = Path(config_path) if config_path else configlib.DEFAULT_PATH
        self.form = settings.load_form(self.path)
        self.results = queue.Queue()
        self.busy = False
        self.buttons = []
        # The people list lives here, not in the table widget: Tk can hand
        # number-like text back as a number ("0491570157" losing its 0).
        self.people = {}
        self.exit_code = 0
        self.tz_by_label = dict(settings.TIMEZONES)
        self.label_by_tz = {tz: label for label, tz in settings.TIMEZONES}

        root.title(f"walkwx {__version__}: weather texts for walking groups")
        self._make_vars()
        self._build()
        self._fill(self.form)
        self.saved = self._snapshot()
        self.refresh_status()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._poll)
        root.after(60_000, self._tick)

    # --- layout -------------------------------------------------------------

    def _make_vars(self):
        self.v_user, self.v_key = tk.StringVar(), tk.StringVar()
        self.v_show = tk.BooleanVar(value=False)
        self.v_name, self.v_number = tk.StringVar(), tk.StringVar()
        self.v_me_too = tk.BooleanVar(value=True)
        self.v_tz = tk.StringVar()
        self.v_new_name, self.v_new_number = tk.StringVar(), tk.StringVar()
        self.v_sheet = tk.StringVar()
        self.v_auto, self.v_status = tk.StringVar(), tk.StringVar()

    def _button(self, parent, text, command):
        b = ttk.Button(parent, text=text, command=command)
        self.buttons.append(b)
        return b

    @staticmethod
    def _hint(parent, text, row, column=0, columnspan=3):
        ttk.Label(parent, text=text, foreground=GREY, wraplength=430, justify="left").grid(
            row=row, column=column, columnspan=columnspan, sticky="w", pady=(4, 0))

    def _section(self, parent, title, row, column, columnspan=1, rowspan=1):
        f = ttk.LabelFrame(parent, text=title, padding=8)
        f.grid(row=row, column=column, columnspan=columnspan, rowspan=rowspan,
               sticky="nsew", padx=4, pady=4)
        f.columnconfigure(1, weight=1)
        return f

    def _build(self):
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.columnconfigure(1, weight=1)

        top = ttk.Frame(outer)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 4))
        ttk.Label(top, text="Fill in 1 to 4 and press Save. Then send yourself a test text, check "
                            "your sheet, and turn automatic texts on.",
                  wraplength=760, justify="left").pack(side="left")
        ttk.Button(top, text="Help", command=lambda: webbrowser.open(GUIDE_URL)).pack(side="right")

        # 1. ClickSend
        f = self._section(outer, "1. ClickSend: the service that sends the texts", 1, 0)
        ttk.Label(f, text="Username").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.v_user).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(f, text="Open ClickSend",
                   command=lambda: webbrowser.open(CLICKSEND_URL)).grid(row=0, column=2)
        ttk.Label(f, text="API key").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.key_entry = ttk.Entry(f, textvariable=self.v_key, show=HIDDEN)
        self.key_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=(4, 0))
        ttk.Checkbutton(f, text="Show", variable=self.v_show,
                        command=self._toggle_key).grid(row=1, column=2, sticky="w", pady=(4, 0))
        self._hint(f, "Both are in your ClickSend account, under Developers > API Credentials.", 2)

        # 2. You
        f = self._section(outer, "2. You (the organiser)", 2, 0)
        ttk.Label(f, text="Your name").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.v_name).grid(row=0, column=1, columnspan=2, sticky="ew", padx=6)
        ttk.Label(f, text="Your mobile").grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(f, textvariable=self.v_number).grid(row=1, column=1, columnspan=2, sticky="ew",
                                                      padx=6, pady=(4, 0))
        ttk.Checkbutton(f, text="Send me the weather texts too", variable=self.v_me_too).grid(
            row=2, column=1, columnspan=2, sticky="w", padx=6, pady=(4, 0))
        ttk.Label(f, text="Home time zone").grid(row=3, column=0, sticky="w", pady=(4, 0))
        ttk.Combobox(f, textvariable=self.v_tz, state="readonly",
                     values=[label for label, _ in settings.TIMEZONES]).grid(
            row=3, column=1, columnspan=2, sticky="ew", padx=6, pady=(4, 0))
        self._hint(f, "You also get a text if something goes wrong. The time zone is only for "
                      "those: walk texts use the local time where each walk is.", 4)

        # 3. The group
        f = self._section(outer, "3. Other people in the group", 1, 1, rowspan=2)
        f.columnconfigure(3, weight=1)
        self.tree = ttk.Treeview(f, columns=("name", "number"), show="headings", height=6,
                                 selectmode="extended")
        self.tree.heading("name", text="Name")
        self.tree.heading("number", text="Mobile")
        self.tree.column("name", width=170)
        self.tree.column("number", width=150)
        self.tree.grid(row=0, column=0, columnspan=4, sticky="nsew")
        scroll = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=4, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        ttk.Label(f, text="Name").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(f, textvariable=self.v_new_name, width=16).grid(row=1, column=1, sticky="ew",
                                                                  padx=6, pady=(6, 0))
        ttk.Label(f, text="Mobile").grid(row=1, column=2, sticky="w", pady=(6, 0))
        number_entry = ttk.Entry(f, textvariable=self.v_new_number, width=14)
        number_entry.grid(row=1, column=3, sticky="ew", padx=6, pady=(6, 0))
        number_entry.bind("<Return>", lambda _event: self.add_person())
        row = ttk.Frame(f)
        row.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Button(row, text="Add to the group", command=self.add_person).pack(side="left")
        ttk.Button(row, text="Remove selected", command=self.remove_people).pack(side="left", padx=6)
        self._hint(f, "Ask people before adding them. Their numbers stay on this computer: "
                      "never put them in the Google Sheet.", 3, columnspan=4)

        # 4. The sheet
        f = self._section(outer, "4. Walk schedule (your Google Sheet)", 3, 0, columnspan=2)
        ttk.Label(f, text="Published CSV link").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.v_sheet).grid(row=0, column=1, sticky="ew", padx=6)
        links = ttk.Frame(f)
        links.grid(row=0, column=2, sticky="e")
        ttk.Button(links, text="Get the sheet template",
                   command=lambda: webbrowser.open(TEMPLATE_URL)).pack(side="left")
        self._hint(f, "In Google Sheets: File > Share > Publish to web > Schedule > "
                      "Comma-separated values (.csv) > Publish, then paste the link here.",
                   1, columnspan=3)

        # Buttons
        actions = ttk.Frame(outer)
        actions.grid(row=4, column=0, columnspan=2, sticky="w", padx=4, pady=(4, 4))
        self._button(actions, "Save", self.save).pack(side="left")
        self._button(actions, "Send me a test text", self.test_text).pack(side="left", padx=6)
        self._button(actions, "Check my sheet", self.check_sheet).pack(side="left")

        # Automatic texts
        f = self._section(outer, "Automatic texts", 5, 0, columnspan=2)
        ttk.Label(f, textvariable=self.v_auto, justify="left", wraplength=760).grid(
            row=0, column=0, columnspan=2, sticky="w")
        row = ttk.Frame(f)
        row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self._button(row, "Turn on", self.turn_on).pack(side="left")
        self._button(row, "Turn off", self.turn_off).pack(side="left", padx=6)
        ttk.Button(row, text="Open the log", command=self.open_log).pack(side="left")
        self._hint(f, "Leave this computer on and signed in (a locked screen is fine), and set it "
                      "not to sleep while you're away: texts only go out while it's awake.",
                   2, columnspan=2)

        ttk.Label(outer, textvariable=self.v_status, foreground=GREY).grid(
            row=6, column=0, columnspan=2, sticky="w", padx=4)

    # --- form <-> widgets ---------------------------------------------------

    def _fill(self, form):
        self.v_user.set(form.username)
        self.v_key.set(form.api_key)
        self.v_name.set(form.organiser_name)
        self.v_number.set(form.organiser_number)
        self.v_me_too.set(form.organiser_gets_texts)
        self.v_tz.set(self.label_by_tz.get(form.timezone, settings.TIMEZONES[0][0]))
        self.v_sheet.set(form.schedule)
        self.tree.delete(*self.tree.get_children())
        self.people = {}
        for name, number in form.others:
            self._add_row(name, number)

    def _read(self):
        others = [self.people[i] for i in self.tree.get_children() if i in self.people]
        return settings.Form(
            username=self.v_user.get(), api_key=self.v_key.get(),
            organiser_name=self.v_name.get(), organiser_number=self.v_number.get(),
            organiser_gets_texts=self.v_me_too.get(), others=others,
            schedule=self.v_sheet.get(),
            timezone=self.tz_by_label.get(self.v_tz.get(), "Australia/Sydney"),
            keep=self.form.keep)

    def _snapshot(self):
        return settings.to_toml(self._read())

    def _toggle_key(self):
        self.key_entry.configure(show="" if self.v_show.get() else HIDDEN)

    def say(self, text):
        self.v_status.set(text)

    # --- buttons ------------------------------------------------------------

    def _add_row(self, name, number):
        iid = self.tree.insert("", "end", values=(name, number))
        self.people[iid] = (name, number)

    def add_person(self):
        name, number = self.v_new_name.get().strip(), self.v_new_number.get().strip()
        if not name or not number:
            messagebox.showinfo("Add someone", "Type their name and mobile number first.",
                                parent=self.root)
            return
        try:
            configlib.normalise_number(number)
        except configlib.ConfigError:
            messagebox.showwarning("Add someone", f"{number!r} doesn't look like a mobile number. "
                                   "Use 04xx xxx xxx or +614xx xxx xxx.", parent=self.root)
            return
        self._add_row(name, number)
        self.v_new_name.set("")
        self.v_new_number.set("")

    def remove_people(self):
        chosen = self.tree.selection()
        if not chosen:
            messagebox.showinfo("Remove", "Click a name in the list first.", parent=self.root)
            return
        for iid in chosen:
            self.people.pop(iid, None)
        self.tree.delete(*chosen)

    def save(self, show=True):
        """Save the form. Returns True if it was saved."""
        form = self._read()
        found = settings.save_form(self.path, form)
        if found:
            if show:
                messagebox.showwarning("Please check", "\n\n".join(found), parent=self.root)
            self.say("Not saved yet: see the message.")
            return False
        self.form = form
        self.saved = self._snapshot()
        self.say(f"Saved ({self.path}).")
        return True

    def test_text(self):
        if not self.save():
            return
        if not self.v_user.get().strip() or not self.v_key.get().strip():
            messagebox.showinfo("Test text", "Fill in your ClickSend username and API key first.",
                                parent=self.root)
            return

        def job():
            return cli.test_sms(cli.Runtime(configlib.load(self.path)), everyone=False)

        def done(result, error, output):
            if error:
                messagebox.showerror("The test text didn't go", str(error), parent=self.root)
                self.say("The test text didn't go.")
            else:
                messagebox.showinfo("Test text sent", "ClickSend accepted a test text to "
                                    f"{self.v_name.get().strip()}. It can take a minute or two "
                                    "to arrive.", parent=self.root)
                self.say("Test text sent.")
        self._background("Sending a test text", job, done)

    def check_sheet(self):
        if not self.save():
            return

        def job():
            return cli.check(cli.Runtime(configlib.load(self.path)))

        def done(result, error, output):
            good = result == 0 and error is None
            self._show_text("Your sheet looks good" if good else "Something to fix",
                            output.strip() or "(nothing to show)")
            self.say("Sheet checked: all good." if good else "The check found something to fix.")
        self._background("Checking your sheet against BoM's forecast places", job, done)

    def turn_on(self):
        if not windows.AVAILABLE:
            messagebox.showinfo("Automatic texts", "On Linux, automatic runs use cron: see step 5 "
                                "of the README.", parent=self.root)
            return
        if not self.save():
            return
        if not self.v_sheet.get().strip() and not messagebox.askyesno(
                "No sheet yet", "There's no sheet link yet, so there's nothing to send. "
                "Turn automatic texts on anyway?", parent=self.root):
            return
        where = windows.risky_location()
        if where and not messagebox.askyesno(
                "Move walkwx first?",
                f"This copy of walkwx is in {where}. Automatic texts stop if it's moved or "
                "deleted.\n\nBest: move walkwx.exe to a folder of its own (for example "
                "Documents\\walkwx), open it from there and click Turn on again.\n\n"
                "Turn on from here anyway?", parent=self.root):
            return
        self._background("Turning automatic texts on", windows.turn_on, self._after_autorun)

    def turn_off(self):
        if not windows.AVAILABLE:
            return
        self._background("Turning automatic texts off", windows.turn_off, self._after_autorun)

    def _after_autorun(self, result, error, output):
        if error:
            messagebox.showerror("Automatic texts", str(error), parent=self.root)
            self.say("Automatic texts: something went wrong (see the message).")
        else:
            self.say(result)
        self.refresh_status()

    def open_log(self):
        path = files.log_path()
        if not path.exists():
            messagebox.showinfo("Log", "There's no log yet. walkwx writes to it when automatic "
                                "texts send something or hit a problem.", parent=self.root)
            return
        if hasattr(os, "startfile"):
            os.startfile(path)                       # Windows: opens in Notepad
        else:
            webbrowser.open(path.as_uri())

    # --- status -------------------------------------------------------------

    def _state_folder(self):
        try:
            return configlib.load(self.path).state_dir
        except configlib.ConfigError:
            return files.state_dir()

    def refresh_status(self):
        if windows.AVAILABLE:
            text = windows.describe(*windows.status())
        else:
            text = "Automatic texts: on Linux these come from cron (see the README)."
        last = cli.read_last_run(self._state_folder())
        if last:
            when, ok = last
            text += (f"\nLast automatic run: {when:%a %d %b %H:%M}, "
                     + ("all fine." if ok else "with a problem: see the log."))
        self.v_auto.set(text)

    def _tick(self):
        self.refresh_status()
        self.root.after(60_000, self._tick)

    # --- running things without freezing the window ---------------------------

    def _background(self, what, fn, done):
        if self.busy:
            return
        self.busy = True
        for b in self.buttons:
            b.state(["disabled"])
        self.say(what + "...")

        def work():
            out, result, error = io.StringIO(), None, None
            try:
                with redirect_stdout(out), redirect_stderr(out):
                    result = fn()
            except Exception as e:                   # shown to the person, not lost
                error = e
                out.write("\n" + "".join(traceback.format_exception_only(type(e), e)))
            self.results.put((done, result, error, out.getvalue()))
        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        try:
            while True:
                done, result, error, output = self.results.get_nowait()
                self.busy = False
                for b in self.buttons:
                    b.state(["!disabled"])
                done(result, error, output)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _show_text(self, title, text):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        box = ScrolledText(win, wrap="word", width=100, height=24)
        box.pack(fill="both", expand=True, padx=8, pady=8)
        box.insert("1.0", text)
        box.configure(state="disabled")
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 8))

    def on_close(self):
        if self._snapshot() != self.saved:
            answer = messagebox.askyesnocancel("Save changes?", "Save your changes before closing?",
                                               parent=self.root)
            if answer is None:
                return
            if answer and not self.save():
                return
        self.root.destroy()

    # --- the automatic build check (WALKWX_GUI_SMOKE) ----------------------------

    def smoke(self):
        """Fill in the form, save it, read it back, close. Used by the Windows
        build on GitHub to prove the window works; never shown to people."""
        self.v_name.set("Test Organiser")
        self.v_number.set("0491 570 156")
        self.v_new_name.set("Test Walker")
        self.v_new_number.set("0491 570 157")
        self.add_person()
        self.v_sheet.set("https://example.invalid/pub?output=csv")
        saved = self.save(show=False)
        read_back = False
        if saved:
            try:
                cfg = configlib.load(self.path)
                read_back = [p["name"] for p in cfg.group] == ["Test Organiser", "Test Walker"]
            except configlib.ConfigError as e:
                print(f"smoke: {e}")
        self.refresh_status()
        print(f"smoke: window built; saved={saved}; read back={read_back}; "
              f"{self.v_auto.get().splitlines()[0]}")
        self.exit_code = 0 if saved and read_back else 1
        self.root.destroy()


def _sharp_text_on_windows():
    """Without this, Windows blurs the window on high-resolution screens."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def main(config_path=None):
    _sharp_text_on_windows()
    root = tk.Tk()
    window = SetupWindow(root, config_path)
    if os.environ.get("WALKWX_GUI_SMOKE"):
        root.after(500, window.smoke)
    root.mainloop()
    return window.exit_code

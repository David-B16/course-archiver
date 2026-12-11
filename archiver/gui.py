"""The Course Archiver window (tkinter, which comes with Python, so nothing extra to install)."""

import datetime as _dt
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import traceback
import webbrowser
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import VERSION, browser, canvas, coursera, library, perusall, server
from .core import ApiError, Cancelled, Reporter, load_manifest, safe_name

SETTINGS = Path.home() / ".course_archiver.json"
PAD = 10
SCALE = 1.0  # screen DPI / 96, set when the window opens


def px(n):
    return int(round(n * SCALE))


def default_output():
    docs = Path.home() / "Documents"
    return str((docs if docs.is_dir() else Path.home()) / "Course Archive")


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(data):
    try:
        SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------
# Small widgets
# --------------------------------------------------------------------------

class CourseTable(ttk.Frame):
    """A list of courses with a tick box in the first column."""

    ON, OFF = "☑", "☐"

    def __init__(self, master, columns, widths):
        super().__init__(master)
        cols = ["pick"] + [c.lower() for c in columns]
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=9, selectmode="extended")
        self.tree.heading("pick", text="✔", command=self.toggle_all)
        self.tree.column("pick", width=px(36), stretch=False, anchor="center")
        for c, w in zip(columns, widths):
            self.tree.heading(c.lower(), text=c)
            self.tree.column(c.lower(), width=px(w), minwidth=px(60), stretch=(c == columns[0]), anchor="w")
        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", self._space)
        self.data = {}

    def clear(self):
        self.tree.delete(*self.tree.get_children())
        self.data = {}

    def add(self, key, values, obj, checked=True):
        if key in self.data:
            return
        self.data[key] = obj
        self.tree.insert("", "end", iid=key, values=[self.ON if checked else self.OFF] + list(values))

    def _set(self, iid, on):
        vals = list(self.tree.item(iid, "values"))
        vals[0] = self.ON if on else self.OFF
        self.tree.item(iid, values=vals)

    def _is_on(self, iid):
        return self.tree.item(iid, "values")[0] == self.ON

    def _click(self, e):
        if self.tree.identify_region(e.x, e.y) == "cell" and self.tree.identify_column(e.x) == "#1":
            iid = self.tree.identify_row(e.y)
            if iid:
                self._set(iid, not self._is_on(iid))
                return "break"

    def _space(self, _e):
        for iid in self.tree.selection():
            self._set(iid, not self._is_on(iid))
        return "break"

    def toggle_all(self):
        kids = self.tree.get_children()
        on = not all(self._is_on(i) for i in kids)
        for i in kids:
            self._set(i, on)

    def checked(self):
        return [self.data[i] for i in self.tree.get_children() if self._is_on(i)]


def help_dialog(parent, title, steps, note="", button=None):
    win = tk.Toplevel(parent)
    win.title(title)
    win.transient(parent)
    win.resizable(False, False)
    frm = ttk.Frame(win, padding=16)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text=title, style="H2.TLabel").pack(anchor="w", pady=(0, 8))
    for i, s in enumerate(steps, 1):
        ttk.Label(frm, text="%d.  %s" % (i, s), wraplength=480, justify="left").pack(anchor="w", pady=2)
    if note:
        ttk.Label(frm, text=note, wraplength=480, justify="left", style="Muted.TLabel").pack(anchor="w", pady=(10, 0))
    row = ttk.Frame(frm)
    row.pack(fill="x", pady=(14, 0))
    if button:
        ttk.Button(row, text=button[0], command=button[1]).pack(side="left")
    ttk.Button(row, text="Close", command=win.destroy).pack(side="right")
    win.grab_set()


def secret_entry(parent, var, width=48):
    """A hidden entry with a 'Show' tick box."""
    box = ttk.Frame(parent)
    ent = ttk.Entry(box, textvariable=var, show="•", width=width)
    ent.pack(side="left", fill="x", expand=True)
    shown = tk.BooleanVar(value=False)
    ttk.Checkbutton(box, text="Show", variable=shown,
                    command=lambda: ent.configure(show="" if shown.get() else "•")).pack(side="left", padx=(6, 0))
    return box


# --------------------------------------------------------------------------
# Platform tabs
# --------------------------------------------------------------------------

class CanvasTab(ttk.Frame):
    def __init__(self, app, nb):
        super().__init__(nb, padding=PAD)
        self.app = app
        self.cv = None
        self.me = None
        s = app.settings
        self.url = tk.StringVar(value=s.get("canvas_url", ""))
        self.token = tk.StringVar()
        self.skip_files = tk.BooleanVar(value=False)
        self.max_mb = tk.StringVar(value=str(s.get("max_mb", "")))
        self.inbox = tk.BooleanVar(value=True)
        self.personal = tk.BooleanVar(value=True)

        form = ttk.Frame(self)
        form.pack(fill="x")
        ttk.Label(form, text="Canvas address").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.url, width=50).grid(row=0, column=1, sticky="we", pady=3)
        ttk.Label(form, text="e.g. https://alueducation.instructure.com", style="Muted.TLabel").grid(
            row=0, column=2, sticky="w", padx=8)
        ttk.Label(form, text="Access token").grid(row=1, column=0, sticky="w", pady=3)
        secret_entry(form, self.token).grid(row=1, column=1, sticky="we", pady=3)
        ttk.Button(form, text="How do I get one?", style="Link.TButton", command=self.help).grid(
            row=1, column=2, sticky="w", padx=4)
        form.columnconfigure(1, weight=1)

        row = ttk.Frame(self)
        row.pack(fill="x", pady=(8, 6))
        self.connect_btn = ttk.Button(row, text="Connect and list my courses", style="Accent.TButton", command=self.connect)
        self.connect_btn.pack(side="left")
        self.who = ttk.Label(row, text="", style="Muted.TLabel")
        self.who.pack(side="left", padx=10)

        self.table = CourseTable(self, ["Course", "Term", "Code", "Last saved"], [330, 150, 110, 95])
        self.table.pack(fill="both", expand=True)

        opts = ttk.Frame(self)
        opts.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(opts, text="Save Inbox messages", variable=self.inbox).pack(side="left")
        ttk.Checkbutton(opts, text="Save my personal files", variable=self.personal).pack(side="left", padx=12)
        ttk.Checkbutton(opts, text="Text only (skip files)", variable=self.skip_files).pack(side="left")
        ttk.Label(opts, text="   Skip files over").pack(side="left")
        ttk.Entry(opts, textvariable=self.max_mb, width=6).pack(side="left", padx=3)
        ttk.Label(opts, text="MB").pack(side="left")
        go = ttk.Frame(self)
        go.pack(fill="x", pady=(8, 0))
        ttk.Label(go, text="Tip: re-running is safe. Files you already saved are skipped.", style="Muted.TLabel").pack(side="left")
        self.save_btn = ttk.Button(go, text="Save selected courses", style="Accent.TButton", command=self.save,
                                   state="disabled")
        self.save_btn.pack(side="right")

    def help(self):
        url = canvas.normalize_url(self.url.get())
        help_dialog(self, "Getting a Canvas access token", [
            "Sign in to Canvas in your browser, then open Account → Settings.",
            "Scroll to Approved Integrations and click + New Access Token.",
            "Purpose: Archive my courses. Set the expiry date a few days from now. Click Generate Token.",
            "Copy the token and paste it into the Access token box here.",
        ], "Treat the token like a password. This app never saves it. When you are done, delete it in Canvas "
           "(Account → Settings → Approved Integrations). If there is no + New Access Token button, your school has "
           "turned it off: use Canvas's own Download Submissions and ePub exports instead.",
            ("Open Canvas settings", lambda: webbrowser.open(url + "/profile/settings")) if url else None)

    def connect(self):
        url = canvas.normalize_url(self.url.get())
        token = self.token.get().strip()
        if not url or not token:
            messagebox.showinfo("Canvas", "Fill in your Canvas address and access token first.", parent=self)
            return
        self.app.settings["canvas_url"] = url
        self.app.persist()

        def work(rep):
            cv = canvas.Canvas(url, token, rep)
            me = cv.me()
            rep.log("Signed in to Canvas as %s. Looking for courses…" % me.get("name"))
            usable, blocked = cv.list_courses()
            return cv, me, usable, blocked

        def done(res):
            self.cv, self.me, usable, blocked = res
            self.who.configure(text="Signed in as %s · %d courses" % (self.me.get("name"), len(usable)))
            saved = {r.get("id"): r.get("saved") for r in load_manifest(self.app.root())["courses"].values()
                     if r.get("platform") == "Canvas"}
            self.table.clear()
            for c in usable:
                self.table.add(str(c["id"]), [c.get("name"), (c.get("term") or {}).get("name") or "",
                                              c.get("course_code") or "", saved.get(c["id"], "")], c)
            if blocked:
                self.app.log("%d more courses are closed by date and can't be opened through Canvas's API." % len(blocked))
            self.save_btn.configure(state="normal" if usable else "disabled")

        def failed(e):
            if isinstance(e, ApiError) and e.status == 401:
                return "Canvas rejected the token. Check you copied all of it and that it hasn't expired."
            if isinstance(e, ApiError):
                return "Couldn't reach Canvas at %s.\n\n%s" % (url, e)

        self.app.run_task("Connecting to Canvas…", work, done, failed)

    def save(self):
        courses = self.table.checked()
        if not courses:
            messagebox.showinfo("Canvas", "Tick at least one course.", parent=self)
            return
        try:
            max_mb = float(self.max_mb.get() or 0)
        except ValueError:
            max_mb = 0
        self.app.settings["max_mb"] = self.max_mb.get()
        self.app.persist()
        root = self.app.root()
        cv, owner = self.cv, (self.me or {}).get("name")
        opts = dict(max_file_mb=max_mb, skip_files=self.skip_files.get(), inbox=self.inbox.get(),
                    personal_files=self.personal.get(), owner=owner)

        def work(rep):
            cv.r = rep
            res = canvas.run_export(root, cv, courses, rep, **opts)
            rep.log("Building the archive home page and search…")
            library.rebuild(root)
            perusall.sync_from_canvas(root)
            return res

        self.app.run_task("Saving %d Canvas course%s…" % (len(courses), "s" if len(courses) > 1 else ""), work,
                          self.app.finished)


class CourseraTab(ttk.Frame):
    QUALITY_LABELS = ["Don't download videos", "360p (small files)", "540p", "720p (HD)", "1080p (very large)"]

    def __init__(self, app, nb):
        super().__init__(nb, padding=PAD)
        self.app = app
        self.cr = None
        s = app.settings
        self.cookie = tk.StringVar()
        self.link = tk.StringVar()
        q = s.get("quality", "none")
        self.quality = tk.StringVar(value=self.QUALITY_LABELS[coursera.QUALITIES.index(q)] if q in coursera.QUALITIES
                                    else self.QUALITY_LABELS[0])
        self.lang = tk.StringVar(value=s.get("lang", "en"))
        self.skip_files = tk.BooleanVar(value=False)

        form = ttk.Frame(self)
        form.pack(fill="x")
        ttk.Label(form, text="Coursera sign-in cookie").grid(row=0, column=0, sticky="w", pady=3)
        secret_entry(form, self.cookie).grid(row=0, column=1, sticky="we", pady=3)
        ttk.Button(form, text="Where do I find it?", style="Link.TButton", command=self.help).grid(
            row=0, column=2, sticky="w", padx=4)
        ttk.Button(form, text="Sign in with the capture browser", command=self.browser_signin).grid(
            row=1, column=1, sticky="w", pady=(2, 0))
        ttk.Label(form, text="Easiest if you reach Coursera through Canvas (ALU single sign-on).",
                  style="Muted.TLabel").grid(row=1, column=1, sticky="e", pady=(2, 0))
        form.columnconfigure(1, weight=1)

        row = ttk.Frame(self)
        row.pack(fill="x", pady=(8, 6))
        ttk.Button(row, text="Connect and list my courses", style="Accent.TButton", command=self.connect).pack(side="left")
        self.who = ttk.Label(row, text="", style="Muted.TLabel")
        self.who.pack(side="left", padx=10)

        add = ttk.Frame(self)
        add.pack(fill="x", pady=(0, 6))
        ttk.Label(add, text="Or add a course by its link:").pack(side="left")
        ttk.Entry(add, textvariable=self.link, width=48).pack(side="left", padx=6, fill="x", expand=True)
        ttk.Button(add, text="Add", command=self.add_link).pack(side="left")

        self.table = CourseTable(self, ["Course", "Link", "Last saved"], [330, 270, 95])
        self.table.pack(fill="both", expand=True)

        opts = ttk.Frame(self)
        opts.pack(fill="x", pady=(8, 0))
        ttk.Label(opts, text="Videos").pack(side="left")
        ttk.Combobox(opts, textvariable=self.quality, values=self.QUALITY_LABELS, state="readonly", width=20).pack(
            side="left", padx=(4, 12))
        ttk.Label(opts, text="Transcript language").pack(side="left")
        ttk.Entry(opts, textvariable=self.lang, width=5).pack(side="left", padx=(4, 12))
        ttk.Checkbutton(opts, text="Text only (no slides or videos)", variable=self.skip_files).pack(side="left")
        go = ttk.Frame(self)
        go.pack(fill="x", pady=(8, 0))
        ttk.Label(go, text="Videos are large: about 5-15 MB per lecture at 360p.", style="Muted.TLabel").pack(side="left")
        ttk.Button(go, text="Save selected courses", style="Accent.TButton", command=self.save).pack(side="right")

    def browser_signin(self):
        """Pick up the Coursera sign-in from the capture browser, so SSO through Canvas just works."""
        if not browser.is_running():
            try:
                browser.start(self.app.settings.get("canvas_url") or "https://www.coursera.org")
            except browser.BrowserError as e:
                messagebox.showerror("Coursera", str(e), parent=self)
                return
            messagebox.showinfo("Coursera", "A separate browser window opened. In it, sign in to Canvas and open one of "
                                "your Coursera courses from its Canvas link (or sign in at coursera.org).\n\nWhen you "
                                "can see your Coursera course, come back and click \"Sign in with the capture browser\" "
                                "again.", parent=self)
            return
        try:
            cookies = browser.cookies_for("https://www.coursera.org")
        except browser.BrowserError as e:
            messagebox.showerror("Coursera", str(e), parent=self)
            return
        cauth = next((c["value"] for c in cookies if c.get("name") == "CAUTH" and c.get("value")), None)
        if not cauth:
            messagebox.showinfo("Coursera", "The capture browser isn't signed in to Coursera yet. Open one of your "
                                "Coursera courses in it (through Canvas), then try again.", parent=self)
            browser.start("https://www.coursera.org")
            return
        self.cookie.set(cauth)
        self.cr = None
        self.app.log("Coursera: using the sign-in from the capture browser.")
        self.connect()

    def help(self):
        help_dialog(self, "Signing in to Coursera", [
            "Easiest: click \"Sign in with the capture browser\", open Coursera through your Canvas course link in "
            "the window that appears, then click the button again. The app picks up your sign-in by itself.",
            "Or by hand: open coursera.org in Chrome or Edge and sign in (with your ALU login if that's how you use Coursera).",
            "Press F12 to open the developer tools, then pick the Application tab (in Firefox: Storage).",
            "On the left, open Cookies and click https://www.coursera.org.",
            "Find the row named CAUTH. Double-click its Value, copy it, and paste it here.",
        ], "The sign-in cookie works like a password: the app sends it only to coursera.org and never saves it. Signing out "
           "of Coursera in your browser ends it. Coursera allows downloads for your own personal use only.",
            ("Open coursera.org", lambda: webbrowser.open("https://www.coursera.org")))

    def client(self, rep=None):
        if self.cr is None or self.cr._auth.get("Cookie", "").split("=", 1)[-1] != self.cookie.get().strip().split("=", 1)[-1]:
            self.cr = coursera.Coursera(self.cookie.get(), rep)
        if rep:
            self.cr.r = rep
        return self.cr

    def saved_map(self):
        return {r.get("slug"): r.get("saved") for r in load_manifest(self.app.root())["courses"].values()
                if r.get("platform") == "Coursera"}

    def add_row(self, c, saved):
        self.table.add(c["slug"], [c.get("name") or c["slug"], "coursera.org/learn/" + c["slug"], saved.get(c["slug"], "")], c)

    def connect(self):
        if not self.cookie.get().strip():
            messagebox.showinfo("Coursera", "Paste your Coursera sign-in cookie first (see \"Where do I find it?\").",
                                parent=self)
            return

        def work(rep):
            cr = self.client(rep)
            courses = cr.list_courses()
            return courses

        def done(courses):
            saved = self.saved_map()
            for c in courses:
                if c.get("slug"):
                    self.add_row(c, saved)
            self.who.configure(text="Signed in · %d courses" % len(courses))

        def failed(e):
            if isinstance(e, ApiError) and e.status in (401, 403):
                return ("Coursera didn't accept the cookie. Copy the CAUTH value again from a browser where you're "
                        "signed in to Coursera.")

        self.app.run_task("Connecting to Coursera…", work, done, failed)

    def add_link(self):
        slug = coursera.parse_course_ref(self.link.get())
        if not slug:
            messagebox.showinfo("Coursera", "Paste a course link like https://www.coursera.org/learn/course-name",
                                parent=self)
            return
        self.add_row({"slug": slug, "name": slug.replace("-", " ").title(), "from_link": True}, self.saved_map())
        self.link.set("")

    def save(self):
        courses = self.table.checked()
        if not courses:
            messagebox.showinfo("Coursera", "Connect or add a course link, then tick the courses to save.", parent=self)
            return
        q = coursera.QUALITIES[self.QUALITY_LABELS.index(self.quality.get())]
        self.app.settings.update(quality=q, lang=self.lang.get().strip() or "en")
        self.app.persist()
        root = self.app.root()
        lang, skip = self.lang.get().strip() or "en", self.skip_files.get()

        def work(rep):
            cr = self.client(rep)
            res = coursera.run_export(root, cr, courses, rep, quality=q, lang=lang, skip_files=skip)
            rep.log("Building the archive home page and search…")
            library.rebuild(root)
            return res

        self.app.run_task("Saving %d Coursera course%s…" % (len(courses), "s" if len(courses) > 1 else ""), work,
                          self.app.finished)


class PerusallTab(ttk.Frame):
    def __init__(self, app, nb):
        super().__init__(nb, padding=PAD)
        self.app = app
        ttk.Label(self, wraplength=px(840), justify="left", text=(
            "Perusall has no student export, so the app records what you see instead. 1) Click Open capture "
            "browser and sign in to Canvas in that window. 2) Open a Perusall reading through its Canvas link and set "
            "the view the way you want it saved (for example with the comments panel open). 3) Select the reading "
            "below and click Capture page to PDF. The app scrolls through it and saves it as one long PDF page."
        )).pack(anchor="w")
        ttk.Label(self, wraplength=px(840), justify="left", style="Muted.TLabel", text=(
            "Publisher readings are licensed: keep the PDFs for your own study and don't share them. You can also "
            "capture My scores, or attach files and paste notes by hand."
        )).pack(anchor="w", pady=(4, 8))

        cap = ttk.Frame(self)
        cap.pack(fill="x", pady=(0, 6))
        ttk.Button(cap, text="Open capture browser", command=self.open_browser).pack(side="left")
        ttk.Button(cap, text="Capture page to PDF…", style="Accent.TButton", command=self.capture).pack(side="left", padx=6)
        ttk.Button(cap, text="Forget browser sign-ins", style="Link.TButton", command=self.forget).pack(side="right")

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 6))
        ttk.Button(top, text="Find readings in my Canvas archive", command=self.sync).pack(side="left")
        ttk.Button(top, text="Add a course…", command=self.add_course).pack(side="left", padx=6)
        ttk.Button(top, text="Add a reading…", command=self.add_reading).pack(side="left")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(body, columns=("due", "saved"), height=10, selectmode="browse")
        self.tree.heading("#0", text="Course / reading")
        self.tree.heading("due", text="Due")
        self.tree.heading("saved", text="My notes & files")
        self.tree.column("#0", width=px(430))
        self.tree.column("due", width=px(110))
        self.tree.column("saved", width=px(150))
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.edit_notes())

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="Attach files…", command=self.attach).pack(side="left")
        ttk.Button(actions, text="Paste my notes…", command=self.edit_notes).pack(side="left", padx=6)
        ttk.Button(actions, text="Open in browser", command=self.open_page).pack(side="right")
        self.refresh()

    def refresh(self):
        open_items = {self.tree.item(i, "text") for i in self.tree.get_children() if self.tree.item(i, "open")}
        keep = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        root = self.app.root()
        for folder, data in perusall.load_courses(root).items():
            readings = data.get("readings", [])
            node = self.tree.insert("", "end", iid="c|" + folder, text=data.get("title") or folder,
                                    values=("", "%d readings" % len(readings)),
                                    open=(data.get("title") in open_items) or len(open_items) == 0)
            titles = [r.get("title") for r in readings]
            if perusall.SCORES not in titles:
                readings = readings + [perusall.new_reading(perusall.SCORES)]
            for r in perusall._sorted_readings({"readings": readings}):
                saved = []
                if r.get("notes"):
                    saved.append("notes")
                if r.get("files"):
                    saved.append("%d file%s" % (len(r["files"]), "s" if len(r["files"]) > 1 else ""))
                due = ""
                if r.get("due"):
                    from .core import fmt_date
                    due = fmt_date(r["due"], False)
                self.tree.insert(node, "end", iid="r|%s|%s" % (folder, r.get("title")), text=r.get("title"),
                                 values=(due, ", ".join(saved)))
        keep = [i for i in keep if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
            self.tree.see(keep[0])

    def open_browser(self):
        try:
            browser.start(self.app.settings.get("canvas_url") or "https://app.perusall.com")
        except browser.BrowserError as e:
            messagebox.showerror("Perusall", str(e), parent=self)
            return
        self.app.log("Capture browser opened. Sign in to Canvas there and open your Perusall readings from the course.")

    def forget(self):
        if not messagebox.askyesno("Perusall", "Sign the capture browser out of everything (Canvas, Perusall, "
                                   "Coursera) by deleting its profile? Close the capture browser first.", parent=self):
            return
        try:
            browser.forget_signins()
            self.app.log("Capture browser sign-ins deleted.")
        except browser.BrowserError as e:
            messagebox.showinfo("Perusall", str(e), parent=self)

    def capture(self):
        folder, title = self.selected()
        if not folder:
            messagebox.showinfo("Perusall", "First select the course or reading this capture belongs to (use Add a "
                                "course… if it isn't listed).", parent=self)
            return
        open_tabs = browser.tabs()
        if not open_tabs:
            messagebox.showinfo("Perusall", "Click Open capture browser, sign in, and open the Perusall page you want "
                                "to save. Then click Capture page to PDF again.", parent=self)
            return
        win = tk.Toplevel(self)
        win.title("Capture page to PDF")
        win.transient(self)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Page to capture (open in the capture browser):").pack(anchor="w")
        # put Perusall pages first: those are what this tab is for
        open_tabs.sort(key=lambda t: "perusall" not in (t.get("url", "") + t.get("title", "")).lower())
        names = [t.get("title") or t.get("url") for t in open_tabs]
        page = tk.StringVar(value=names[0])
        combo = ttk.Combobox(frm, textvariable=page, values=names, state="readonly", width=70)
        combo.pack(fill="x", pady=(2, 10))
        ttk.Label(frm, text="Save it under the reading:").pack(anchor="w")
        reading = tk.StringVar(value=title or browser.clean_title(names[0]))
        ttk.Entry(frm, textvariable=reading, width=70).pack(fill="x", pady=(2, 10))
        if not title:
            combo.bind("<<ComboboxSelected>>", lambda e: reading.set(browser.clean_title(page.get())))
        mode = tk.StringVar(value="scroll")
        ttk.Radiobutton(frm, text="Long screenshot: one long PDF page, exactly as you see it (best for Perusall "
                        "readings: keeps highlights and comments)", variable=mode, value="scroll").pack(anchor="w")
        ttk.Radiobutton(frm, text="Print to PDF: best for ordinary pages such as My scores (text stays selectable)",
                        variable=mode, value="print").pack(anchor="w")
        ttk.Label(frm, style="Muted.TLabel", wraplength=px(560), justify="left", text=(
            "Perusall readings with several parts are saved part by part: documents as PDFs, and YouTube or Vimeo "
            "videos as links that play in your archive. Keep the capture browser open and don't scroll it while it "
            "works. Each screen waits until it has loaded, so a long reading can take several minutes."
        )).pack(anchor="w", pady=(10, 0))
        row = ttk.Frame(frm)
        row.pack(fill="x", pady=(12, 0))
        root = self.app.root()

        def go():
            tab = open_tabs[names.index(page.get())]
            name = reading.get().strip() or browser.clean_title(page.get())
            how = mode.get()
            win.destroy()

            def work(rep):
                tmp = Path(tempfile.mkdtemp(prefix="capture-"))
                try:
                    if how == "scroll" and "perusall.com" in (tab.get("url") or "").lower():
                        parts = perusall.capture_reading(tab, tmp, name, reporter=rep)
                        return perusall.save_capture(root, folder, name, parts)
                    dest = tmp / ("%s - %s.pdf" % (safe_name(name, 50), _dt.date.today().isoformat()))
                    n = browser.capture(tab, dest, mode=how, reporter=rep)
                    perusall.attach_files(root, folder, name, [dest])
                    return n
                finally:
                    shutil.rmtree(str(tmp), ignore_errors=True)

            def done(n):
                self.app.lift()
                self.app.focus_force()
                self.refresh()
                if isinstance(n, list):  # a Perusall reading, part by part
                    docs = sum(1 for p in n if p["kind"] == "document")
                    vids = len(n) - docs
                    what = ", ".join(x for x in (("%d PDF%s" % (docs, "s" if docs != 1 else "")) if docs else "",
                                                 ("%d video%s" % (vids, "s" if vids != 1 else "")) if vids else "") if x)
                    self.app.log("Perusall: saved \"%s\" (%s)." % (name, what or "nothing to save"))
                    return
                self.app.log("Perusall: saved \"%s\" as a PDF%s." % (name, (" (%d screens)" % n) if how == "scroll" else ""))

            def failed(e):
                if isinstance(e, browser.BrowserError):
                    return "The capture didn't work: %s" % e

            self.app.run_task("Capturing \"%s\"…" % name, work, done, failed)

        ttk.Button(row, text="Capture", style="Accent.TButton", command=go).pack(side="right")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right", padx=6)
        win.grab_set()

    def selected(self):
        sel = self.tree.selection()
        if not sel:
            return None, None
        parts = sel[0].split("|", 2)
        if parts[0] == "c":
            return parts[1], None
        return parts[1], parts[2]

    def sync(self):
        root = self.app.root()
        if not library.has_archive(root):
            messagebox.showinfo("Perusall", "Save your Canvas courses first (Canvas tab). The reading list comes from them.",
                                parent=self)
            return
        n_c, n_r = perusall.sync_from_canvas(root)
        self.refresh()
        if n_c:
            self.app.log("Perusall: found %d readings in %d Canvas courses." % (n_r, n_c))
        else:
            messagebox.showinfo("Perusall", "No Perusall readings were found in your saved Canvas courses. You can "
                                "still add a course and readings by hand.", parent=self)

    def ask(self, title, prompt):
        win = tk.Toplevel(self)
        win.title(title)
        win.transient(self)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=prompt).pack(anchor="w")
        var = tk.StringVar()
        ent = ttk.Entry(frm, textvariable=var, width=50)
        ent.pack(fill="x", pady=8)
        ent.focus_set()
        out = {}

        def ok(_e=None):
            out["v"] = var.get().strip()
            win.destroy()
        ent.bind("<Return>", ok)
        row = ttk.Frame(frm)
        row.pack(fill="x")
        ttk.Button(row, text="OK", style="Accent.TButton", command=ok).pack(side="right")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right", padx=6)
        win.grab_set()
        self.wait_window(win)
        return out.get("v")

    def add_course(self):
        name = self.ask("Add a Perusall course", "Course name:")
        if name:
            perusall.add_course(self.app.root(), name)
            self.refresh()

    def add_reading(self):
        folder, _ = self.selected()
        if not folder:
            messagebox.showinfo("Perusall", "Select a course first.", parent=self)
            return
        title = self.ask("Add a reading", "Reading title (as it appears in Perusall):")
        if title:
            perusall.add_reading(self.app.root(), folder, title)
            self.refresh()

    def attach(self):
        folder, title = self.selected()
        if not title:
            messagebox.showinfo("Perusall", "Select a reading (or \"My scores\") first.", parent=self)
            return
        paths = filedialog.askopenfilenames(parent=self, title="Choose PDFs, screenshots or articles for: " + title,
                                            filetypes=[("PDFs and images", "*.pdf *.png *.jpg *.jpeg *.gif *.webp"),
                                                       ("All files", "*.*")])
        if paths:
            n = perusall.attach_files(self.app.root(), folder, title, paths)
            self.app.log("Perusall: attached %d file%s to \"%s\"." % (n, "s" if n != 1 else "", title))
            self.refresh()

    def edit_notes(self):
        folder, title = self.selected()
        if not title:
            return
        root = self.app.root()
        win = tk.Toplevel(self)
        win.title("My notes: " + title)
        win.transient(self)
        win.geometry("640x460")
        frm = ttk.Frame(win, padding=12)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Paste your Perusall comments and annotations for this reading (or type your own notes).",
                  wraplength=600).pack(anchor="w")
        txt = ScrolledText(frm, wrap="word", font=("Segoe UI", 10) if sys.platform == "win32" else None)
        txt.pack(fill="both", expand=True, pady=8)
        txt.insert("1.0", perusall.get_notes(root, folder, title))
        txt.focus_set()

        def save():
            perusall.set_notes(root, folder, title, txt.get("1.0", "end").rstrip())
            win.destroy()
            self.refresh()
            self.app.log("Perusall: saved notes for \"%s\"." % title)
        row = ttk.Frame(frm)
        row.pack(fill="x")
        ttk.Button(row, text="Save", style="Accent.TButton", command=save).pack(side="right")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right", padx=6)

    def open_page(self):
        folder, title = self.selected()
        root = self.app.root()
        if folder:
            page = perusall.base(root) / folder / ("notes.html" if title else "index.html")
            if page.exists():
                webbrowser.open(page.as_uri())
                return
        self.app.open_archive()


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        global SCALE
        SCALE = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self.title("Course Archiver")
        w = min(px(1000), int(self.winfo_screenwidth() * 0.92))
        h = min(px(820), int(self.winfo_screenheight() * 0.88))
        self.geometry("%dx%d" % (w, h))
        self.minsize(min(px(820), w), min(px(600), h))
        self.settings = load_settings()
        self.q = queue.Queue()
        self.stop_event = None
        self._server, self._server_url, self._server_root = None, None, None
        self.busy = False
        self._style()

        outer = ttk.Frame(self, padding=(16, 14, 16, 12))
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer)
        head.pack(fill="x")
        ttk.Label(head, text="Course Archiver", style="H1.TLabel").pack(anchor="w")
        ttk.Label(head, style="Muted.TLabel", wraplength=px(900), text="Save your Canvas, Coursera and Perusall courses "
                  "into one offline archive you can open in any browser, even after your student accounts close.").pack(anchor="w")

        out = ttk.Frame(outer)
        out.pack(fill="x", pady=(12, 8))
        ttk.Label(out, text="Save to").pack(side="left")
        self.output = tk.StringVar(value=self.settings.get("output") or default_output())
        ttk.Entry(out, textvariable=self.output).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(out, text="Change…", command=self.choose_output).pack(side="left")
        ttk.Button(out, text="Open my archive", style="Accent.TButton", command=self.open_archive).pack(side="left", padx=(6, 0))

        self.nb = ttk.Notebook(outer)
        self.nb.pack(fill="both", expand=True)
        self.canvas_tab = CanvasTab(self, self.nb)
        self.coursera_tab = CourseraTab(self, self.nb)
        self.perusall_tab = PerusallTab(self, self.nb)
        self.nb.add(self.canvas_tab, text="  1. Canvas  ")
        self.nb.add(self.coursera_tab, text="  2. Coursera  ")
        self.nb.add(self.perusall_tab, text="  3. Perusall  ")
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self.nb.select() == str(self.perusall_tab) and self.perusall_tab.refresh())

        status = ttk.Frame(outer)
        status.pack(fill="x", pady=(10, 4))
        self.status = ttk.Label(status, text="Ready.")
        self.status.pack(side="left")
        self.stop_btn = ttk.Button(status, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="right")
        self.bar = ttk.Progressbar(outer, maximum=1000)
        self.bar.pack(fill="x")
        self.logbox = ScrolledText(outer, height=6, wrap="word", state="disabled", relief="flat",
                                   font=("Consolas", 9) if sys.platform == "win32" else None)
        self.logbox.pack(fill="both", pady=(8, 0))

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)
        self.log("Course Archiver %s. Your archive will be saved in: %s" % (VERSION, self.output.get()))

    def _style(self):
        st = ttk.Style(self)
        if sys.platform == "win32" and "vista" in st.theme_names():
            st.theme_use("vista")
        elif "clam" in st.theme_names() and sys.platform != "darwin":
            st.theme_use("clam")
        base = ("Segoe UI", 10) if sys.platform == "win32" else ("Helvetica", 12)
        st.configure("H1.TLabel", font=(base[0], base[1] + 8, "bold"))
        st.configure("H2.TLabel", font=(base[0], base[1] + 3, "bold"))
        st.configure("Muted.TLabel", foreground="#5f6b76")
        st.configure("Link.TButton", foreground="#1f5fd1")
        st.configure("Accent.TButton", font=(base[0], base[1], "bold"))
        st.configure("Treeview", rowheight=px(24))

    # ---- helpers -------------------------------------------------------------
    def root(self):
        return Path(os.path.expanduser(self.output.get().strip() or default_output())).resolve()

    def persist(self):
        self.settings["output"] = self.output.get()
        save_settings(self.settings)

    def choose_output(self):
        d = filedialog.askdirectory(parent=self, initialdir=str(self.root().parent), title="Where should the archive go?")
        if d:
            self.output.set(str(Path(d) / "Course Archive") if Path(d).name != "Course Archive" and not
                            (Path(d) / "_archive.json").exists() else d)
            self.persist()
            self.perusall_tab.refresh()

    def open_archive(self):
        root = self.root()
        if not library.has_archive(root):
            messagebox.showinfo("Course Archiver", "Nothing saved in this folder yet. Save some courses first.", parent=self)
            return
        if not (root / "index.html").exists():
            library.rebuild(root)
        # Served from this computer rather than opened from disk, so YouTube videos can play inside the pages.
        url = None
        try:
            if self._server and self._server_root != root:
                self._server.shutdown()
                self._server = None
            if not self._server:
                self._server, self._server_url = server.serve(root)
                self._server_root = root
            url = self._server_url + "index.html"
        except OSError:
            url = None
        webbrowser.open(url or (root / "index.html").as_uri())

    def log(self, msg):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", msg + "\n")
        lines = int(self.logbox.index("end-1c").split(".")[0])
        if lines > 3000:
            self.logbox.delete("1.0", "%d.0" % (lines - 3000))
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    # ---- background work -------------------------------------------------------
    def run_task(self, label, work, done=None, failed=None):
        """Run work(reporter) in a background thread; call done(result) on the window when it finishes."""
        if self.busy:
            messagebox.showinfo("Course Archiver", "Please wait for the current task to finish (or press Stop).", parent=self)
            return
        self.busy = True
        self.stop_event = threading.Event()
        self.stop_btn.configure(state="normal")
        self.status.configure(text=label)
        self.bar.configure(value=0)
        self.log(label)
        q = self.q
        rep = Reporter(log=lambda m: q.put(("log", m)), progress=lambda f, l: q.put(("progress", f, l)),
                       stop_event=self.stop_event)

        def runner():
            try:
                res = work(rep)
                q.put(("done", done, res))
            except Cancelled:
                q.put(("cancelled",))
            except Exception as e:  # report every failure in the window, never crash silently
                msg = failed(e) if failed else None
                q.put(("error", msg or "%s: %s" % (type(e).__name__, e), traceback.format_exc()))

        threading.Thread(target=runner, daemon=True).start()

    def poll(self):
        try:
            while True:
                ev = self.q.get_nowait()
                kind = ev[0]
                if kind == "log":
                    self.log(ev[1])
                elif kind == "progress":
                    self.bar.configure(value=int(ev[1] * 1000))
                    if ev[2]:
                        self.status.configure(text=ev[2][:110])
                elif kind == "done":
                    self._idle("Done.")
                    self.bar.configure(value=1000)
                    if ev[1]:
                        ev[1](ev[2])
                elif kind == "cancelled":
                    self._idle("Stopped. Run it again any time: finished downloads are kept.")
                    self.log("Stopped. Run it again any time: finished downloads are kept.")
                elif kind == "error":
                    self._idle("Something went wrong.")
                    self.log(ev[2])
                    messagebox.showerror("Course Archiver", ev[1], parent=self)
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def _idle(self, text):
        self.busy = False
        self.stop_btn.configure(state="disabled")
        self.status.configure(text=text)

    def finished(self, res):
        self.perusall_tab.refresh()
        self.log("Saved %d course%s · %d files downloaded (%d already saved) · %d things couldn't be saved."
                 % (res["courses"], "s" if res["courses"] != 1 else "", res["downloaded"], res["already"], res["notes"]))
        if messagebox.askyesno("Course Archiver", "Finished! %d course%s saved.\n\nOpen your archive now?"
                               % (res["courses"], "s" if res["courses"] != 1 else ""), parent=self):
            self.open_archive()

    def stop(self):
        if self.stop_event:
            self.stop_event.set()
            self.status.configure(text="Stopping after the current step…")

    def on_close(self):
        if self.busy and not messagebox.askyesno("Course Archiver", "A download is still running. Stop it and close?",
                                                 parent=self):
            return
        if self.stop_event:
            self.stop_event.set()
        self.persist()
        self.destroy()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    App().mainloop()

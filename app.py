#!/usr/bin/env python3
"""Course Archiver: opens the app window.

Run:  python app.py        (Windows: double-click "Start on Windows.bat")
Needs Python 3.8+ only, no extra packages.
"""

import sys

if sys.version_info < (3, 8):
    sys.exit("Course Archiver needs Python 3.8 or newer. Get it from https://www.python.org/downloads/")

try:
    import tkinter  # noqa: F401
except ImportError:
    print("This Python has no window support (tkinter), so the text version will run instead.\n")
    from canvas_archiver import main as cli_main
    sys.exit(cli_main())

if __name__ == "__main__":
    try:
        from archiver.gui import main
        main()
    except Exception:  # started by double-click there is no console, so show the problem in a dialog
        import traceback
        from tkinter import Tk, messagebox
        detail = traceback.format_exc()
        try:
            r = Tk()
            r.withdraw()
            messagebox.showerror("Course Archiver could not start", detail[-1500:])
        except Exception:
            print(detail)
        sys.exit(1)

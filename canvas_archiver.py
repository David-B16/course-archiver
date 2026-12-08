#!/usr/bin/env python3
"""
Course Archiver - text (command line) version
=============================================
Most people should use the window instead:  python app.py

This version is for advanced users and for computers without window support.

  python canvas_archiver.py                       Canvas (asks for address and token)
  python canvas_archiver.py --coursera            Coursera (asks for the CAUTH sign-in cookie)
  python canvas_archiver.py --help                all options

Secrets can also come from the environment: CANVAS_TOKEN, COURSERA_CAUTH.
They are never saved to disk.
"""

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

from archiver import VERSION, canvas, coursera, library, perusall
from archiver.core import ApiError, Reporter

try:  # avoid crashes on consoles that can't print some characters
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass


def default_out():
    docs = Path.home() / "Documents"
    return str((docs if docs.is_dir() else Path.home()) / "Course Archive")


def secret(prompt):
    """Hidden input in a real terminal; plain line read when input is piped in."""
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    print(prompt)
    return sys.stdin.readline()


def pick(items, label, interactive, show):
    for i, c in enumerate(items, 1):
        print("  %2d. %s" % (i, show(c)))
    if not interactive:
        return items
    ans = input("\nPress Enter to save ALL %s, or type the numbers you want (e.g. 1,3,5):\n> " % label).strip()
    if not ans:
        return items
    idx = {int(x) for x in re.findall(r"\d+", ans)}
    return [c for i, c in enumerate(items, 1) if i in idx]


def run_canvas(args, rep, interactive):
    base = canvas.normalize_url(args.url or os.environ.get("CANVAS_URL") or input(
        "Your Canvas web address (copy it from your browser, e.g. https://myschool.instructure.com):\n> "))
    if not base:
        print("No address given. Stopping.")
        return 1
    token = (os.environ.get("CANVAS_TOKEN") or secret(
        "Paste your Canvas access token (it stays hidden while you paste), then press Enter:\n> ")).strip()
    if not token:
        print("No token given. Stopping.")
        return 1
    cv = canvas.Canvas(base, token, rep)
    try:
        me = cv.me()
    except ApiError as e:
        print("\nCanvas rejected the token (401). Check that you copied all of it and that it has not expired."
              if e.status == 401 else "\nCould not reach Canvas at %s: %s" % (base, e))
        return 1
    print("\nSigned in as: %s" % me.get("name"))
    usable, blocked = cv.list_courses()
    if not usable:
        print("No courses found that this account can still open.")
        return 1
    print("\nFound %d courses:" % len(usable))
    if args.courses:
        wanted = {int(x) for x in re.findall(r"\d+", args.courses)}
        selected = [c for c in usable if c["id"] in wanted]
    else:
        selected = pick(usable, "courses", interactive and not args.all,
                        lambda c: "%s  [%s]  (id %s)" % (c.get("name"), (c.get("term") or {}).get("name") or "", c["id"]))
    if blocked:
        print("  (%d more courses are closed by date and cannot be opened through the API.)" % len(blocked))
    if not selected:
        print("Nothing selected.")
        return 1
    root = Path(args.out).expanduser().resolve()
    print("\nSaving to: %s\n" % root)
    res = canvas.run_export(root, cv, selected, rep, max_file_mb=args.max_file_mb, skip_files=args.skip_files,
                            inbox=not args.skip_inbox, personal_files=True, owner=me.get("name"))
    library.rebuild(root)
    perusall.sync_from_canvas(root)
    return report(res, root)


def run_coursera(args, rep, interactive):
    cookie = (os.environ.get("COURSERA_CAUTH") or secret(
        "Paste your Coursera CAUTH cookie (see README; it stays hidden), then press Enter:\n> ")).strip()
    cr = coursera.Coursera(cookie, rep)
    courses = []
    if args.coursera_course:
        for ref in args.coursera_course:
            slug = coursera.parse_course_ref(ref)
            if slug:
                courses.append({"slug": slug, "name": slug})
    else:
        try:
            courses = [c for c in cr.list_courses() if c.get("slug")]
        except ApiError as e:
            print("\nCoursera did not accept the cookie (%s)." % e)
            return 1
        print("\nFound %d Coursera courses:" % len(courses))
        courses = pick(courses, "courses", interactive and not args.all, lambda c: c["name"])
    if not courses:
        print("Nothing selected.")
        return 1
    root = Path(args.out).expanduser().resolve()
    print("\nSaving to: %s\n" % root)
    res = coursera.run_export(root, cr, courses, rep, quality=args.video, lang=args.lang, skip_files=args.skip_files)
    library.rebuild(root)
    return report(res, root)


def report(res, root):
    print("\nDone!")
    print("  Courses saved:    %d" % res["courses"])
    print("  Files downloaded: %d (already had %d)" % (res["downloaded"], res["already"]))
    print("  Not saved:        %d (see export_log.txt)" % res["notes"])
    print("\nTo open your archive, double-click \"View archive\" in:  %s" % root)
    print("(Opening index.html directly works too, but YouTube videos only play with View archive.)")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Save your Canvas or Coursera courses into an offline archive.")
    ap.add_argument("--coursera", action="store_true", help="Save Coursera courses instead of Canvas")
    ap.add_argument("--url", help="Your Canvas address, e.g. https://myschool.instructure.com")
    ap.add_argument("--out", default=default_out(), help="Archive folder (default: Documents/Course Archive)")
    ap.add_argument("--courses", help="Canvas: only these course IDs (comma-separated)")
    ap.add_argument("--coursera-course", action="append", help="Coursera: a course link or slug (repeatable)")
    ap.add_argument("--all", action="store_true", help="Save every course without asking")
    ap.add_argument("--max-file-mb", type=float, default=0, help="Canvas: skip files bigger than this many MB")
    ap.add_argument("--skip-files", action="store_true", help="Do not download files (pages and text only)")
    ap.add_argument("--skip-inbox", action="store_true", help="Canvas: do not save Inbox messages")
    ap.add_argument("--video", default="none", choices=coursera.QUALITIES, help="Coursera: video quality (default none)")
    ap.add_argument("--lang", default="en", help="Coursera: transcript language (default en)")
    args = ap.parse_args()
    interactive = sys.stdin.isatty()
    print("\nCourse Archiver %s (text version)\n%s" % (VERSION, "=" * 36))
    rep = Reporter()
    try:
        return run_coursera(args, rep, interactive) if args.coursera else run_canvas(args, rep, interactive)
    except KeyboardInterrupt:
        print("\nStopped. Run the program again to continue - finished downloads are kept.")
        return 1


if __name__ == "__main__":
    code = main()
    if sys.stdin.isatty() and len(sys.argv) == 1:
        try:
            input("\nPress Enter to close this window.")
        except EOFError:
            pass
    sys.exit(code)

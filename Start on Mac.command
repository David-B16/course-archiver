#!/bin/bash
# Double-click to open Course Archiver on a Mac.
# If macOS says it can't be opened: right-click this file, choose Open, then Open again.
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
  python3 app.py
else
  echo "Python 3 is not installed. Get it from https://www.python.org/downloads/ then run this again."
  read -r -p "Press Enter to close."
fi

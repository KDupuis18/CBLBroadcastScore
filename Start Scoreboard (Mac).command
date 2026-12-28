#!/bin/bash
# Double-click to start the scoreboard. It runs from an icon in the menu bar.
cd "$(dirname "$0")" || exit 1
for python in python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        exec "$python" launcher.py
    fi
done
echo "The scoreboard needs Python 3.11 or newer. Install it from python.org, then open this again."

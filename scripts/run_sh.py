#!/usr/bin/env python3
"""Run a shell script as a child of the venv's Python interpreter.

launchd jobs that exec /bin/bash directly are refused access to ~/Documents
(TCC attributes the access to bash, which has no Full Disk Access). Launched
through this wrapper, the child inherits the Python interpreter's existing
grant instead - same trick the iMessage watcher relies on for ./jarvis.
"""
import subprocess
import sys

sys.exit(subprocess.call(["/bin/bash", *sys.argv[1:]]))

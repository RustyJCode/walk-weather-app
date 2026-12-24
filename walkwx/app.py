"""walkwx.exe: double-click it for the setup window; Task Scheduler runs
`walkwx.exe run` every 10 minutes.

walkwx.exe is built without a console window, so scheduled runs don't flash a
black window every 10 minutes. Such a program has nowhere to print, so its
output goes to the log file (files.log_path()) instead. WALKWX_LOG=<file>
sends it to another file (the build check on GitHub uses that).
"""
import os
import sys
from pathlib import Path

from . import cli, files

MAX_LOG = 1_000_000      # bytes; then the log starts afresh, keeping one old copy
_log = None              # the log file, once output goes there


def send_output_to_log():
    """Send output to the log if there's no console (or WALKWX_LOG says so).
    Returns the log's path, or None if output stays where it is."""
    global _log
    if _log is not None and sys.stdout is _log:
        return Path(_log.name)
    target = os.environ.get("WALKWX_LOG")
    if not target and sys.stdout is not None and sys.stderr is not None:
        return None
    path = Path(target) if target else files.log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_LOG:
            files.replace(path, path.with_name(f"{path.stem}.previous{path.suffix}"))
        _log = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        _log = open(os.devnull, "w")
    sys.stdout = sys.stderr = _log
    return path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    send_output_to_log()
    if not argv:
        argv = ["setup"]                   # double-clicked
    try:
        return cli.main(argv)
    except SystemExit as e:                # --help, --version, or a mistyped command
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)

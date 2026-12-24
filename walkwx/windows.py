"""Windows Task Scheduler: run `walkwx run` every 10 minutes, with no window.

The task is defined in full (as Task Scheduler XML) rather than with
`schtasks /SC MINUTE`, because the simple form can't change two defaults that
would quietly stop texts on a laptop: a task doesn't start on battery, and
stops when the laptop is unplugged.

It runs as the signed-in user, only while they're signed in (a locked screen
is fine): that needs no password and no administrator rights.
"""
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

AVAILABLE = os.name == "nt"
TASK_NAME = "walkwx"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SchedulerError(Exception):
    pass


def run_command():
    """(program, arguments, working folder) for one `walkwx run`, without a window."""
    if getattr(sys, "frozen", False):              # walkwx.exe, built with PyInstaller
        exe = Path(sys.executable)
        return str(exe), "run", str(exe.parent)
    exe = Path(sys.executable)                     # running from the source code
    pythonw = exe.with_name("pythonw.exe")         # like python.exe, but no window
    if pythonw.exists():
        exe = pythonw
    return str(exe), "-m walkwx run", str(Path(__file__).resolve().parents[1])


def task_xml(command, arguments, workdir, start=None):
    """The task definition. Every 10 minutes, indefinitely, from `start`."""
    start = (start or datetime.now()).replace(second=0, microsecond=0)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>walkwx: BoM forecasts and warnings by SMS for a walking group. Checks every 10 minutes what is due.</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT10M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>{start.isoformat()}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or (len(data) > 1 and data[1:2] == b"\x00"):
        return data.decode("utf-16", errors="replace")
    return data.decode(errors="replace")


def _schtasks(*args):
    if not AVAILABLE:
        raise SchedulerError("Task Scheduler is only on Windows")
    try:
        done = subprocess.run(["schtasks", *args], capture_output=True, timeout=60,
                              creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise SchedulerError(f"couldn't run schtasks: {e}") from None
    return done.returncode, _decode(done.stdout), _decode(done.stderr)


def turn_on():
    """Create (or replace) the task. Returns a sentence saying what happened."""
    command, arguments, workdir = run_command()
    fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="walkwx-task-")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml(command, arguments, workdir))
        code, out, err = _schtasks("/Create", "/TN", TASK_NAME, "/XML", tmp, "/F")
    finally:
        try:
            os.unlink(tmp)                 # only our own temporary copy of the definition
        except OSError:
            pass
    if code == 0:
        return "Automatic texts are on: walkwx checks every 10 minutes while you're signed in."
    # Fall back to the simple form (it may pause on battery, so say so).
    tr = f'"{command}" {arguments}'
    code2, out2, err2 = _schtasks("/Create", "/TN", TASK_NAME, "/SC", "MINUTE", "/MO", "10",
                                  "/TR", tr, "/F")
    if code2 == 0:
        return ("Automatic texts are on, in a simpler way (Windows refused the full version: "
                f"{(err or out).strip()}). They may pause while a laptop is on battery.")
    raise SchedulerError(f"Windows wouldn't create the task: {(err2 or out2 or err or out).strip()}")


def turn_off():
    code, out, err = _schtasks("/Change", "/TN", TASK_NAME, "/DISABLE")
    if code != 0:
        if status()[0] == "missing":
            return "Automatic texts were already off."
        raise SchedulerError(f"Windows wouldn't turn the task off: {(err or out).strip()}")
    return "Automatic texts are off. Turn them on again any time."


def parse_task(xml_text):
    """(enabled, command) from a task's XML, or (None, None) if unreadable."""
    settings = re.search(r"<Settings>(.*?)</Settings>", xml_text, re.S)
    enabled = None
    if settings:
        m = re.search(r"<Enabled>\s*(true|false)\s*</Enabled>", settings.group(1))
        enabled = (m.group(1) == "true") if m else True    # left out means enabled
    command = re.search(r"<Command>(.*?)</Command>", xml_text, re.S)
    if command:
        command = (command.group(1).strip().replace("&amp;", "&").replace("&lt;", "<")
                   .replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'"))
    return enabled, command


def status():
    """("on" | "off" | "missing" | "moved" | "unknown", detail)."""
    if not AVAILABLE:
        return "unknown", "not Windows"
    try:
        code, out, err = _schtasks("/Query", "/TN", TASK_NAME, "/XML")
    except SchedulerError as e:
        return "unknown", str(e)
    if code != 0:
        return "missing", ""
    enabled, command = parse_task(out)
    if enabled is None:
        return "unknown", "couldn't read the task"
    if not enabled:
        return "off", ""
    current = run_command()[0]
    if command and os.path.normcase(command.strip('"')) != os.path.normcase(current):
        return "moved", command
    return "on", ""


def describe(state, detail=""):
    return {
        "on": "Automatic texts: ON (every 10 minutes while you're signed in)",
        "off": "Automatic texts: OFF",
        "missing": "Automatic texts: OFF (not set up yet)",
        "moved": ("Automatic texts: they point to an older copy of walkwx "
                  f"({detail}). Click Turn on to use this one."),
    }.get(state, f"Automatic texts: unknown ({detail})")


def risky_location(path=None):
    """A reason not to set up automatic runs from here (Downloads, a temporary
    or zip folder), or None."""
    path = str(path or run_command()[0]).lower().replace("/", "\\")
    temp = os.environ.get("TEMP", "").lower()
    if "\\downloads\\" in path:
        return "your Downloads folder"
    if temp and path.startswith(temp.rstrip("\\") + "\\"):
        return "a temporary folder (is it still inside the zip file?)"
    if ".zip\\" in path:
        return "a zip file"
    return None

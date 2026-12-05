"""The radio's two background jobs on Windows: Task Scheduler instead of launchd.

``agent install`` registers a task that runs every five minutes for the signed-in
user, with no window (``pythonw``). The task starts ``python -m
applemusic_mcp.radio.wintask run <name>``, which sends what the command prints to a
log file and then runs it.

Written from Microsoft's documentation of ``schtasks`` and the task XML schema;
exercised on a Windows machine in CI (create, query, delete), not on a desktop.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable
from xml.sax.saxutils import escape

from .store import default_dir

TASKS = {"tick": "tick", "dj": "dj-tick"}  # agent name -> radio command
INTERVAL = "PT5M"
LOG_LIMIT = 1_000_000  # bytes; a log past this starts again


def task_name(name: str) -> str:
    return f"apple-music-radio-{name}"


def log_dir() -> Path:
    return default_dir() / "logs"


def windowless_python(executable: str = "") -> str:
    """``pythonw.exe`` next to this Python if there is one: it opens no console."""
    executable = executable or sys.executable
    sibling = Path(executable).with_name("pythonw.exe")
    return str(sibling) if sibling.is_file() else executable


def task_xml(name: str, python: str = "") -> str:
    python = python or windowless_python()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Apple Music personal radio: {escape(TASKS[name])}</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>{INTERVAL}</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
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
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(python)}</Command>
      <Arguments>-m applemusic_mcp.radio.wintask run {escape(name)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, timeout=60)


def agent(action: str, name: str = "tick", run: Callable = _schtasks) -> dict:
    if name not in TASKS:
        return {"name": name, "error": "not_on_windows"}  # the remote entry is Mac-only so far
    task = task_name(name)
    if action == "print":
        return {"xml": task_xml(name), "task": task}
    if action == "status":
        found = run("/Query", "/TN", task).returncode == 0
        return {"name": name, "installed": found, "loaded": found, "task": task}
    if action == "install":
        log_dir().mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="radio-task-") as folder:
            file = Path(folder) / "task.xml"
            file.write_text(task_xml(name), encoding="utf-16")
            done = run("/Create", "/TN", task, "/XML", str(file), "/F")
        return {
            "name": name,
            "installed": done.returncode == 0,
            "task": task,
            "log_dir": str(log_dir()),
            **({} if done.returncode == 0 else {"detail": (done.stderr or "").strip()[:200]}),
        }
    if action == "uninstall":
        done = run("/Delete", "/TN", task, "/F")
        return {"name": name, "removed": done.returncode == 0, "task": task}
    raise ValueError(action)


def run_logged(name: str) -> int:
    """What the task starts: the radio command, with its output in a log file
    (a windowless Python has nowhere to print)."""
    from . import cli

    folder = log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{name}.log"
    try:
        if file.stat().st_size > LOG_LIMIT:
            file.unlink()
    except OSError:
        pass
    with open(file, "a", encoding="utf-8", errors="replace") as log:
        sys.stdout = sys.stderr = log
        try:
            return cli.main([TASKS[name]])
        except Exception as exc:  # the next run is in five minutes; say why this one ended
            print(f"{type(exc).__name__}: {exc}", file=log)
            return 1
        finally:
            log.flush()
            sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "run" and sys.argv[2] in TASKS:
        raise SystemExit(run_logged(sys.argv[2]))
    raise SystemExit("usage: python -m applemusic_mcp.radio.wintask run tick|dj")

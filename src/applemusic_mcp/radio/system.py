"""The few things that differ between macOS, Windows and Linux.

The radio was written on a Mac. Elsewhere it runs on the Apple Music web API alone:
no play and skip counts from the Music app, no drawn covers, no calendar, no
notifications. This module only answers "where am I" and builds the environment
a child program is started with.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

# Windows will not start most programs without these.
WINDOWS_VARS = (
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "USERNAME",
    "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "TEMP", "TMP",
)  # fmt: skip
POSIX_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def name() -> str:
    """ "mac", "windows" or "other"."""
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32":
        return "windows"
    return "other"


def child_env(program: Optional[str] = None) -> dict:
    """A small environment for a program the radio starts: where home is and where
    to find system tools, and nothing else of what this process was given."""
    env = {
        "HOME": str(Path.home()),
        "USER": os.environ.get("USER", ""),
        "LANG": "en_US.UTF-8",
    }
    if sys.platform == "win32":
        env["PATH"] = os.environ.get("PATH", "")
        env.update({k: os.environ[k] for k in WINDOWS_VARS if os.environ.get(k)})
    else:
        env["PATH"] = POSIX_PATH
    if program:  # a CLI installed by a package manager often needs its neighbours (node)
        folder = str(Path(program).parent)
        if folder not in env["PATH"].split(os.pathsep):
            env["PATH"] = folder + os.pathsep + env["PATH"]
    return env


def quiet() -> dict:
    """Arguments for ``subprocess`` so that a console program started from a
    windowless task does not flash a window on Windows."""
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def try_lock(handle) -> bool:
    """Take this open file as a lock without waiting; False if another process
    holds it. Released by ``unlock`` or when the file is closed."""
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock(handle) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass

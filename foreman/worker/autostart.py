"""Starting a worker when its person logs in, and a key that stops it.

Neither is set up unless asked for (``foreman worker install``): on a machine
a person also works at, a worker that starts by itself is not wanted.

- **Windows:** a file in the user's Startup folder that runs ``foreman worker
  run`` in a console window, in the person's own session: an agent that
  drives a program on the screen needs a desktop, which a service has not.
  The stop key is a Start Menu shortcut to ``foreman worker stop`` with a
  keyboard shortcut of Windows' own, so it works while no terminal can be
  reached.
- **Linux:** a systemd user unit, which the person enables.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

STOP_KEY = "CTRL+ALT+F12"
_STARTUP = ("Microsoft", "Windows", "Start Menu", "Programs", "Startup")
_START_MENU = ("Microsoft", "Windows", "Start Menu", "Programs")


def foreman_program() -> Path:
    """The ``foreman`` program of this install, beside the interpreter that runs it."""

    name = "foreman.exe" if os.name == "nt" else "foreman"
    return Path(sys.executable).with_name(name)


def autostart_path(
    *, windows: bool | None = None, environ: Mapping[str, str] | None = None
) -> Path:
    """The file that starts the worker at login on this system."""

    environ = os.environ if environ is None else environ
    if os.name == "nt" if windows is None else windows:
        return Path(environ.get("APPDATA", ""), *_STARTUP, "foreman-worker.cmd")
    base = environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user" / "foreman-worker.service"


def autostart_text(
    program: Path, *, windows: bool | None = None, self_update: bool = False
) -> str:
    run = "worker run --self-update" if self_update else "worker run"
    if os.name == "nt" if windows is None else windows:
        return (
            "@echo off\r\n"
            "rem Written by `foreman worker install`; `foreman worker uninstall` removes it.\r\n"
            "title Foreman worker\r\n"
            f'"{program}" {run}\r\n'
            "pause\r\n"
        )
    return (
        "# Written by `foreman worker install`; `foreman worker uninstall` removes it.\n"
        "[Unit]\nDescription=Foreman worker\nAfter=network-online.target\n\n"
        f"[Service]\nExecStart={program} {run}\nRestart=on-failure\nRestartSec=10\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def install(
    program: Path | None = None,
    *,
    windows: bool | None = None,
    environ: Mapping[str, str] | None = None,
    self_update: bool = False,
) -> Path:
    """Write the file that starts the worker at login."""

    path = autostart_path(windows=windows, environ=environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = autostart_text(program or foreman_program(), windows=windows, self_update=self_update)
    path.write_bytes(text.encode("utf-8"))
    return path


def uninstall(
    *, windows: bool | None = None, environ: Mapping[str, str] | None = None
) -> bool:
    """Remove it. False when it was not there."""

    try:
        autostart_path(windows=windows, environ=environ).unlink()
    except FileNotFoundError:
        return False
    return True


def stop_key_path(environ: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if environ is None else environ
    return Path(environ.get("APPDATA", ""), *_START_MENU, "Stop Foreman worker.lnk")


def install_stop_key(program: Path | None = None, *, run=subprocess.run) -> Path | None:
    """Windows: a Start Menu shortcut to ``foreman worker stop`` with a key of its own.

    ``None`` when it could not be made. Windows reads the key from the
    shortcut; nothing of Foreman's has to be running for it to work.
    """

    path = stop_key_path()
    program = program or foreman_program()
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:FOREMAN_LNK); "
        "$s.TargetPath = $env:FOREMAN_EXE; $s.Arguments = 'worker stop'; "
        f"$s.Hotkey = '{STOP_KEY}'; $s.WindowStyle = 7; "
        "$s.Description = 'Stop the Foreman worker on this machine'; $s.Save()"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        done = run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],  # noqa: S607
            env={**os.environ, "FOREMAN_LNK": str(path), "FOREMAN_EXE": str(program)},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return path if done.returncode == 0 and path.is_file() else None


def remove_stop_key() -> bool:
    try:
        stop_key_path().unlink()
    except FileNotFoundError:
        return False
    return True

"""Stopping a worker from its own machine (ADR-0047 section 4).

The person at a worker's machine can always stop it there, without the
server: ``foreman worker stop`` writes a file beside the worker's enrolment.
A running worker sees it within a second, ends the step it runs with
everything that step started, and takes no more. The file stays until
``foreman worker resume`` removes it, so a worker started again (by hand, or
at login) comes up stopped.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ..domain.database_config import config_dir

STOP_FILENAME = "worker.stopped"


def stop_path() -> Path:
    return config_dir() / STOP_FILENAME


def is_stopped(path: Path | None = None) -> bool:
    """Whether the person at this machine has stopped its worker."""

    try:
        return (path or stop_path()).is_file()
    except OSError:
        return False


def stop(path: Path | None = None) -> Path:
    """Stop this machine's worker, now and after a restart."""

    path = path or stop_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"Stopped with `foreman worker stop` at {datetime.now(timezone.utc).isoformat()}.\n"
        "`foreman worker resume` removes this file.\n",
        encoding="utf-8",
    )
    return path


def resume(path: Path | None = None) -> bool:
    """Let this machine's worker take steps again. False when it was not stopped."""

    try:
        (path or stop_path()).unlink()
    except FileNotFoundError:
        return False
    return True

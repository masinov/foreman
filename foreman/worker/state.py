"""What a worker keeps between runs: its server and its credential.

``foreman worker enrol`` writes ``$XDG_CONFIG_HOME/foreman/worker.toml`` (else
``~/.config/foreman/``). The file holds a secret: it is written ``0600``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from ..domain.database_config import config_dir
from ..domain.errors import ForemanError

WORKER_FILENAME = "worker.toml"


class WorkerStateError(ForemanError):
    """The worker's file cannot be read or written. The message says why."""


@dataclass(frozen=True)
class WorkerState:
    server: str
    credential: str
    name: str = ""
    worker_id: str = ""
    #: The worker runs on the server's own machine and works in the server's
    #: checkouts. Without it the worker keeps its own (ADR-0047 section 6).
    shared_disk: bool = False
    #: Variables of this machine given to every step's harness
    #: (``Worker.pass_env``).
    pass_env: tuple[str, ...] = ()
    #: This machine's owner lets a step that should be sandboxed run without
    #: the sandbox here, where the machine has none and the project allows it.
    allow_unsandboxed: bool = False


def worker_state_path() -> Path:
    return config_dir() / WORKER_FILENAME


def worker_data_dir() -> Path:
    """Where a worker keeps its clones and checkouts: ``$XDG_DATA_HOME/foreman/worker``,
    else ``~/.local/share/foreman/worker``."""

    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "foreman" / "worker"


def read_worker_state(path: Path | None = None) -> WorkerState | None:
    """This machine's enrolment, or ``None`` when it has none."""

    path = path or worker_state_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise WorkerStateError(f"The worker's file {path} cannot be read: {exc}") from exc
    try:
        data = tomlkit.parse(text)
    except Exception as exc:  # noqa: BLE001 - tomlkit raises several kinds
        raise WorkerStateError(
            f"The worker's file {path} is not valid TOML: {exc}. Enrol again."
        ) from exc
    credential = str(data.get("credential", ""))
    if not credential:
        return None
    return WorkerState(
        server=str(data.get("server", "")),
        credential=credential,
        name=str(data.get("name", "")),
        worker_id=str(data.get("worker_id", "")),
        shared_disk=bool(data.get("shared_disk", False)),
        pass_env=tuple(str(name) for name in data.get("pass_env", []) if str(name).strip()),
        allow_unsandboxed=bool(data.get("allow_unsandboxed", False)),
    )


def write_worker_state(state: WorkerState, *, path: Path | None = None) -> Path:
    """Write the enrolment for this user alone: ``0600``, never half written."""

    path = path or worker_state_path()
    document = tomlkit.document()
    document.add(tomlkit.comment("Written by `foreman worker enrol`. It holds a secret: keep it 0600."))
    document["server"] = state.server
    document["name"] = state.name
    document["worker_id"] = state.worker_id
    document["shared_disk"] = state.shared_disk
    document["pass_env"] = list(state.pass_env)
    document["allow_unsandboxed"] = state.allow_unsandboxed
    document["credential"] = state.credential
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(tomlkit.dumps(document))
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path


def remove_worker_state(path: Path | None = None) -> bool:
    path = path or worker_state_path()
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True

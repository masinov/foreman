"""The command line's sign-in, kept for the person at this machine (ADR-0050 section 5).

``foreman login`` writes ``$XDG_CONFIG_HOME/foreman/credentials.toml`` (else
``~/.config/foreman/``): the server's address, the token it gave, and whose it
is. The file holds a secret: it is written ``0600`` and never inside a
repository. ``foreman logout`` removes it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from .database_config import config_dir
from .errors import ForemanError

CREDENTIALS_FILENAME = "credentials.toml"


class CredentialsError(ForemanError):
    """The sign-in file cannot be read or written. The message says why."""


@dataclass(frozen=True)
class Credentials:
    """Where the command line is signed in, as whom, and its token."""

    server: str
    token: str
    login: str = ""


def credentials_path() -> Path:
    return config_dir() / CREDENTIALS_FILENAME


def read_credentials(path: Path | None = None) -> Credentials | None:
    """The command line's sign-in, or ``None`` when it has none."""

    path = path or credentials_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CredentialsError(f"Foreman's sign-in file {path} cannot be read: {exc}") from exc
    try:
        data = tomlkit.parse(text)
    except Exception as exc:  # noqa: BLE001 - tomlkit raises several kinds
        raise CredentialsError(
            f"Foreman's sign-in file {path} is not valid TOML: {exc}. Run `foreman login` again."
        ) from exc
    token = str(data.get("token", ""))
    if not token:
        return None
    return Credentials(
        server=str(data.get("server", "")), token=token, login=str(data.get("login", ""))
    )


def write_credentials(credentials: Credentials, *, path: Path | None = None) -> Path:
    """Write the sign-in for this person alone: ``0600``, never half written."""

    path = path or credentials_path()
    document = tomlkit.document()
    document.add(tomlkit.comment("Written by `foreman login`. It holds a secret: keep it 0600."))
    document["server"] = credentials.server
    document["login"] = credentials.login
    document["token"] = credentials.token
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


def remove_credentials(path: Path | None = None) -> bool:
    """Forget the sign-in. False when there was none."""

    path = path or credentials_path()
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True

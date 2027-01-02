"""Which forge and repository the address of a git remote names.

An address may hold a login (``https://user:token@host/...``). Nothing but the
host and the repository's path is read from it, kept or shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

#: The hosts GitHub serves a repository's git at. ``ssh.github.com`` is its SSH over the HTTPS port.
_GITHUB_HOSTS = frozenset({"github.com", "www.github.com", "ssh.github.com"})
#: ``git@host:owner/name``, git's short way to write an SSH address.
_SHORT_SSH = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[A-Za-z0-9.-]+):(?!//)(?P<path>[^\s]+)$")
#: What GitHub allows in an owner's and a repository's name.
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,98}[A-Za-z0-9])?$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass(frozen=True, slots=True)
class ForgeRepository:
    """A repository at a forge Foreman can read."""

    host: str
    owner: str
    name: str

    def __str__(self) -> str:
        return f"{self.host}/{self.owner}/{self.name}"


@dataclass(frozen=True, slots=True)
class NotAForge:
    """Why a remote is not one Foreman can read, in a sentence."""

    why: str


def read_address(address: str) -> ForgeRepository | NotAForge:
    """The repository a remote's address names, or why Foreman cannot read CI there."""

    host, path = _host_and_path(address.strip())
    if not host:
        return NotAForge("its remote is a folder and not a forge")
    if host not in _GITHUB_HOSTS:
        return NotAForge(f"its remote is at {host}, and Foreman reads CI at github.com only")
    parts = path.strip("/").removesuffix(".git").split("/")
    if len(parts) != 2 or not _OWNER.match(parts[0]) or not _NAME.match(parts[1]) or parts[1] in (".", ".."):
        return NotAForge("its remote at github.com does not name a repository")
    return ForgeRepository("github.com", parts[0], parts[1])


def _host_and_path(address: str) -> tuple[str, str]:
    if "://" in address:
        try:
            parsed = urlsplit(address)
            host = (parsed.hostname or "").lower()
        except ValueError:
            return "", ""
        return (host, parsed.path) if parsed.scheme != "file" and _HOST.match(host) else ("", "")
    if _DRIVE.match(address):
        return "", ""
    short = _SHORT_SSH.match(address)
    return (short["host"].lower(), short["path"]) if short else ("", "")

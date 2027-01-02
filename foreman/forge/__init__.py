"""Reading a project's forge: GitHub, or wherever its repository is hosted and its CI runs.

Only reading, and only what CI said of the default branch (ADR
ci-on-the-default-branch). The seam is made for the connection the releases
proposal plans (``docs/proposals/2026-12-24-releases-and-deployment.md``) to
take over:

- ``address``: which forge and which repository a git remote's address names;
- ``reading``: what any forge answers (:class:`~foreman.forge.reading.CiReader`)
  and how it says that it could not (:class:`~foreman.forge.reading.ForgeError`);
- ``github``: GitHub, by its public API.

Nothing here knows a project, a person or the database: a reader is given a
repository's address and, where the project names one, a token.
"""

from __future__ import annotations

from .address import ForgeRepository, NotAForge, read_address
from .github import GitHub
from .reading import CiReader, ForgeError, Listing

__all__ = ["CiReader", "ForgeError", "ForgeRepository", "GitHub", "Listing", "NotAForge", "read_address"]

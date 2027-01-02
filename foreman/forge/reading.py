"""What a forge is asked about CI, whichever forge it is, and how it fails to answer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain.ci import CiJob, CiRun

#: Why a forge could not be read.
UNREACHABLE = "unreachable"  # no answer, a slow one, or an error of its own
NONSENSE = "nonsense"  # an answer that is not what its API documents
NOT_THERE = "not_there"  # no such repository for this reader: a private one looks the same
MOVED = "moved"  # the repository has another address now, which is not followed
REFUSED = "refused"  # the token is not accepted
LIMITED = "limited"  # too many requests from this server


class ForgeError(Exception):
    """A forge that could not be read: ``kind`` is one of the above, and the message a sentence for a person.

    The message is Foreman's own. What the forge wrote is not in it, and
    neither is anything of the request.
    """

    def __init__(self, kind: str, message: str, *, not_before: datetime | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        #: When the forge said it may be asked again.
        self.not_before = not_before


@dataclass(frozen=True, slots=True)
class Listing:
    """The latest runs of CI for the pushes to one branch, and whether there are more than these."""

    runs: tuple[CiRun, ...]
    cut: bool = False


class CiReader(Protocol):
    """One repository at a forge. Each call is one request."""

    #: Set after each request: no further one before this moment, by the forge's own word.
    closed_until: datetime | None

    def pushed_runs(self, branch: str) -> Listing:
        """The latest runs started by a push to ``branch``. Raises :class:`ForgeError`."""

    def failed_jobs(self, run: CiRun) -> tuple[CiJob, ...]:
        """The jobs of a run that failed, by name. Raises :class:`ForgeError`."""

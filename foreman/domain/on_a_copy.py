"""What is done on a copy of the database stays in the copy.

A copy (``foreman/store/review_copy.py``) keeps each project's repository path
and settings, so what a request or a command does to a repository it would do
to the real one. It is refused where it would be done, not at each button:

- a *piece of work* is one request of the dashboard's API or one command
  (:func:`piece_of_work`). A store opened in it that is on a copy says so on it;
- :func:`refuse_on_a_copy` is called where a repository is written and where a
  program is started. In a piece of work on a copy it raises, and notes on it
  that it did, so that code which catches the error and goes on is refused all
  the same when the piece of work ends;
- git, which is most of it, passes :func:`git_on_a_copy`
  (``domain/childenv.py`` ``run_clean``): what only reads runs, anything else
  is refused;
- what the piece of work wrote in the copy is taken back
  (``StoreBase.close``), so what is refused has changed nothing.

Outside a piece of work on a copy each of these does nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .errors import DatabaseCopyError

#: Said for everything refused here, by the API and by the command line.
COPY_REFUSAL = (
    "This is a copy of the database, whose projects name the real repositories: "
    "nothing done here changes one or starts an agent."
)


@dataclass
class PieceOfWork:
    """One request, or one command: whether it is on a copy, and whether something of it was refused."""

    on_a_copy: bool = False
    refused: bool = False
    #: Whether the database at each address it opened is a copy: asked once.
    _opened: dict[str, bool] = field(default_factory=dict)

    def opens(self, address: str, is_copy: Callable[[], bool]) -> bool:
        """Note that a store on ``address`` was opened in it; whether that is a copy."""

        if address not in self._opened:
            self._opened[address] = is_copy()
        self.on_a_copy = self.on_a_copy or self._opened[address]
        return self._opened[address]


_CURRENT: ContextVar[PieceOfWork | None] = ContextVar("foreman_piece_of_work", default=None)

#: The command this process runs. A thread started by hand has no context of
#: the one that started it, and is a part of the process's command all the same.
_command: PieceOfWork | None = None


@contextmanager
def piece_of_work(*, on_a_copy: bool = False, whole_process: bool = False) -> Iterator[PieceOfWork]:
    """What runs inside is one piece of work; with ``whole_process``, whatever else the process does too."""

    global _command
    work = PieceOfWork(on_a_copy=on_a_copy)
    before, token = _command, _CURRENT.set(work)
    if whole_process:
        _command = work
    try:
        yield work
    finally:
        _CURRENT.reset(token)
        _command = before


def current_work() -> PieceOfWork | None:
    """The piece of work this is a part of, if it is one of any."""

    return _CURRENT.get() or _command


def on_a_copy() -> bool:
    work = current_work()
    return work is not None and work.on_a_copy


def refuse_on_a_copy() -> None:
    """Raise ``DatabaseCopyError`` in a piece of work on a copy.

    Called before a repository or a folder of it is written and before a
    program is started. ``tests/test_a_copy_leaves_the_repository.py`` finds
    the code that does either without it.
    """

    work = current_work()
    if work is not None and work.on_a_copy:
        work.refused = True
        raise DatabaseCopyError(COPY_REFUSAL)


# --- git ----------------------------------------------------------------------------

#: What of git only reads, whatever its arguments.
_READS = frozenset(
    {
        "blame", "cat-file", "check-attr", "check-ignore", "check-ref-format", "cherry", "describe",
        "diff", "diff-files", "diff-index", "diff-tree", "for-each-ref", "grep", "log", "ls-files",
        "ls-remote", "ls-tree", "merge-base", "name-rev", "range-diff", "rev-list", "rev-parse",
        "shortlog", "show", "show-ref", "status", "var", "version",
    }
)
#: What reads only when its first argument is one of these.
_READS_WITH: dict[str, frozenset[str]] = {
    "branch": frozenset({"--show-current", "--list"}),
    "bundle": frozenset({"list-heads", "verify"}),
    "config": frozenset({"--get", "--get-all", "--get-regexp", "--list"}),
    "merge-file": frozenset({"-p", "--stdout"}),
    "remote": frozenset({"get-url"}),
    "stash": frozenset({"list", "show"}),
    "tag": frozenset({"--list"}),
    "worktree": frozenset({"list"}),
}
#: What writes an index, and nothing else when the index is one the caller made for itself.
_WRITES_AN_INDEX = frozenset({"read-tree", "update-index"})
#: git's own options that take their value as the next argument.
_OPTIONS_WITH_A_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"})


def _only_reads(arguments: Sequence[str], environ: Mapping[str, str] | None) -> bool:
    """Whether ``git <arguments>`` changes nothing. What is not known to read is taken to write."""

    rest = list(arguments)
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in _OPTIONS_WITH_A_VALUE else rest[1:]
    if not rest:
        return False
    command, given = rest[0], rest[1:]
    if command in _READS:
        # The one way these write a file.
        return not any(argument.startswith("--output") for argument in given)
    if command in _WRITES_AN_INDEX:
        return bool((environ or {}).get("GIT_INDEX_FILE"))
    if command == "config" and len(given) == 1:
        return not given[0].startswith("-") or given[0] == "--list"
    if command == "symbolic-ref":
        return sum(not argument.startswith("-") for argument in given) == 1 and "--delete" not in given and "-d" not in given
    return bool(given) and given[0] in _READS_WITH.get(command, frozenset())


def git_on_a_copy(command: Sequence[str], environ: Mapping[str, str] | None = None) -> list[str]:
    """The git command to run for ``command`` in a piece of work on a copy, or a refusal.

    One that only reads runs, told not to write the index anew: ``git status``
    and ``git diff`` do that in passing, and the index is the real one.
    ``environ`` is what the caller set for this command.
    """

    program, *arguments = [str(part) for part in command]
    if program != "git" or not _only_reads(arguments, environ):
        refuse_on_a_copy()
    return [program, "--no-optional-locks", "-c", "diff.autoRefreshIndex=false", *arguments]

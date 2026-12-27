"""The project's own way to run only some test files: ``chosen_tests_command`` (ADR the-plans-checks-fail-before-the-work).

The setting is a shell command with ``{tests}`` where the files go, such as
``./venv/bin/python -m pytest {tests}``. The files' names come from an agent's
record and its commits, so none of them may become a command, an option or a
second word. Two independent guards hold that:

- a name is put in only when every character of it is one no shell gives a
  meaning that runs something (:func:`refused_name`), and it is quoted;
- ``{tests}`` stands alone in the command, outside any quotes, so that a
  shell reads the quoting it is given (:func:`command_problem`).

Pure: the settings check the command, the engine fills it in.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

PLACEHOLDER = "{tests}"

#: What a file's name may be made of: letters of any language, digits, and
#: signs that neither run, join, expand into a command nor end a word.
_SAFE_NAME = re.compile(r"[\w./@+=,:%\[\]-]+")


def command_problem(command: str) -> str | None:
    """What keeps a ``chosen_tests_command`` from being used, in words; None when nothing does."""

    if PLACEHOLDER not in command:
        return f"must hold {PLACEHOLDER} where the test files go, such as `./venv/bin/python -m pytest {PLACEHOLDER}`"
    if "\n" in command or "\r" in command or "\0" in command:
        return "must be one line"
    # Not posix: the quotes stay on the words, so a quoted placeholder is seen.
    words = shlex.shlex(command, posix=False, punctuation_chars=True)
    words.whitespace_split = True
    words.commenters = ""
    try:
        found = list(words)
    except ValueError:
        return "has a quote that is not closed"
    if found.count(PLACEHOLDER) != command.count(PLACEHOLDER):
        return (
            f"must have {PLACEHOLDER} as a word of its own, outside quotes: Foreman quotes each file's name itself. "
            "Put a longer command in a script that takes the files as its arguments"
        )
    return None


def refused_name(path: str) -> str | None:
    """Why a file's name is not put in a command, in words; None when it may be."""

    if not _SAFE_NAME.fullmatch(path):
        return (
            "its file's name has a character Foreman does not put in a command: "
            "use letters, digits and `. _ - / @ + = , : % [ ]`"
        )
    if path.startswith(("-", "/")) or ".." in path.split("/"):
        return "its file is not named by a path inside the repository"
    return None


def command_for(command: str, paths: Sequence[str]) -> str:
    """The command that runs ``paths``. Raises ``ValueError`` for a command or a name that may not be used."""

    problem = command_problem(command)
    if problem:
        raise ValueError(f"chosen_tests_command {problem}.")
    if not paths:
        raise ValueError("There is no test file to run.")
    for path in paths:
        refused = refused_name(path)
        if refused:
            raise ValueError(f"{path!r}: {refused}")
    return command.replace(PLACEHOLDER, " ".join(shlex.quote(path) for path in paths))


__all__ = ["PLACEHOLDER", "command_for", "command_problem", "refused_name"]

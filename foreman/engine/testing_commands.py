"""Whether a command runs tests (ADR-0052, as sharpened by FOR-239).

A code review's approval lists the tests it ran. The entry counts only when
its command is one that runs tests, so ``ls`` or ``pytest --collect-only`` is
not a test run. A command is a simple command as words (what
``verdict.command_parts`` returns: wrappers such as ``timeout`` and ``env``
already taken off). It runs tests when both hold:

1. it is a test run, one of:

   - a recognised test runner: ``pytest`` (``py.test``, ``python -m pytest``),
     ``python -m unittest``, ``npm|pnpm|yarn|bun test`` (and ``run test``, a
     script whose name starts with ``test``), ``vitest``, ``jest``,
     ``dotnet test``, ``cargo test`` (``cargo nextest run``), ``go test``,
     ``mvn|gradle`` with a ``test``, ``check`` or ``verify`` goal, ``ctest``,
     ``make test|tests|check`` (and ``test-x``, ``test_x``, ``check-x``),
     ``tox``, ``nox``; behind a launcher (``npx``, ``pnpm exec``, ``uv run``,
     ``poetry run``, ``python -m``) it is the command launched;
   - the project's configured ``test_command`` or a narrowing of it: the same
     words with paths or selectors added after them (option flags may differ);
   - the project's own script named in ``test_command`` (``scripts/test.sh``,
     ``python scripts/run_tests.py``), with any arguments;

2. no option on it stops tests from running: ``--collect-only``, ``--co``,
   ``--help``, ``-h``, ``--version``, ``--list``, ``--dry-run`` and the like,
   and each runner's own (``make -n``, ``ctest -N``, ``cargo test --no-run``,
   ``go test -list``, ``mvn -DskipTests``).

A ``test_command`` of several commands (``npm run build && pytest``) names
each of them: Foreman cannot tell which one is the test.
"""

from __future__ import annotations

from collections.abc import Sequence
import re

#: Long options that stop any runner from running tests, in lower case
#: (``--listTests`` is compared as ``--listtests``).
_STOPS_ANY = frozenset(
    {
        "--help",
        "--version",
        "--collect-only",
        "--co",
        "--list",
        "--list-tests",
        "--listtests",
        "--listenvs",
        "--listenvs-all",
        "--dry-run",
        "--no-run",
        "--notest",
        "--setup-plan",
        "--setup-only",
        "--fixtures",
        "--markers",
        "--show-only",
        "--showconfig",
        "--just-print",
        "--recon",
        "--question",
    }
)
#: Short options that stop any of them.
_STOPS_ANY_SHORT = frozenset({"-h", "-?"})
#: Each runner's own options that stop it, exactly as written (``pytest -V``
#: is its version, ``pytest -v`` is not).
_STOPS: dict[str, frozenset[str]] = {
    "pytest": frozenset({"-V"}),
    "make": frozenset({"-n", "-q", "-v"}),
    "ctest": frozenset({"-N"}),
    "tox": frozenset({"-l", "-a"}),
    "nox": frozenset({"-l"}),
    "dotnet": frozenset({"-t"}),
    "go": frozenset({"-list", "-c"}),
    "cargo": frozenset({"-V"}),
    "vitest": frozenset({"-v"}),
    "mvn": frozenset({"-v", "-DskipTests", "-Dmaven.test.skip"}),
    "gradle": frozenset({"-v", "-m"}),
}

_PYTHON = re.compile(r"^(?:python|pypy)[\d.]*$|^py$")
_INTERPRETERS = re.compile(
    r"^(?:(?:python|pypy)[\d.]*|py|bash|sh|zsh|node|deno|bun|ruby|perl|php|pwsh|powershell)$"
)
_SCRIPT_SUFFIX = re.compile(r"\.(?:sh|bash|py|ps1|cmd|bat|js|mjs|cjs|ts|rb|pl)$", re.IGNORECASE)
_PROGRAM_SUFFIX = re.compile(r"\.(?:exe|cmd|bat|ps1)$", re.IGNORECASE)
_NODE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
#: Options of a program that take the next word as their value.
_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "npm": frozenset({"--prefix", "-C", "--dir", "--cwd", "--filter", "-F", "-w", "--workspace"}),
    "make": frozenset({"-C", "-f", "-o", "-W", "-I", "--directory", "--file", "--makefile"}),
    "gradle": frozenset({"-x", "--exclude-task", "-p", "--project-dir", "-b", "--build-file"}),
    "mvn": frozenset({"-f", "--file", "-pl", "--projects", "-s", "--settings", "-P"}),
    "dotnet": frozenset(),
}
_MAKE_TARGET = re.compile(r"^(?:tests?|check)$|^(?:test[-_]|check-)")
_BUILD_GOAL = re.compile(r"^(?:.*:)?(?:test|check|verify)$")
_TOX_OTHER = frozenset({"list", "l", "config", "devenv", "exec"})
_VITEST_OTHER = frozenset({"list", "init"})


def program_name(word: str) -> str:
    """A program as its name: no directory, no ``.exe``; ``./gradlew`` is ``gradle``."""

    name = _PROGRAM_SUFFIX.sub("", re.split(r"[\\/]", word)[-1])
    return {"gradlew": "gradle", "mvnw": "mvn", "gmake": "make", "py.test": "pytest"}.get(name, name)


def _positionals(words: Sequence[str], value_options: frozenset[str] = frozenset()) -> list[int]:
    """Where the words that are not options are, up to a bare ``--``."""

    found: list[int] = []
    skip = False
    for index, word in enumerate(words):
        if skip:
            skip = False
        elif word == "--":
            break
        elif word.startswith("-"):
            skip = word in value_options
        else:
            found.append(index)
    return found


def runner_of(words: Sequence[str]) -> str | None:
    """The recognised test runner a simple command starts, or None.

    Says only what the command is (``pytest --collect-only`` is ``pytest``);
    :func:`stops_tests` says whether it then runs anything.
    """

    words = list(words)
    if not words:
        return None
    name, rest = program_name(words[0]), words[1:]
    if name in ("pytest", "unittest", "jest", "ctest", "nox"):
        return name
    if _PYTHON.match(name):
        # ``python -m pytest x`` is ``pytest x``.
        if "-m" in rest and not _positionals(rest[: rest.index("-m")]):
            return runner_of(rest[rest.index("-m") + 1 :])
        return None
    at = _positionals(rest, _VALUE_OPTIONS.get("npm" if name in _NODE_MANAGERS else name, frozenset()))
    first = rest[at[0]] if at else ""
    after = rest[at[0] + 1 :] if at else []
    if name in ("npx", "bunx"):
        return runner_of(rest[at[0] :]) if at else None
    if name in ("uv", "poetry", "pipenv", "hatch", "pdm"):
        return runner_of(after) if first == "run" else None
    if name in _NODE_MANAGERS:
        if first in ("test", "t", "tst") or first.startswith("test:"):
            return name
        if first in ("run", "run-script"):
            script = next((word for word in after if not word.startswith("-")), "")
            return name if script == "test" or re.match(r"test[:_-]", script) else None
        if first in ("exec", "x", "dlx"):
            return runner_of(after[1:] if after[:1] == ["--"] else after)
        # ``yarn vitest run x``, ``pnpm jest``: the program of the project it starts.
        return runner_of(rest[at[0] :]) if at and name != "npm" else None
    if name == "vitest":
        return None if first in _VITEST_OTHER else name
    if name == "tox":
        return None if first in _TOX_OTHER else name
    if name in ("dotnet", "go"):
        return name if first == "test" else None
    if name == "cargo":
        toolchain = [rest[i] for i in at if not rest[i].startswith("+")]
        if toolchain[:1] == ["test"] or toolchain[:2] == ["nextest", "run"]:
            return name
        return None
    if name in ("mvn", "gradle"):
        return name if any(_BUILD_GOAL.match(rest[i]) for i in at) else None
    if name == "make":
        targets = [rest[i] for i in at if "=" not in rest[i]]
        return name if any(_MAKE_TARGET.match(target) for target in targets) else None
    return None


def stops_tests(words: Sequence[str], runner: str | None = None) -> bool:
    """Whether an option on the command stops tests from running.

    The options any runner stops at (``--help``, ``--collect-only``,
    ``--dry-run``...), and ``runner``'s own. An option is read by its name:
    ``--list=x`` is ``--list``.
    """

    own = _STOPS.get(runner or "", frozenset())
    for word in words[1:]:
        if not word.startswith("-"):
            continue
        option = word.split("=", 1)[0]
        if option.lower() in _STOPS_ANY or option in _STOPS_ANY_SHORT or option in own:
            return True
    return False


def _bare(words: Sequence[str]) -> list[str]:
    return [word for word in words if not word.startswith("-")]


def _path(word: str) -> str:
    return re.sub(r"^(?:\./)+", "", word.replace("\\", "/"))


def own_script(words: Sequence[str]) -> str | None:
    """The project's script a command starts, or None.

    ``scripts/test.sh x`` and ``bash scripts/test.sh x`` start
    ``scripts/test.sh``: a program given by its path, or the file an
    interpreter is handed. ``python -m x`` and ``python -c x`` start none.
    """

    words = list(words)
    if not words:
        return None
    if _INTERPRETERS.match(program_name(words[0])):
        at = _positionals(words[1:])
        if not at or any(word in ("-m", "-c", "-e") for word in words[1 : at[0] + 1]):
            return None
        script = words[1 + at[0]]
        return _path(script) if "/" in script or "\\" in script or _SCRIPT_SUFFIX.search(script) else None
    if "/" in words[0] or "\\" in words[0] or _SCRIPT_SUFFIX.search(words[0]):
        # A runner by its path (``./venv/bin/pytest``) is the runner, not a script.
        return None if runner_of(words[:1]) else _path(words[0])
    return None


def narrows(words: Sequence[str], configured: Sequence[str]) -> bool:
    """Whether a command is the configured one, or it with paths or selectors added.

    The configured command's words, option flags aside, are the first words
    of the command's: ``make test`` and ``make test ARGS=x`` are
    ``make test``; ``make lint`` is not.
    """

    wanted, given = _bare(configured), _bare(words)
    return bool(wanted) and given[: len(wanted)] == wanted


def runs_tests(words: Sequence[str], test_command: Sequence[Sequence[str]] = ()) -> bool:
    """Whether a simple command runs tests (see the module's rule).

    ``test_command`` is the project's configured test command, as its simple
    commands (``verdict.command_parts``).
    """

    words = list(words)
    if not words:
        return False
    runner = runner_of(words)
    if stops_tests(words, runner):
        return False
    if runner is not None:
        return True
    script = own_script(words)
    return any(
        narrows(words, configured) or (script is not None and script == own_script(configured))
        for configured in test_command
    )

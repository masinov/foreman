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
   - the project's own test program: the script or the Python module
     ``test_command`` starts (``scripts/test.sh``, ``python
     scripts/run_tests.py``, ``python -m tests.run``), with any arguments: a
     run without the project's ``--report`` option, with ``--jobs 1`` or with
     chosen tests is a narrowed run of the project's tests (FOR-361). Node's
     own test runner (``node --test``) is such a program too: only ``--test``
     has to be there, and ``node server.js`` is not it. A module
     that does more than run tests (``python -m coverage``, ``python -m
     django``) is not enough by itself;
   - any other configured ``test_command`` (``just verify``) or a narrowing of
     it: the same words with paths or selectors added after them. Option flags
     may differ, and so may an option that says where the results go
     (``--report x``);

2. no option on it stops tests from running: ``--collect-only``, ``--co``,
   ``--help``, ``-h``, ``--version``, ``--list``, ``--dry-run`` and the like,
   and each runner's own (``make -n``, ``ctest -N``, ``cargo test --no-run``,
   ``go test -list``, ``mvn -DskipTests``).

A ``test_command`` of several commands (``npm run build && pytest``) names
each of them: Foreman cannot tell which one is the test.

:func:`why_no_tests` says, for a command that is refused, what differs from
the project's command.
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


def stopping_option(words: Sequence[str], runner: str | None = None) -> str | None:
    """The option on the command that stops tests from running, or None.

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
            return option
    return None


#: An option whose value says where the results go: it never says what runs.
_RESULTS_OPTION = re.compile(
    r"^--?(?:[\w-]+-)?(?:reports?(?:-dir|-file)?|junit(?:-?xml)?|results(?:-dir|-directory)?|output(?:-dir|-file)?)$"
)
#: The directory Foreman gives a test command for its report.
_REPORT_DIR = "FOREMAN_TEST_REPORT_DIR"


def _bare_at(words: Sequence[str]) -> list[int]:
    """Where the words that say what runs are: no option flags, and nothing that says where results go."""

    return [
        index
        for index, word in enumerate(words)
        if not word.startswith("-")
        and _REPORT_DIR not in word
        and not (index and _RESULTS_OPTION.match(words[index - 1]))
    ]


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


#: Python modules that do more than run tests, or start another program: that a
#: command starts one of them does not say that it runs the project's tests.
_NOT_ONLY_TESTS = frozenset(
    {
        "cProfile", "coverage", "debugpy", "django", "doit", "flask", "hatch", "invoke", "pdb", "pdm",
        "pip", "pipenv", "poetry", "profile", "runpy", "trace", "uv",
    }
)
_PYTHON_VALUE_OPTIONS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
#: What starts a program in the project's environment (``uv run x``), and the
#: options that take the next word as their value.
_RUN_LAUNCHERS = frozenset({"uv", "poetry", "pipenv", "hatch", "pdm"})
_RUN_VALUE_OPTIONS = frozenset(
    {"--with", "--extra", "--group", "--python", "-p", "--package", "--project", "--directory", "--env-file"}
)


def own_module(words: Sequence[str]) -> str | None:
    """The module a Python command starts (``python -m tests.run x``), or None.

    Only the interpreter's own ``-m`` counts: in ``python x.py -m tests.run``
    and ``python -c x -m tests.run`` it is an argument of something else.
    """

    if not words or not _PYTHON.match(program_name(words[0])):
        return None
    index = 1
    while index < len(words):
        word = words[index]
        if word == "-m":
            return words[index + 1] if index + 1 < len(words) else None
        if not word.startswith("-") or word.startswith("-c") or word in ("-", "--"):
            return None
        if word.startswith("-m"):
            return word[2:]
        index += 2 if word in _PYTHON_VALUE_OPTIONS else 1
    return None


#: Node with its own test runner, as :func:`own_program` names it.
_NODE_TEST = "node --test"
#: Node's options that take the next word as their value (``--test-reporter
#: junit`` and the other ``--test-x`` ones may, too).
_NODE_VALUE_OPTION = re.compile(
    r"^(?:-r|--require|--import|--loader|--experimental-loader|-C|--conditions|--test-[\w-]+)$"
)


def _is_node_test(words: Sequence[str]) -> bool:
    """Whether a command is ``node --test``, whatever its other options.

    ``--test`` counts only as node's own option: in ``node server.js --test``
    it is an argument of the script.
    """

    if not words or program_name(words[0]) != "node":
        return False
    value = False
    for word in words[1:]:
        if word == "--test":
            return True
        if word == "--" or (not word.startswith("-") and not value):
            return False
        value = _NODE_VALUE_OPTION.match(word) is not None
    return False


def own_program(words: Sequence[str]) -> str | None:
    """The project's own program a command starts, as a person would name it, or None.

    A script (``scripts/test.sh``) or a Python module (``python -m
    tests.run``), whichever interpreter it is given to, also behind ``uv
    run`` and the like, or ``node --test``. A module that does more than run
    tests is none.
    """

    words = list(words)
    if words and program_name(words[0]) in _RUN_LAUNCHERS:
        at = _positionals(words[1:], _RUN_VALUE_OPTIONS)
        if len(at) < 2 or words[1 + at[0]] != "run":
            return None
        words = words[1 + at[1] :]
    if _is_node_test(words):
        return _NODE_TEST
    module = own_module(words)
    if module is not None:
        return None if module.split(".")[0] in _NOT_ONLY_TESTS else f"python -m {module}"
    return own_script(words)


def _lacks(words: Sequence[str], configured: Sequence[str]) -> list[str]:
    """What keeps a command from being the configured one, or it with words added; empty when nothing does.

    The configured command's words (:func:`_bare_at`) are the first words of
    the command's: ``make test`` and ``make test ARGS=x`` are ``make test``;
    ``make lint`` is not.
    """

    at = _bare_at(configured)
    wanted, given = [configured[index] for index in at], [words[index] for index in _bare_at(words)]
    if not wanted:
        return ["the project's command names no program"]
    if given[:1] != wanted[:1]:
        return [f"it starts `{words[0]}`, not `{wanted[0]}`"]
    if given[: len(wanted)] == wanted:
        return []
    lacks = []
    for index, word in list(zip(at, wanted))[1:]:
        if word in given:
            continue
        option = configured[index - 1]
        if option.startswith("-") and option not in words:
            lacks.append(f"the option {option} is missing (the project's command has `{option} {word}`)")
        elif option.startswith("-"):
            lacks.append(f"the option {option} has another value than `{word}`")
        else:
            lacks.append(f"`{word}` is missing")
    if not lacks:
        lacks.append(f"`{' '.join(wanted)}` must come first, in that order, and what you add after it")
    return lacks


def _is_projects(words: Sequence[str], configured: Sequence[str]) -> bool:
    """Whether a command starts the project's own test program, or narrows its test command."""

    wanted = own_program(configured)
    return own_program(words) == wanted if wanted is not None else not _lacks(words, configured)


def runs_tests(words: Sequence[str], test_command: Sequence[Sequence[str]] = ()) -> bool:
    """Whether a simple command runs tests (see the module's rule).

    ``test_command`` is the project's configured test command, as its simple
    commands (``verdict.command_parts``).
    """

    words = list(words)
    if not words:
        return False
    runner = runner_of(words)
    if stopping_option(words, runner) is not None:
        return False
    return runner is not None or any(_is_projects(words, configured) for configured in test_command)


def why_no_tests(
    commands: Sequence[Sequence[str]], test_command: Sequence[Sequence[str]] = ()
) -> str:
    """Why none of a line's simple commands runs tests, for the one who has to run another.

    Names the option that stops the tests, or what differs from the
    project's test command, comparing the two simple commands that are most
    alike. Empty when there is nothing to compare.
    """

    for words in commands:
        runner = runner_of(words)
        option = stopping_option(words, runner)
        if option and (runner or any(_is_projects(words, configured) for configured in test_command)):
            return f"with the option {option} no test runs"
    pairs = [(words, configured) for words in commands for configured in test_command if words and configured]
    if not pairs:
        return ""

    def alike(pair: tuple[Sequence[str], Sequence[str]]) -> tuple[bool, int]:
        words, configured = pair
        return program_name(words[0]) == program_name(configured[0]), len(set(words) & set(configured))

    words, configured = max(pairs, key=alike)
    wanted = own_program(configured)
    if wanted is None:
        differs = "; ".join(_lacks(words, configured))
    elif wanted == _NODE_TEST and program_name(words[0]) == "node":
        differs = "the option --test is missing"
    else:
        module = own_module(words)
        started = own_program(words) or (f"python -m {module}" if module else words[0])
        differs = f"it starts `{started}`, not `{wanted}`"
    return f"compared with the project's `{' '.join(configured)}`, {differs}"

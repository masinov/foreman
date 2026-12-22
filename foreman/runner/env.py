"""Environment resolution helpers for native agent runners."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import os
from pathlib import Path

from ..domain.childenv import AGENT_STEP_ENV, _holds, _known_addresses, refuses_database_variable, run_clean
from .base import PreflightError


#: Host variables an agent process is started with. Everything else in the
#: engine's environment (tokens for the dashboard, the forge, cloud accounts,
#: an SSH agent) stays with the engine. A role names what else it needs in
#: ``[agent.env]``; a project in the ``agent_env_passthrough`` setting. ADR-0023.
AGENT_ENV_NAMES: frozenset[str] = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM",
        "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    }
)
#: Prefixes of host variables an agent process is started with: locale and
#: per-user directories, and the backends' own configuration and keys.
AGENT_ENV_PREFIXES: tuple[str, ...] = (
    "LC_", "XDG_", "ANTHROPIC_", "CLAUDE_", "OPENAI_", "CODEX_", "GEMINI_",
)

#: What a Windows program cannot start without, or finds its user's
#: directories and other programs with. Python gives a Windows environment's
#: names in capitals. They name the machine and its user and hold no secret.
WINDOWS_ENV_NAMES: frozenset[str] = frozenset(
    {
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS",
        "USERPROFILE", "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "PUBLIC",
        "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
        "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PSMODULEPATH",
    }
)

#: Variables of a Claude Code session the engine was itself started from (an
#: operator who starts ``foreman serve`` from Claude Code's shell). They name
#: that session and reach it: ``CLAUDE_CODE_MESSAGING_SOCKET`` and its token
#: let a process talk to the operator's own interactive session (seen on
#: 2026-11-27, from a sandboxed reviewer allowed unix sockets). An agent is a
#: session of its own and never gets them, whatever the prefixes above pass.
SESSION_ENV_NAMES: frozenset[str] = frozenset(
    {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CODE_ENTRYPOINT",
     "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_SSE_PORT"}
)
SESSION_ENV_PREFIXES: tuple[str, ...] = (
    "CLAUDE_CODE_MESSAGING_", "CLAUDE_CODE_SESSION_", "CLAUDE_CODE_CHILD_",
)


def is_session_variable(name: str) -> bool:
    """Whether ``name`` belongs to the Claude Code session the engine runs in."""

    return name in SESSION_ENV_NAMES or name.startswith(SESSION_ENV_PREFIXES)

#: Set for every agent process, both backends: a command the agent runs must
#: never stop to ask a person, because nobody is there. Git gets a no-op
#: editor (a bare ``git commit`` or ``git rebase --continue`` would open one),
#: no pager, and no credential prompt on a terminal. A role's own
#: ``[agent.env]`` wins.
NON_INTERACTIVE_ENV: dict[str, str] = {
    "GIT_EDITOR": "true",
    "EDITOR": "true",
    "VISUAL": "true",
    "GIT_PAGER": "cat",
    "PAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
}

_DATA = Path(__file__).resolve().parent.parent / "data"
#: The directory put first on an agent's path. It holds one program, a ``git``
#: that refuses the stash commands that write in the repository
#: ``STASH_GUARD_ENV`` names, and runs the real git for everything else.
AGENT_BIN = _DATA / "agent-bin"
#: Puts ``AGENT_BIN`` first again in a bash whose profile set the path anew.
AGENT_PATH_SCRIPT = _DATA / "shell" / "agent-path.sh"
STASH_GUARD_ENV = "FOREMAN_STASH_GUARD"
AGENT_BIN_ENV = "FOREMAN_AGENT_BIN"


def shared_repository(working_dir: str | Path) -> Path | None:
    """The git directory ``working_dir`` shares with other worktrees, or ``None``.

    A repository has one stash for all its worktrees. A clone with no other
    worktree (a sandboxed step's copy) shares it with nobody.
    """

    try:
        done = run_clean(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=Path(working_dir), capture_output=True, text=True, check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    common = (Path(working_dir) / done.stdout.strip()).resolve()
    try:
        shared = any((common / "worktrees").iterdir())
    except OSError:
        shared = False
    return common if shared else None


def stash_guard(environment: Mapping[str, str], working_dir: str | Path) -> dict[str, str]:
    """What to add to ``environment`` so that ``git stash`` is refused in a shared repository.

    Two tasks' agents that both stash can each pop the other's uncommitted
    work (finding FOR-F65). Empty when the repository has no other worktree.
    """

    common = shared_repository(working_dir)
    if common is None:
        return {}
    program = AGENT_BIN / "git"
    if not os.access(program, os.X_OK):
        # A shell would pass over it and find the real git, without a word.
        raise PreflightError(
            f"{program} is missing or cannot be run. It keeps an agent's `git stash` from "
            "taking another task's work; reinstall Foreman, or make the file executable."
        )
    added = {
        "PATH": os.pathsep.join(
            part for part in (str(AGENT_BIN), environment.get("PATH", os.defpath)) if part
        ),
        STASH_GUARD_ENV: common.as_posix(),
    }
    # Git Bash writes a Windows path its own way, so the script is not used there.
    if os.name != "nt" and "BASH_ENV" not in environment:
        added[AGENT_BIN_ENV] = str(AGENT_BIN)
        added["BASH_ENV"] = str(AGENT_PATH_SCRIPT)
    return added


def agent_environment(
    extra: Mapping[str, str] | None = None,
    *,
    host: Mapping[str, str] | None = None,
    withheld: tuple[str, ...] = (),
    windows: bool | None = None,
    working_dir: str | Path | None = None,
) -> dict[str, str]:
    """The whole environment for one agent process.

    The host variables on the list above, then ``extra`` (the engine's own
    additions and the role's ``[agent.env]``) over them. Host variables whose
    name starts with one of ``withheld`` are left out; ``extra`` is not
    touched. On Windows (``windows``, by default this machine's own system)
    the names every Windows program needs are passed too. With the step's
    ``working_dir`` the agent's ``git stash`` is refused where the stash is
    shared with other tasks (``stash_guard``).

    ``AGENT_STEP_ENV`` is set last, over anything a role sets: the command
    line refuses there what only a person may do (``foreman.cli.agent_step``).
    """

    source = os.environ if host is None else host
    known = _known_addresses(source)
    names = AGENT_ENV_NAMES
    if os.name == "nt" if windows is None else windows:
        names = names | WINDOWS_ENV_NAMES
    environment = {
        name: value
        for name, value in source.items()
        if (name in names or name.startswith(AGENT_ENV_PREFIXES))
        and not is_session_variable(name)
        and not (withheld and name.startswith(withheld))
        # Whatever it is called, a host variable that holds the database's
        # address (or is one of its names) holds the server's password.
        and not refuses_database_variable(name)
        and not _holds(value, known)
    }
    environment.update(NON_INTERACTIVE_ENV)
    environment.update(extra or {})
    if working_dir is not None:
        environment.update(stash_guard(environment, working_dir))
    environment[AGENT_STEP_ENV] = "1"
    return environment


def passthrough_env(names: Iterable[str], *, host: Mapping[str, str] | None = None) -> dict[str, str]:
    """The host's values for the variables a project asks to pass through."""

    source = os.environ if host is None else host
    return {name: source[name] for name in names if name in source}


def resolve_env(spec: Mapping[str, str]) -> dict[str, str]:
    """Resolve declarative role environment values for one runner invocation.

    Supported values:
    - ``literal`` -> used as-is
    - ``env:NAME`` -> value from the host environment, required
    - ``env:NAME?fallback`` -> value from the host environment or fallback

    Keys ending in ``_DIR`` or ``_PATH`` are passed through ``expanduser`` so
    role examples can use stable home-relative config directories.
    """

    resolved: dict[str, str] = {}
    for key, raw_value in spec.items():
        value = _resolve_value(key, raw_value)
        if key.endswith(("_DIR", "_PATH")):
            value = os.path.expanduser(value)
        resolved[key] = value
    return resolved


def _resolve_value(key: str, raw_value: str) -> str:
    if not raw_value.startswith("env:"):
        return raw_value

    env_spec = raw_value.removeprefix("env:")
    name, separator, fallback = env_spec.partition("?")
    if not name:
        raise PreflightError(f"Invalid environment reference for {key}: missing variable name.")

    if refuses_database_variable(name):
        raise PreflightError(
            f"Invalid environment reference for {key}: {name} holds the database's "
            "location and is never given to an agent."
        )
    value = os.environ.get(name)
    if value is not None:
        return value
    if separator:
        return fallback
    raise PreflightError(f"Missing required environment variable {name} for {key}.")

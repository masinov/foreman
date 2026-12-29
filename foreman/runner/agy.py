"""The Antigravity CLI (``agy``) backend: Gemini and the models agy serves.

One run is one headless turn of ``agy`` in print mode, reading the prompt as
one ``stream-json`` message on standard input (a prompt can be larger than one
command-line argument may be) and writing ``stream-json`` events
(docs/adr/new-agy-backend.md):

- ``init``: the conversation id, which a later step resumes with
  ``--conversation``;
- ``step_update``: each step of the turn (a model response, a tool) as it
  starts and ends, with the step's token usage;
- ``result``: how the turn ended, with the conversation's running totals.

What the agent may do is set for the run alone with ``--settings``: agy's
mode is pinned (headless print mode otherwise runs in agy's ``auto`` mode,
which approves commands by itself), and the role's tools become agy's
permission rules. A permission nobody granted is refused in print mode, and
the run goes on: it never waits for an answer.

agy cannot keep a step to Foreman's sandbox or to no tools at all (its web
search runs whatever the rules say, and a working copy's own ``.agents/``
hooks run with the step), so such a step is refused here, and a role that asks
for one is refused when it is loaded (``definitions.roles``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
from typing import Any

from ..domain.agy import (
    AGY_COMMAND_TOOL,
    COMMAND_TOOL_NAMES,
    EDIT_TOOL_NAMES,
    FETCH_TOOL_NAMES,
    NO_SANDBOX_REASON,
    NO_SEARCH_LIMIT_REASON,
    NO_TOOLS_REASON,
    SEARCH_TOOL_NAME,
)
from ..domain.on_a_copy import refuse_on_a_copy
from .base import (
    AgentEvent,
    AgentRunConfig,
    AgentRunner,
    InfrastructureError,
    PreflightError,
    QuotaExhaustedError,
)
from .claude_code import launchable
from .env import agent_environment
from .process import DEFAULT_TICK_SECONDS, ManagedProcess, popen_kwargs
from .signals import extract_signal_events

#: Raw lines kept for the transcript are capped, as Claude Code's are.
RAW_LINE_MAX_CHARS = 8000
TOOL_RESULT_PREVIEW_CHARS = 500
#: How long the process may take to exit once its result line is read.
TERMINAL_EXIT_GRACE_SECONDS = 5.0
#: How long ``agy usage``, ``agy models`` and ``agy login --status`` may take.
QUERY_TIMEOUT_SECONDS = 60

#: agy's tools that change a file, and the parameter that names it.
EDIT_TOOLS: frozenset[str] = frozenset(
    {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
        "notebook_edit",
    }
)
_PATH_PARAMETERS = ("Path", "TargetFile", "AbsolutePath", "FilePath", "path", "file_path")
COMMAND_TOOL = AGY_COMMAND_TOOL

#: Flags of agy's own a role may set under ``[agent.flags]``; no other is
#: passed. The ones that decide what the agent may do (its mode, its settings,
#: its sandbox, skipping permissions) are Foreman's to set, never a role's.
PASSED_FLAGS: frozenset[str] = frozenset({"effort", "agent", "add_dir"})
#: Foreman's own flag: whether the role reaches MCP servers (Claude Code's name for it).
STRICT_MCP_FLAG = "strict_mcp_config"

_EXIT_CODE = re.compile(r"Command exited with code (-?\d+)")
_CONVERSATION_NOT_FOUND = re.compile(r"conversation \S+ not found", re.IGNORECASE)
_QUOTA_ERROR = re.compile(
    r"quota|usage limit|rate limit|resource[_ ]exhausted|limit (?:reached|exceeded)",
    re.IGNORECASE,
)
_RESETS_IN = re.compile(r"\bresets? in ((?:\d+\s*[dhms]\s*)+)", re.IGNORECASE)
_DURATION_PART = re.compile(r"(\d+)\s*([dhms])", re.IGNORECASE)
_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_AUTH_ERROR = re.compile(r"authentication required|not signed in|sign in", re.IGNORECASE)
_MODEL_ERROR = re.compile(r"unknown model|model .{0,80}not (?:found|available|supported)", re.IGNORECASE)

UsageReader = Callable[[], dict[str, Any] | None]


class AgyRunner(AgentRunner):
    """Run ``agy`` in print mode and turn its events into Foreman's."""

    def __init__(
        self,
        executable: str = "agy",
        *,
        popen_factory: Any = subprocess.Popen,
        clock: Any = time.monotonic,
        which: Any = shutil.which,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        usage_reader: UsageReader | None = None,
        query: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        utc_now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.executable = executable
        self._popen_factory = popen_factory
        self._clock = clock
        self._which = which
        self.tick_seconds = tick_seconds
        self._query = query
        self._usage_reader = usage_reader
        self._utc_now = utc_now

    # The command ---------------------------------------------------------------

    def build_command(self, config: AgentRunConfig) -> list[str]:
        """The ``agy`` command of one run; the prompt goes on standard input."""

        command = [
            self.executable,
            # The prompt is the stream's one message, not an argument.
            "-p=",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--settings",
            json.dumps(run_settings(config), sort_keys=True),
        ]
        if config.session_id:
            command.extend(["--conversation", config.session_id])
        if config.model:
            command.extend(["--model", config.model])
        command.extend(_flag_args(config.extra_flags))
        return command

    def run(self, config: AgentRunConfig) -> Iterator[AgentEvent]:
        """Run one turn and yield Foreman's agent events."""

        self._preflight()
        _check_enforceable(config)
        command = launchable(self.build_command(config), self._which)
        process_env = agent_environment(
            dict(config.env), withheld=config.withheld_host_env, working_dir=config.working_dir
        )
        try:
            proc = self._popen_factory(
                command,
                **popen_kwargs(cwd=config.working_dir, env=process_env, inherit_env=False),
            )
        except OSError as exc:
            raise PreflightError(f"agy preflight failed: unable to launch `{self.executable}`: {exc}") from exc

        managed = ManagedProcess(proc, name="agy", tick_seconds=self.tick_seconds)
        try:
            assert proc.stdin is not None
            try:
                proc.stdin.write(json.dumps({"event": "user", "message": {"content": config.prompt}}) + "\n")
                proc.stdin.close()
            except (OSError, ValueError) as exc:
                managed.kill()
                raise PreflightError(f"agy preflight failed: unable to write the prompt: {exc}") from exc

            start_time = self._clock()
            turn = _Turn(working_dir=config.working_dir)
            yield AgentEvent(
                "agent.started",
                payload={"command": shlex.join(command), "cwd": str(config.working_dir)},
            )
            for raw_line in managed.iter_lines():
                if raw_line is None:
                    gate = self._time_gate(managed, config, start_time)
                    if gate is not None:
                        yield gate
                        return
                    yield AgentEvent(
                        "agent.tick", payload={"elapsed_seconds": round(self._clock() - start_time, 1)}
                    )
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                for event in turn.read(line):
                    if event.event_type == _RESULT:
                        yield from self._ended(event.payload, turn, config, start_time)
                        managed.wait(timeout=TERMINAL_EXIT_GRACE_SECONDS)
                        yield from _stderr_events(managed)
                        return
                    yield event
                gate = self._time_gate(managed, config, start_time)
                if gate is not None:
                    yield gate
                    return

            managed.wait(timeout=TERMINAL_EXIT_GRACE_SECONDS)
            stderr = managed.stderr_text()
            yield from _stderr_events(managed)
            if _CONVERSATION_NOT_FOUND.search(stderr):
                # The shared retry starts a fresh session on this wording.
                raise InfrastructureError(f"agy: conversation not found: {stderr.strip()}")
            returncode = managed.poll()
            if returncode not in (0, None):
                raise InfrastructureError(stderr.strip() or f"agy exited with code {returncode}.")
            raise InfrastructureError("agy's stream ended without a result.")
        finally:
            managed.close()

    def _ended(
        self,
        result: dict[str, Any],
        turn: "_Turn",
        config: AgentRunConfig,
        start_time: float,
    ) -> Iterator[AgentEvent]:
        """The events of the ``result`` line: the end of the turn."""

        session_id = _text(result.get("conversation_id")) or turn.session_id
        tokens = turn.tokens if turn.tokens or config.session_id else _total_tokens(result)
        duration_ms = int(_number(result.get("duration_seconds")) * 1000) or int(
            (self._clock() - start_time) * 1000
        )
        spent = {"session_id": session_id, "cost_usd": 0.0, "duration_ms": duration_ms, "token_count": tokens}
        status = _text(result.get("status")) or ""
        response = _text(result.get("response")) or ""
        if status == "SUCCESS":
            if response:
                cleaned, signals = extract_signal_events(response)
                if cleaned:
                    yield AgentEvent("agent.message", payload={"text": cleaned, "phase": "result"})
                if not turn.saw_text:
                    # The response repeats the last message; its signals were
                    # read from that message already, unless there was none.
                    yield from signals
            yield AgentEvent("agent.completed", payload=spent)
            return

        error = _text(result.get("error")) or f"agy ended the turn with status {status or 'unknown'}."
        if _CONVERSATION_NOT_FOUND.search(error):
            raise InfrastructureError(f"agy: conversation not found: {error}")
        if _AUTH_ERROR.search(error):
            raise PreflightError("agy is not signed in. Run `agy login` as the worker user.")
        if _MODEL_ERROR.search(error):
            raise PreflightError(f"agy cannot use this model: {error} Run `foreman worker check-agy`.")
        window_spent, reset = self._spent_window(config.model)
        if window_spent or _QUOTA_ERROR.search(error):
            raise QuotaExhaustedError(
                f"agy usage limit reached: {error}",
                retry_after=reset or reset_said(error, now=self._utc_now()),
                payload=spent,
            )
        yield AgentEvent("agent.error", payload={**spent, "error": error})

    def _spent_window(self, model: str | None) -> tuple[bool, str | None]:
        """Whether a usage window of ``model``'s group is spent, and when it resets (``agy usage``)."""

        usage = self._usage_reader() if self._usage_reader is not None else self.read_usage()
        return spent_window_reset(usage, model)

    def _time_gate(
        self, managed: ManagedProcess, config: AgentRunConfig, start_time: float
    ) -> AgentEvent | None:
        if config.timeout_seconds > 0 and self._clock() - start_time > config.timeout_seconds:
            managed.kill()
            return AgentEvent(
                "agent.killed", payload={"reason": "Run exceeded time limit.", "gate_type": "time"}
            )
        return None

    def _preflight(self) -> None:
        if self._which(self.executable) is None:
            raise PreflightError(
                f"agy preflight failed: executable `{self.executable}` was not found in PATH."
            )

    # Questions to agy that start no turn ------------------------------------

    def _ask(self, *args: str) -> subprocess.CompletedProcess[str]:
        refuse_on_a_copy()
        command = launchable([self.executable, *args], self._which)
        return self._query(
            command,
            capture_output=True,
            text=True,
            timeout=QUERY_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
            env=agent_environment({}),
        )

    def read_usage(self) -> dict[str, Any] | None:
        """``agy usage --json``'s data, or ``None`` when it could not be read."""

        try:
            done = self._ask("usage", "--json")
            data = json.loads(done.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return None
        command = data.get("command") if isinstance(data, dict) else None
        found = command.get("data") if isinstance(command, dict) else None
        return found if isinstance(found, dict) else None

    def available_models(self) -> list[str]:
        """The models this machine's agy serves; raises when it is not signed in."""

        self._preflight()
        try:
            status = self._ask("login", "--status")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PreflightError(f"agy could not say whether it is signed in: {exc}") from exc
        if status.returncode != 0:
            raise PreflightError("agy is not signed in. Run `agy login` as the worker user.")
        try:
            listing = self._ask("models")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PreflightError(f"agy could not list its models: {exc}") from exc
        models = [
            line.split("\t", 1)[0].strip()
            for line in listing.stdout.splitlines()
            if "\t" in line and line.split("\t", 1)[0].strip()
        ]
        if listing.returncode != 0 or not models:
            raise PreflightError("agy returned no models.")
        return models


# What the agent may do -----------------------------------------------------


def _check_enforceable(config: AgentRunConfig) -> None:
    """Refuse a run whose limits agy cannot keep (a role is refused at load as well)."""

    if config.sandbox is not None:
        raise PreflightError(f"{NO_SANDBOX_REASON}.")
    if config.no_tools:
        raise PreflightError(f"{NO_TOOLS_REASON}.")
    if not _permitted(config, SEARCH_TOOL_NAME):
        raise PreflightError(f"{NO_SEARCH_LIMIT_REASON}.")


def _permitted(config: AgentRunConfig, tool: str) -> bool:
    """Whether the role may use ``tool``: on its list if it has one, and not denied."""

    if config.no_tools:
        return False
    if config.allowed_tools and tool not in config.allowed_tools:
        return False
    return tool not in config.disallowed_tools


def run_settings(config: AgentRunConfig) -> dict[str, Any]:
    """agy's settings for this run alone: its mode pinned and the role's tools as rules.

    - The mode is agy's default, in which nothing is approved by itself: what
      the rules below do not allow is refused, since print mode cannot ask.
    - Commands: allowed when the role has Bash and runs with
      ``bypassPermissions``, refused when it does not have Bash, and otherwise
      left to agy's default (asked, so refused).
    - Edits: allowed when the role has every edit tool and runs with
      ``bypassPermissions`` (agy's default asks for some writes, and print
      mode refuses what it asks: a developer's turn ended on one, seen with
      agy 1.5.27); refused without them or in ``plan`` mode. Like a Claude
      Code developer's, an agy step's edits are not kept to the working copy:
      ``allowNonWorkspaceAccess`` is off, and agy still wrote outside it.
    - Reads: a role without Read reads no file.
    - Fetching pages: allowed with WebFetch and ``bypassPermissions``, else refused.
    - A browser and downloads: never; MCP servers: none unless the role sets
      ``strict_mcp_config = false``.
    """

    allow: list[str] = []
    deny: list[str] = ["execute_url(*)", "download_url(*)"]
    bypass = config.permission_mode == "bypassPermissions"
    read_only = config.permission_mode == "plan"

    if not all(_permitted(config, tool) for tool in COMMAND_TOOL_NAMES) or read_only:
        deny.append("command(*)")
    elif bypass:
        allow.append("command(*)")
    if not all(_permitted(config, tool) for tool in EDIT_TOOL_NAMES) or read_only:
        deny.append("write_file(*)")
    elif bypass:
        allow.append("write_file(*)")
    if not _permitted(config, "Read"):
        deny.append("read_file(*)")
    if all(_permitted(config, tool) for tool in FETCH_TOOL_NAMES) and bypass:
        allow.append("read_url(*)")
    else:
        deny.append("read_url(*)")
    if config.extra_flags.get(STRICT_MCP_FLAG, True) is not False:
        deny.append("mcp(*)")
    return {
        "agentMode": "",
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "disableSlashCommands": True,
        "permissions": {"allow": allow, "deny": deny},
    }


def _flag_args(flags: dict[str, Any]) -> list[str]:
    """The role's own agy flags among those it may set; every other flag is left out.

    A role's flags may be another backend's (the shipped developer's
    ``verbose`` is Claude Code's), so a flag agy does not take is not passed,
    and neither is one that would decide what the agent may do.
    """

    args: list[str] = []
    for name, value in flags.items():
        if name not in PASSED_FLAGS:
            continue
        option = "--" + name.replace("_", "-")
        values = value if isinstance(value, list) else [value]
        for item in values:
            if item is None or item is False:
                continue
            args.extend([option] if item is True else [option, str(item)])
    return args


# Usage windows ---------------------------------------------------------------


def spent_window_reset(usage: dict[str, Any] | None, model: str | None) -> tuple[bool, str | None]:
    """Whether a window of the group ``model`` draws on is spent, and when it resets.

    ``agy usage --json`` lists groups of models (Gemini's; Claude and GPT
    models') each with a weekly and a 5-hour window. A group is chosen by the
    model's maker; with no model, any spent window counts. The latest reset of
    the spent windows is the time the model serves again; ``None`` when agy
    gave none (or ``agy usage`` could not be read).
    """

    groups = usage.get("groups") if isinstance(usage, dict) else None
    if not isinstance(groups, list):
        return False, None
    maker = (model or "").split("-", 1)[0].lower()
    resets: list[str] = []
    found_spent = False
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = (_text(group.get("name")) or "").lower()
        if maker and not _group_serves(name, maker):
            continue
        for bucket in group.get("buckets") or ():
            if not isinstance(bucket, dict):
                continue
            remaining = bucket.get("remaining_fraction")
            if isinstance(remaining, (int, float)) and remaining <= 0:
                found_spent = True
                reset = _text(bucket.get("reset_time"))
                if reset:
                    resets.append(reset)
    if not found_spent:
        return False, None
    return True, (max(resets) if resets else None)


def reset_said(error: str, *, now: datetime) -> str | None:
    """The time a quota error names in its words ("Resets in 3h1m0s"), or ``None``.

    For when ``agy usage`` does not show the window as spent: it may lag
    behind the refusal, or not be readable.
    """

    said = _RESETS_IN.search(error)
    if said is None:
        return None
    seconds = sum(
        int(amount) * _UNIT_SECONDS[unit.lower()] for amount, unit in _DURATION_PART.findall(said.group(1))
    )
    return (now + timedelta(seconds=seconds)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _group_serves(group_name: str, maker: str) -> bool:
    if maker == "gemini":
        return group_name.startswith("gemini")
    return maker in group_name or not group_name.startswith("gemini")


# Reading the stream ----------------------------------------------------------

#: Internal to this module: the result line, which ``run`` turns into the end.
_RESULT = "runner.agy_result"


class _Turn:
    """What one turn's stream has said so far, and the events each line adds."""

    def __init__(self, *, working_dir: Path) -> None:
        self.working_dir = working_dir
        self.session_id: str | None = None
        self.tokens = 0
        self.saw_text = False
        self._text: dict[int, list[str]] = {}
        self._commands: set[int] = set()

    def read(self, line: str) -> list[AgentEvent]:
        try:
            event = json.loads(line)
        except ValueError:
            return [AgentEvent("agent.raw_output", payload={"stream": "stdout", "line": line[:RAW_LINE_MAX_CHARS]})]
        if not isinstance(event, dict):
            return []
        kind = event.get("event")
        if kind == "init":
            self.session_id = _text(event.get("conversation_id"))
            return [
                _raw(line),
                *([AgentEvent("agent.session", payload={"session_id": self.session_id})] if self.session_id else []),
            ]
        if kind == "result":
            result = event.get("result")
            return [_raw(line), AgentEvent(_RESULT, payload=result if isinstance(result, dict) else {})]
        if kind != "step_update":
            return [_raw(line)]
        step = event.get("step_update")
        if not isinstance(step, dict):
            return []
        events = self._step(step)
        # A text fragment is progress, not something to keep: the message it
        # belongs to is kept whole when its step ends.
        if not (step.get("step_type") == "agent_response" and step.get("state") == "ACTIVE"):
            events.insert(0, _raw(line))
        return events

    def _step(self, step: dict[str, Any]) -> list[AgentEvent]:
        index = _int(step.get("step_index"))
        state = _text(step.get("state")) or ""
        kind = _text(step.get("step_type")) or ""
        events: list[AgentEvent] = []
        if kind == "agent_response":
            delta = _text(step.get("text_delta"))
            if delta:
                self._text.setdefault(index, []).append(delta)
            if state != "ACTIVE":
                events.extend(self._message(index))
                events.extend(self._usage(step))
            return events
        if kind == "tool":
            return self._tool(index, state, step)
        return events

    def _message(self, index: int) -> list[AgentEvent]:
        text = "".join(self._text.pop(index, []))
        if not text:
            return []
        cleaned, signals = extract_signal_events(text)
        events: list[AgentEvent] = []
        if cleaned:
            self.saw_text = True
            events.append(AgentEvent("agent.message", payload={"text": cleaned, "phase": "assistant"}))
        events.extend(signals)
        return events

    def _usage(self, step: dict[str, Any]) -> list[AgentEvent]:
        usage = step.get("usage")
        if not isinstance(usage, dict):
            return []
        added = _int(usage.get("total_tokens"))
        if added <= 0:
            return []
        # Each step's own usage: summed, they are this run's, also when the
        # conversation is resumed (the result line counts the whole conversation).
        self.tokens += added
        return [AgentEvent("agent.cost_update", payload={"cumulative_usd": 0.0, "cumulative_tokens": self.tokens})]

    def _tool(self, index: int, state: str, step: dict[str, Any]) -> list[AgentEvent]:
        name = _text(step.get("tool_name")) or "unknown"
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
        tool_id = f"step-{index}"
        if name == COMMAND_TOOL and state == "ACTIVE" and index not in self._commands:
            self._commands.add(index)
            return [
                AgentEvent(
                    "agent.command",
                    payload={
                        "command": _text(parameters.get("CommandLine")) or "",
                        "cwd": _text(parameters.get("Cwd")) or str(self.working_dir),
                        "id": tool_id,
                    },
                )
            ]
        if state == "ACTIVE":
            return []
        output = _text(info.get("output")) or ""
        error = info.get("error") if isinstance(info.get("error"), dict) else None
        failed = state != "DONE" or error is not None
        text = (_text(error.get("message")) or "") if error else output
        preview = text[:TOOL_RESULT_PREVIEW_CHARS]
        events = [
            AgentEvent("agent.tool_use", payload={"tool": name, "input": parameters}),
            AgentEvent(
                "agent.tool_result",
                payload={
                    "tool_use_id": tool_id,
                    "is_error": failed,
                    "length": len(text),
                    "preview": preview,
                    "truncated": len(text) > len(preview),
                },
            ),
        ]
        if name == COMMAND_TOOL:
            if index not in self._commands:
                # A command refused before it started never had an ACTIVE line.
                self._commands.add(index)
                events.insert(
                    0,
                    AgentEvent(
                        "agent.command",
                        payload={
                            "command": _text(parameters.get("CommandLine")) or "",
                            "cwd": _text(parameters.get("Cwd")) or str(self.working_dir),
                            "id": tool_id,
                        },
                    ),
                )
            match = _EXIT_CODE.search(output) if not error else None
            exit_code = int(match.group(1)) if match else None
            events.append(
                AgentEvent(
                    "agent.command_result",
                    payload={
                        "id": tool_id,
                        "exit_code": exit_code,
                        "failed": True if error or (exit_code is not None and exit_code != 0) else (
                            None if exit_code is None else False
                        ),
                    },
                )
            )
        elif name in EDIT_TOOLS and not failed:
            path = next((p for key in _PATH_PARAMETERS if (p := _text(parameters.get(key)))), "")
            if path:
                events.append(AgentEvent("agent.file_change", payload={"tool": f"agy.{name}", "path": path}))
        return events


def _raw(line: str) -> AgentEvent:
    return AgentEvent(
        "agent.raw_output",
        payload={"stream": "stdout", "line": line[:RAW_LINE_MAX_CHARS], "truncated": len(line) > RAW_LINE_MAX_CHARS},
    )


def _stderr_events(managed: ManagedProcess) -> Iterator[AgentEvent]:
    for line in managed.stderr_text().splitlines():
        if line.strip():
            yield AgentEvent("agent.raw_output", payload={"stream": "stderr", "line": line[:RAW_LINE_MAX_CHARS]})


def _total_tokens(result: dict[str, Any]) -> int:
    usage = result.get("usage")
    return _int(usage.get("total_tokens")) if isinstance(usage, dict) else 0


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0


def _number(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    return float(value) if isinstance(value, (int, float)) else 0.0

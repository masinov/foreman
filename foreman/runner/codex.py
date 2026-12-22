"""Codex JSON-RPC backend for Foreman."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import time
from typing import Any

from .base import (
    AgentEvent,
    AgentRunConfig,
    AgentRunner,
    InfrastructureError,
    PreflightError,
    QuotaExhaustedError,
)
from .env import agent_environment
from .process import DEFAULT_TICK_SECONDS, ManagedProcess, popen_kwargs
from .signals import extract_signal_events

_WRITE_TOOL_NAMES = {"Write", "Edit", "NotebookEdit"}
DEFAULT_STARTUP_TIMEOUT_SECONDS = 60.0


class CodexRunner(AgentRunner):
    """Execute Codex through the app-server JSON-RPC protocol."""

    def __init__(
        self,
        executable: str = "codex",
        *,
        popen_factory: Any = subprocess.Popen,
        clock: Any = time.monotonic,
        which: Any = shutil.which,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        startup_timeout_seconds: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
    ) -> None:
        self.executable = executable
        self._popen_factory = popen_factory
        self._clock = clock
        self._which = which
        self.tick_seconds = tick_seconds
        self.startup_timeout_seconds = startup_timeout_seconds

    def build_command(self) -> list[str]:
        """Build the Codex app-server command."""

        return [self.executable, "app-server", "--listen", "stdio://"]

    def available_models(self, cwd: Path) -> list[str]:
        """Ask this worker's configured app-server without starting a turn."""
        self._preflight()
        client = None
        try:
            client = _JsonRpcClient(
                self.build_command(), cwd=cwd, popen_factory=self._popen_factory,
                startup_timeout_seconds=self.startup_timeout_seconds,
            )
            auth = client.call("account/read", {"refreshToken": False})
            if auth.get("requiresOpenaiAuth") is not False and not auth.get("account"):
                raise PreflightError("Sign in with codex login as the worker user.")
            cursor = None
            seen = set()
            models = []
            while True:
                page = client.call("model/list", {"cursor": cursor})
                for item in page.get("data") or []:
                    if isinstance(item, dict) and (model := _optional_string(item.get("model"))):
                        models.append(model)
                cursor = page.get("nextCursor")
                if not cursor:
                    break
                if cursor in seen:
                    raise PreflightError("Codex repeated a model list page.")
                seen.add(cursor)
            if not models:
                raise PreflightError("Codex returned no available models.")
            return models
        except PreflightError:
            raise
        except (RuntimeError, InfrastructureError) as exc:
            raise PreflightError("Codex could not read the account or model catalog.") from exc
        finally:
            if client is not None:
                client.close()

    def run(self, config: AgentRunConfig) -> Iterator[AgentEvent]:
        """Run one Codex turn and yield normalized agent events."""

        self._preflight()
        client: _JsonRpcClient | None = None
        start_time = self._clock()
        thread_id: str | None = None
        resets: dict[str, int] = {}
        token_count = 0
        token_baseline = None if config.session_id else 0
        saw_terminal_event = False
        message_buffers: dict[str, list[str]] = {}
        started = False

        try:
            client = _JsonRpcClient(
                self.build_command(),
                cwd=config.working_dir,
                popen_factory=self._popen_factory,
                env=config.env,
                tick_seconds=self.tick_seconds,
                startup_timeout_seconds=self.startup_timeout_seconds,
            )
            thread_method, thread_params = _build_thread_request(config)
            thread_result = client.call(thread_method, thread_params)
            thread = thread_result.get("thread")
            if not isinstance(thread, dict):
                raise InfrastructureError("Codex thread start response did not include thread metadata.")
            check_thread_started(thread_result, config)
            thread_id = _optional_string(thread.get("id"))
            if not thread_id:
                raise InfrastructureError("Codex thread start response did not include a thread id.")

            turn_params = {
                "threadId": thread_id,
                "input": [{"type": "text", "text": config.prompt}],
            }
            effort = _optional_string(
                config.extra_flags.get("effort", config.extra_flags.get("reasoning_effort"))
            )
            if effort:
                turn_params["effort"] = effort
            turn_result = client.call("turn/start", turn_params)
            turn = turn_result.get("turn")
            if not isinstance(turn, dict):
                raise InfrastructureError("Codex turn start response did not include turn metadata.")
            turn_id = _optional_string(turn.get("id"))
            if not turn_id:
                raise InfrastructureError("Codex turn start response did not include a turn id.")

            yield AgentEvent(
                "agent.started",
                payload={
                    "command": shlex.join(client.command),
                    "cwd": str(config.working_dir),
                    "session_id": thread_id,
                },
            )
            started = True
            yield AgentEvent("agent.session", payload={"session_id": thread_id})

            while True:
                message = client.next_message()
                if message is None:
                    # Silent tick: enforce the gates and let the orchestrator
                    # heartbeat its lease even though the agent said nothing.
                    gate_event = self._check_gates(
                        client,
                        config,
                        start_time=start_time,
                    )
                    if gate_event is not None:
                        yield gate_event
                        return
                    yield AgentEvent(
                        "agent.tick",
                        payload={"elapsed_seconds": round(self._clock() - start_time, 1)},
                    )
                    continue
                if not isinstance(message, dict):
                    continue

                # Worker account notifications can contain private account
                # metadata. Keep only the reset times needed for quota pauses.
                method = _optional_string(message.get("method"))
                if method and method.startswith("account/") and "id" not in message:
                    if method == "account/rateLimits/updated":
                        _remember_limits(resets, message.get("params"))
                    continue
                yield AgentEvent(
                    "agent.raw_output",
                    payload={"stream": "rpc", "message": message},
                )

                request_id = message.get("id")
                if method is None:
                    continue

                if request_id is not None:
                    response = _approval_response(method, message.get("params"), config)
                    if response is not None:
                        client.respond(request_id, response)
                    else:
                        client.respond(request_id, {})
                    continue

                params = message.get("params")
                if not isinstance(params, dict):
                    continue
                if params.get("threadId") not in {None, thread_id}:
                    continue

                if method == "item/agentMessage/delta":
                    item_id = _optional_string(params.get("itemId"))
                    delta = _optional_string(params.get("delta"))
                    if item_id and delta:
                        message_buffers.setdefault(item_id, []).append(delta)
                elif method == "thread/tokenUsage/updated":
                    if params.get("turnId") not in (None, turn_id):
                        continue
                    usage = params.get("tokenUsage")
                    if not isinstance(usage, dict) or not isinstance(usage.get("total"), dict):
                        continue
                    total = _coerce_int(usage["total"].get("totalTokens"), default=-1)
                    if total < 0:
                        continue
                    if token_baseline is None:
                        # On resume, total includes earlier turns. The first
                        # update's last counts just this model call. Keep
                        # the offset fixed across tool calls and repeated updates.
                        last = usage.get("last")
                        if not isinstance(last, dict):
                            continue
                        first = _coerce_int(last.get("totalTokens"), default=-1)
                        if not 0 <= first <= total:
                            continue
                        token_baseline = total - first
                    token_count = max(token_count, total - token_baseline)
                    yield AgentEvent(
                        "agent.cost_update",
                        payload={
                            "cumulative_usd": 0.0,
                            "cumulative_tokens": token_count,
                        },
                    )
                elif method in {"item/started", "item/completed"}:
                    item = params.get("item")
                    if isinstance(item, dict):
                        yield from self._parse_item_event(
                            method,
                            item,
                            message_buffers=message_buffers,
                            working_dir=config.working_dir,
                        )
                elif method == "turn/completed":
                    completed_turn = params.get("turn")
                    if not isinstance(completed_turn, dict):
                        raise InfrastructureError("Codex completed turn notification was malformed.")
                    duration_ms = int((self._clock() - start_time) * 1000)
                    status = _optional_string(completed_turn.get("status")) or "completed"
                    if status == "completed":
                        yield AgentEvent(
                            "agent.completed",
                            payload={
                                "session_id": thread_id,
                                "cost_usd": 0.0,
                                "duration_ms": duration_ms,
                                "token_count": token_count,
                            },
                        )
                    else:
                        error_payload = completed_turn.get("error")
                        _check_refusal(error_payload, thread_id, token_count, resets)
                        error_message = _turn_error_message(error_payload)
                        yield AgentEvent(
                            "agent.error",
                            payload={
                                "session_id": thread_id,
                                "cost_usd": 0.0,
                                "duration_ms": duration_ms,
                                "token_count": token_count,
                                "error": error_message,
                            },
                        )
                    saw_terminal_event = True
                    return
                elif method == "error":
                    if params.get("willRetry") is True or params.get("turnId") not in (None, turn_id):
                        continue
                    _check_refusal(params.get("error"), thread_id, token_count, resets)
                    detail = _turn_error_message(params.get("error"))
                    raise InfrastructureError(detail)

                gate_event = self._check_gates(
                    client,
                    config,
                    start_time=start_time,
                )
                if gate_event is not None:
                    yield gate_event
                    return
        except InfrastructureError as exc:
            if started:
                raise
            raise PreflightError(f"Codex preflight failed: {exc}") from exc
        except RuntimeError as exc:
            if started:
                raise InfrastructureError(str(exc)) from exc
            if config.session_id and "thread/resume" in str(exc) and any(
                phrase in str(exc).lower() for phrase in ("not found", "no rollout found", "unknown thread")
            ):
                # Let the shared retry policy restore the full prompt in a new session.
                raise InfrastructureError("Codex thread was not found.") from exc
            raise PreflightError(f"Codex preflight failed: {exc}") from exc
        finally:
            if client is not None:
                client.close()

        if not saw_terminal_event:
            raise InfrastructureError("Codex turn ended without a terminal result notification.")

    def _preflight(self) -> None:
        if self._which(self.executable) is None:
            raise PreflightError(
                f"Codex preflight failed: executable `{self.executable}` was not found in PATH."
            )

    def _parse_item_event(
        self,
        method: str,
        item: dict[str, Any],
        *,
        message_buffers: dict[str, list[str]],
        working_dir: Path,
    ) -> tuple[AgentEvent, ...]:
        item_type = _optional_string(item.get("type")) or "unknown"
        item_id = _optional_string(item.get("id")) or ""

        if item_type == "agentMessage" and method == "item/completed":
            text = _optional_string(item.get("text"))
            if not text and item_id:
                text = "".join(message_buffers.pop(item_id, []))
            elif item_id:
                message_buffers.pop(item_id, None)
            if not text:
                return ()
            cleaned_text, signal_events = extract_signal_events(text)
            events: list[AgentEvent] = []
            if cleaned_text:
                payload = {"text": cleaned_text}
                phase = _optional_string(item.get("phase"))
                if phase:
                    payload["phase"] = phase
                events.append(AgentEvent("agent.message", payload=payload))
            events.extend(signal_events)
            return tuple(events)

        if item_type == "commandExecution" and method == "item/started":
            payload = {
                "command": _optional_string(item.get("command")) or "",
                "cwd": _optional_string(item.get("cwd")) or str(working_dir),
            }
            if item_id:
                # Its completion, later in the stream, carries its exit (FOR-F59).
                payload["id"] = item_id
            return (AgentEvent("agent.command", payload=payload),)

        if item_type == "commandExecution" and method == "item/completed" and item_id:
            # The item as it ended stays as a tool use; its exit is recorded
            # on its own, as Claude Code's is (FOR-F59).
            return (
                _command_result_event(item_id, item),
                AgentEvent("agent.tool_use", payload={"tool": item_type, "input": item}),
            )

        if item_type == "fileChange" and method == "item/completed":
            changes = item.get("changes")
            if not isinstance(changes, list):
                return ()
            events = []
            for change in changes:
                if not isinstance(change, dict):
                    continue
                path = _optional_string(change.get("path"))
                if not path:
                    continue
                events.append(
                    AgentEvent(
                        "agent.file_change",
                        payload={
                            "tool": "codex.fileChange",
                            "path": path,
                        },
                    )
                )
            return tuple(events)

        if method == "item/completed":
            return (
                AgentEvent(
                    "agent.tool_use",
                    payload={"tool": item_type, "input": item},
                ),
            )
        return ()

    def _check_gates(
        self,
        client: "_JsonRpcClient",
        config: AgentRunConfig,
        *,
        start_time: float,
    ) -> AgentEvent | None:
        elapsed_seconds = self._clock() - start_time
        if config.timeout_seconds > 0 and elapsed_seconds > config.timeout_seconds:
            client.kill()
            return AgentEvent(
                "agent.killed",
                payload={
                    "reason": "Run exceeded time limit.",
                    "gate_type": "time",
                },
            )
        return None


class _JsonRpcClient:
    """Minimal JSON-RPC client for the Codex app server."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Path,
        popen_factory: Any,
        env: dict[str, str] | None = None,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        startup_timeout_seconds: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
    ) -> None:
        self.command = list(command)
        try:
            self.proc = popen_factory(
                self.command,
                **popen_kwargs(cwd=cwd, env=agent_environment(env, working_dir=cwd), inherit_env=False),
            )
        except OSError as exc:
            raise InfrastructureError(f"Failed to launch Codex app server: {exc}") from exc
        self.managed = ManagedProcess(self.proc, name="codex", tick_seconds=tick_seconds)
        self.startup_timeout_seconds = startup_timeout_seconds
        self._next_id = 1
        self._pending_messages: deque[dict[str, Any]] = deque()
        try:
            self.call("initialize", {"clientInfo": {"name": "foreman", "version": "0.1.0"}})
        except Exception:
            self.close()
            raise

    def call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Send one request and wait for its response, bounded by a wall clock."""

        request_id = self._next_id
        self._next_id += 1
        self._write_json(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        )
        budget = self.startup_timeout_seconds if timeout_seconds is None else timeout_seconds
        deadline = time.monotonic() + budget
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.kill()
                raise InfrastructureError(
                    f"Codex app server did not answer {method} within {budget:.0f}s."
                )
            message = self._read_message(timeout=min(remaining, self.managed.tick_seconds))
            if message is None:
                continue
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise RuntimeError(f"Codex RPC error for {method}: {message['error']}")
                result = message.get("result")
                if isinstance(result, dict):
                    return result
                return {}
            self._pending_messages.append(message)

    def respond(self, request_id: Any, result: dict[str, Any]) -> None:
        self._write_json(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": result,
            }
        )

    def next_message(self) -> dict[str, Any] | None:
        """Return the next server message, or ``None`` after one silent tick."""

        if self._pending_messages:
            return self._pending_messages.popleft()
        return self._read_message(timeout=self.managed.tick_seconds)

    def kill(self) -> None:
        self.managed.kill()

    def close(self) -> None:
        if self.managed.is_running():
            self.managed.terminate(grace_seconds=1.0)
            return
        self.managed.close()

    def _write_json(self, payload: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise InfrastructureError(f"Codex app server stdin is closed: {exc}") from exc

    def _read_message(self, *, timeout: float) -> dict[str, Any] | None:
        while True:
            line = self.managed.readline(timeout=timeout)
            if line is None:
                return None
            if line == "":
                stderr = self.managed.stderr_text()
                returncode = self.managed.poll()
                if returncode not in {None, 0}:
                    detail = stderr or f"Codex app server exited with code {returncode}."
                    raise InfrastructureError(detail)
                raise InfrastructureError("Codex app server closed unexpectedly.")
            stripped = line.strip()
            if not stripped:
                continue
            try:
                message = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise InfrastructureError(f"Codex app server emitted invalid JSON: {stripped}") from exc
            if isinstance(message, dict):
                return message
            raise InfrastructureError("Codex app server emitted a non-object JSON-RPC message.")


def commands_refused(config: AgentRunConfig) -> bool:
    """Whether the role may run no command at all (``run_scope = "none"``, or no tools).

    Such a role has the shell switched off. A role that is merely not given
    Bash (a reviewer limited to Read, Grep and Glob) keeps it: Codex has no
    file-reading tool and reads through the shell, so it runs read-only and
    asks about everything else (``commands_limited``).
    """

    return config.no_tools or "Bash" in config.disallowed_tools


def commands_limited(config: AgentRunConfig) -> bool:
    """Whether the role may not run commands of its own choosing (no Bash on its list)."""

    return not _tool_permitted(config, "Bash")


def _approval_and_sandbox(config: AgentRunConfig) -> tuple[str, str]:
    """The approval policy and sandbox mode a thread is started with.

    A step that runs no command asks about each one (``untrusted``) in a
    read-only sandbox, and Foreman declines what it is asked. A sandboxed step
    (``run_scope = "sandbox"``) runs in Codex's ``workspace-write`` sandbox
    and is never asked to leave it (``never``); a command that needs to fails.
    Neither can be loosened by a role's flags.
    """

    if commands_limited(config):
        return "untrusted", "read-only"
    if config.sandbox is not None:
        return "never", "workspace-write"
    return (
        _optional_string(config.extra_flags.get("approval_policy")) or "on-request",
        _optional_string(config.extra_flags.get("sandbox")) or _sandbox_mode_for(config),
    )


def _thread_config(config: AgentRunConfig) -> dict[str, Any] | None:
    """Codex configuration overrides for a thread; the network is off where Foreman limits it."""

    if config.sandbox is None and not commands_limited(config):
        return None
    # No network, and no writes to the host's /tmp or $TMPDIR (shared with
    # every other process of the user) besides the working copy.
    overrides: dict[str, Any] = {
        "sandbox_workspace_write": {
            "network_access": False,
            "exclude_slash_tmp": True,
            "exclude_tmpdir_env_var": True,
        }
    }
    if commands_refused(config):
        # No command tool at all, besides the approval policy that declines.
        overrides["features"] = {"shell_tool": False, "unified_exec": False}
    return overrides


def check_thread_started(thread_result: dict[str, Any], config: AgentRunConfig) -> None:
    """Fail the run when Codex did not start the thread in the sandbox Foreman asked for.

    The app server answers a thread request with the policy it applies; a
    step limited to a sandbox must never run under another one.
    """

    if config.sandbox is None and not commands_limited(config):
        return
    approval, mode = _approval_and_sandbox(config)
    applied = thread_result.get("sandbox")
    kind = applied.get("type") if isinstance(applied, dict) else None
    wanted_kind = {"read-only": "readOnly", "workspace-write": "workspaceWrite"}[mode]
    network = applied.get("networkAccess") if isinstance(applied, dict) else None
    tmp_open = isinstance(applied, dict) and kind == "workspaceWrite" and (
        applied.get("excludeSlashTmp") is False or applied.get("excludeTmpdirEnvVar") is False
    )
    if (
        kind != wanted_kind
        or network not in (False, "restricted")
        or tmp_open
        or thread_result.get("approvalPolicy") != approval
    ):
        raise InfrastructureError(
            "Codex did not start the thread in the sandbox Foreman asked for "
            f"({mode}, no network, approvals {approval}): it reports "
            f"sandbox {applied!r}, approvals {thread_result.get('approvalPolicy')!r}. "
            "The step was not run."
        )


def _build_thread_request(config: AgentRunConfig) -> tuple[str, dict[str, Any]]:
    approval_policy, sandbox = _approval_and_sandbox(config)
    params: dict[str, Any] = {
        "cwd": str(config.working_dir),
        "approvalPolicy": approval_policy,
        "sandbox": sandbox,
    }
    thread_config = _thread_config(config)
    if thread_config is not None:
        params["config"] = thread_config
    if config.model:
        params["model"] = config.model
    developer_instructions = _optional_string(config.extra_flags.get("developer_instructions"))
    if developer_instructions:
        params["developerInstructions"] = developer_instructions
    personality = _optional_string(config.extra_flags.get("personality"))
    if personality:
        params["personality"] = personality
    model_provider = _optional_string(config.extra_flags.get("model_provider"))
    if model_provider:
        params["modelProvider"] = model_provider
    service_tier = _optional_string(config.extra_flags.get("service_tier"))
    if service_tier:
        params["serviceTier"] = service_tier
    if config.session_id:
        params["threadId"] = config.session_id
        return ("thread/resume", params)
    return ("thread/start", params)


def _sandbox_mode_for(config: AgentRunConfig) -> str:
    if config.permission_mode == "bypassPermissions":
        return "workspace-write"
    return "read-only"


def _tool_permitted(config: AgentRunConfig, tool: str) -> bool:
    """Whether the role may use ``tool``: on its allowlist if it has one, and not denied."""

    if config.no_tools:
        return False
    if config.allowed_tools and tool not in config.allowed_tools:
        return False
    return tool not in config.disallowed_tools


def _approval_response(
    method: str,
    params: Any,
    config: AgentRunConfig,
) -> dict[str, Any] | None:
    if not isinstance(params, dict):
        return None

    # A sandboxed step is never allowed out of its sandbox; whatever Codex asks
    # (it should not ask under ``never``) is declined.
    sandboxed = config.sandbox is not None

    if method == "item/commandExecution/requestApproval":
        allowed = _tool_permitted(config, "Bash") and not sandboxed
        available_decisions = params.get("availableDecisions")
        cancel_decision = "cancel"
        if isinstance(available_decisions, list) and "decline" in available_decisions:
            cancel_decision = "decline"
        return {"decision": "accept" if allowed else cancel_decision}

    if method == "item/fileChange/requestApproval":
        allowed = (
            all(_tool_permitted(config, tool) for tool in _WRITE_TOOL_NAMES) and not sandboxed
        )
        available_decisions = params.get("availableDecisions")
        cancel_decision = "cancel"
        if isinstance(available_decisions, list) and "decline" in available_decisions:
            cancel_decision = "decline"
        return {"decision": "accept" if allowed else cancel_decision}

    if method == "item/permissions/requestApproval":
        allowed = (
            config.permission_mode == "bypassPermissions"
            and not sandboxed
            and not commands_limited(config)
        )
        permissions = params.get("permissions")
        if not isinstance(permissions, dict):
            permissions = {}
        return {
            "permissions": permissions if allowed else {},
            "scope": "turn",
        }

    return None


def _remember_limits(resets: dict[str, int], params: Any) -> None:
    limits = params.get("rateLimits") if isinstance(params, dict) else None
    if not isinstance(limits, dict):
        return
    for name in ("primary", "secondary"):
        window = limits.get(name)
        if isinstance(window, dict):
            resets.pop(name, None)
            used, reset = window.get("usedPercent"), window.get("resetsAt")
            if isinstance(used, int) and used >= 100 and isinstance(reset, int):
                resets[name] = reset


def _check_refusal(error: Any, thread_id: str, tokens: int, resets: dict[str, int]) -> None:
    """Only structured backend refusals can pause a usage window."""
    if not isinstance(error, dict):
        return
    code = error.get("codexErrorInfo")
    if code in ("usageLimitExceeded", "apiKeySpendLimitExceeded", "projectSpendLimitExceeded",
                "organizationSpendLimitExceeded"):
        retry_after = None
        reset = max(resets.values(), default=0)
        if code == "usageLimitExceeded" and time.time() < reset < 253402300800:
            retry_after = datetime.fromtimestamp(reset, timezone.utc).isoformat()
        raise QuotaExhaustedError(
            "Codex usage limit reached. Check the worker account before resuming.",
            retry_after=retry_after,
            payload={"session_id": thread_id, "token_count": tokens, "cost_usd": 0.0},
        )
    if code == "unauthorized":
        raise PreflightError("Codex sign-in failed. Run codex login as the worker user.")
    if code == "modelNotFound":
        raise PreflightError("Codex cannot use this model. Run foreman worker check-codex on the worker.")


def _turn_error_message(error_payload: Any) -> str:
    if isinstance(error_payload, dict):
        message = _optional_string(error_payload.get("message"))
        detail = _optional_string(error_payload.get("additionalDetails"))
        if message and detail:
            return f"{message}\n{detail}"
        if message:
            return message
        if detail:
            return detail
    if isinstance(error_payload, str):
        return error_payload
    return "Codex turn failed."


def _optional_string(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    return None


def _coerce_int(value: Any, *, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return default
    return default


def _command_result_event(item_id: str, item: dict[str, Any]) -> AgentEvent:
    """The ``agent.command_result`` of a finished ``commandExecution`` item.

    ``exitCode`` is the command's exit status (None when it has none: it was
    declined, or did not run to its end); ``status`` is ``completed``,
    ``failed`` or ``declined``. A command failed when it ended with another
    status than 0 or was not completed; with neither known, it is not said.
    """

    raw_code = item.get("exitCode")
    exit_code = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else None
    status = _optional_string(item.get("status"))
    if exit_code is not None:
        failed: bool | None = exit_code != 0 or status in ("failed", "declined")
    elif status in ("failed", "declined"):
        failed = True
    else:
        failed = None
    return AgentEvent(
        "agent.command_result",
        payload={"id": item_id, "exit_code": exit_code, "failed": failed},
    )

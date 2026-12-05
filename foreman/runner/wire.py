"""What a step and its end look like on the way to a worker and back (ADR-0047 section 4).

The server sends a worker what it would have started the harness with
itself (``AgentRunConfig``), as JSON. The worker runs one attempt and says
how it ended: it finished, or it failed in one of the ways a harness fails
(``InfrastructureError`` and its kinds). The server raises the same failure
again where the harness would have raised it, so the retries, the quota
pause and the run's records are decided in one place, on the server.
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from typing import Any

from ..domain.sandbox import SandboxPolicy
from .base import (
    AgentRunConfig,
    InfrastructureError,
    NoTurnError,
    PreflightError,
    QuotaExhaustedError,
)

_SANDBOX_PATHS = ("deny_roots", "read_paths")


def _sandbox_to_wire(policy: SandboxPolicy | None) -> dict[str, Any] | None:
    if policy is None:
        return None
    data: dict[str, Any] = {}
    for item in fields(policy):
        value = getattr(policy, item.name)
        if isinstance(value, Path):
            value = str(value)
        elif isinstance(value, tuple):
            value = [str(entry) if isinstance(entry, Path) else entry for entry in value]
        data[item.name] = value
    return data


def _sandbox_from_wire(data: dict[str, Any] | None) -> SandboxPolicy | None:
    if data is None:
        return None
    known = {item.name for item in fields(SandboxPolicy)}
    values: dict[str, Any] = {}
    for name, value in data.items():
        if name not in known:
            continue
        if name in _SANDBOX_PATHS:
            value = tuple(Path(entry) for entry in value or ())
        elif name == "temp_dir":
            value = Path(value) if value else None
        elif isinstance(value, list):
            value = tuple(value)
        values[name] = value
    return SandboxPolicy(**values)


def config_to_wire(config: AgentRunConfig) -> dict[str, Any]:
    """An ``AgentRunConfig`` as JSON."""

    return {
        "backend": config.backend,
        "model": config.model,
        "prompt": config.prompt,
        "working_dir": str(config.working_dir),
        "session_id": config.session_id,
        "permission_mode": config.permission_mode,
        "disallowed_tools": list(config.disallowed_tools),
        "allowed_tools": list(config.allowed_tools),
        "no_tools": config.no_tools,
        "extra_flags": dict(config.extra_flags),
        "env": dict(config.env),
        "timeout_seconds": config.timeout_seconds,
        "max_cost_usd": config.max_cost_usd,
        "session_cost_baseline_usd": config.session_cost_baseline_usd,
        "sandbox": _sandbox_to_wire(config.sandbox),
        "sandbox_optional": config.sandbox_optional,
        "fallback_prompt": config.fallback_prompt,
    }


def config_from_wire(data: dict[str, Any]) -> AgentRunConfig:
    """The ``AgentRunConfig`` a worker starts its harness with."""

    return AgentRunConfig(
        backend=str(data["backend"]),
        model=data.get("model"),
        prompt=str(data.get("prompt") or ""),
        working_dir=Path(str(data["working_dir"])),
        session_id=data.get("session_id"),
        permission_mode=str(data.get("permission_mode") or ""),
        disallowed_tools=tuple(data.get("disallowed_tools") or ()),
        allowed_tools=tuple(data.get("allowed_tools") or ()),
        no_tools=bool(data.get("no_tools")),
        extra_flags=dict(data.get("extra_flags") or {}),
        env={str(key): str(value) for key, value in (data.get("env") or {}).items()},
        timeout_seconds=int(data.get("timeout_seconds") or 0),
        max_cost_usd=float(data.get("max_cost_usd") or 0.0),
        session_cost_baseline_usd=float(data.get("session_cost_baseline_usd") or 0.0),
        sandbox=_sandbox_from_wire(data.get("sandbox")),
        sandbox_optional=bool(data.get("sandbox_optional")),
        fallback_prompt=data.get("fallback_prompt"),
    )


COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"


def completed() -> dict[str, Any]:
    return {"outcome": COMPLETED}


def cancelled(detail: str = "") -> dict[str, Any]:
    """The step was stopped; ``detail`` says by whom when it was not the server."""

    return {"outcome": CANCELLED, "detail": detail} if detail else {"outcome": CANCELLED}


def failure_to_wire(exc: BaseException) -> dict[str, Any]:
    """How an attempt failed, for the server to raise again."""

    if isinstance(exc, QuotaExhaustedError):
        kind = "quota"
    elif isinstance(exc, PreflightError):
        kind = "preflight"
    elif isinstance(exc, NoTurnError):
        kind = "no_turn"
    elif isinstance(exc, InfrastructureError):
        kind = "infrastructure"
    else:
        # Not a failure a harness names: the worker's own. The server treats
        # it as the transport failing, which is what it is from there.
        kind = "infrastructure"
    failure: dict[str, Any] = {"kind": kind, "message": str(exc) or type(exc).__name__}
    if isinstance(exc, QuotaExhaustedError):
        failure["retry_after"] = exc.retry_after
        failure["payload"] = dict(exc.payload)
    return {"outcome": FAILED, "failure": failure}


def raise_failure(result: dict[str, Any]) -> None:
    """Raise the failure a worker reported; nothing for a step that completed."""

    if result.get("outcome") != FAILED:
        return
    failure = result.get("failure") or {}
    message = str(failure.get("message") or "The worker reported a failure it did not describe.")
    kind = failure.get("kind")
    if kind == "quota":
        raise QuotaExhaustedError(
            message,
            retry_after=failure.get("retry_after"),
            payload=failure.get("payload") if isinstance(failure.get("payload"), dict) else None,
        )
    if kind == "preflight":
        raise PreflightError(message)
    if kind == "no_turn":
        raise NoTurnError(message)
    raise InfrastructureError(message)

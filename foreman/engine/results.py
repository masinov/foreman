"""What the engine hands back: step results, run results, gate results."""

from __future__ import annotations

from ..domain.gate_version import GateVersion

from dataclasses import dataclass, field
from typing import Any, Protocol

from ..domain.models import Project, Task, TokenUsage, utc_now_text
from ..definitions.roles import RoleDefinition
from .errors import QuotaPauseError


#: The stop reason of a pass that starts nothing because a stored role or workflow cannot be used.
UNUSABLE_DEFINITIONS = "unusable_definitions"

#: The stop reason of a pass that starts nothing because the project spent its day's limit.
DAY_LIMIT = "day_limit"


@dataclass(slots=True)
class AgentEventRecord:
    """One structured event returned from an agent executor."""

    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=utc_now_text)


@dataclass(slots=True)
class AgentExecutionResult:
    """Normalized output from one agent workflow step."""

    outcome: str
    detail: str = ""
    status: str = "completed"
    session_id: str | None = None
    cost_usd: float = 0.0
    #: The backend's running total for the session when the step ended, when
    #: the backend carries cost across a resumed session; ``cost_usd`` is
    #: this step's own share of it.
    session_cost_usd: float | None = None
    token_count: int = 0
    token_usage: TokenUsage | None = None
    duration_ms: int | None = None
    model: str | None = None
    events: tuple[AgentEventRecord, ...] = ()
    events_streamed: bool = False
    retry_count: int = 0
    #: ``quota`` | ``preflight`` | ``infrastructure`` | ``agent`` when the run failed.
    failure_type: str | None = None
    #: ISO 8601 UTC time after which a quota failure may be retried.
    retry_after: str | None = None
    #: The record the role declared and returned, ``{"kind", "fields"}`` (ADR-0042).
    record: dict[str, Any] | None = None


@dataclass(slots=True)
class ProjectRunResult:
    """Summary of one orchestrator invocation."""

    project_id: str
    executed_task_ids: tuple[str, ...]
    blocked_task_ids: tuple[str, ...]
    #: Why the pass ended; ``UNUSABLE_DEFINITIONS`` when stored roles or
    #: workflows keep the project from running (``detail`` names them), and
    #: ``DAY_LIMIT`` when it spent what it may in a day (``detail`` says it).
    stop_reason: str
    #: Set with ``stop_reason="quota_exhausted"``: when the backend said it will serve again.
    retry_after: str | None = None
    detail: str | None = None
    #: Set with ``stop_reason="quota_exhausted"``: the backend whose usage window is spent.
    backend: str | None = None


@dataclass(slots=True)
class HumanGateResumeResult:
    """Summary of one human-gate decision and any resumed execution."""

    task: Task
    decision: str
    paused_step: str
    next_step: str
    deferred: bool
    carried_output: str | None = None
    note: str | None = None
    version: GateVersion = GateVersion()
    version_named: bool = False


class AgentExecutor(Protocol):
    """Execution protocol for workflow agent steps."""

    def execute(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        prompt: str,
        session_id: str | None,
        carried_output: str | None,
    ) -> AgentExecutionResult:
        """Execute one agent step and return normalized results."""


def quota_run_result(
    project: Project,
    exc: QuotaPauseError,
    executed_task_ids: list[str],
    blocked_task_ids: list[str],
) -> ProjectRunResult:
    """Summarize a pass that stopped because the backend quota ran out."""

    executed_task_ids.append(exc.task_id)
    return ProjectRunResult(
        project_id=project.id,
        executed_task_ids=tuple(executed_task_ids),
        blocked_task_ids=tuple(blocked_task_ids),
        stop_reason="quota_exhausted",
        retry_after=exc.retry_after,
        detail=exc.detail,
        backend=exc.backend,
    )

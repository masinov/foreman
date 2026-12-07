"""Validated project settings and the ceilings derived from them."""

from __future__ import annotations

from dataclasses import dataclass

from ..domain.models import Project
from ..domain.settings import ProjectSettings, SettingsError, settings_of
from .errors import OrchestratorError


def resolve_project_settings(project: Project) -> ProjectSettings:
    """Validate a project's raw settings blob, or fail fast with a clear error.

    An unattended engine must not run a misconfigured project on silent
    defaults; invalid settings stop the run before any task is touched.
    """

    try:
        return settings_of(project)
    except SettingsError as exc:
        raise OrchestratorError(
            f"Project {project.id!r} has invalid settings: {exc}"
        ) from exc


def run_cost_ceiling(project: Project, role_max_cost_usd: float) -> float:
    """Return the cost ceiling for one agent run; 0 means no ceiling.

    The role sets a ceiling and the project's ``runner_max_cost_usd`` may
    lower it. Neither can raise the other.
    """

    ceilings = [
        value
        for value in (
            max(float(role_max_cost_usd or 0.0), 0.0),
            resolve_project_settings(project).runner_max_cost_usd,
        )
        if value > 0
    ]
    return min(ceilings) if ceilings else 0.0


#: Where a step's time limit came from (FOR-223).
LIMIT_FROM_PROJECT = "project"  # the project's time_limit_per_run_minutes, above zero
LIMIT_FROM_ROLE = "role"  # the role's timeout_minutes; the project's setting is 0
LIMIT_OFF_BY_PROJECT = "project_off"  # the project set time_limit_per_run_minutes=off
LIMIT_NONE_SET = "none_set"  # neither the project nor the role sets one


@dataclass(frozen=True)
class StepTimeLimit:
    """The time limit in force for one agent step, and where it came from.

    ``seconds`` is 0 when there is no limit.
    """

    seconds: int
    source: str

    @property
    def minutes(self) -> int:
        return self.seconds // 60

    def describe(self) -> str:
        """In words, as ``foreman config`` shows it: ``60 minutes (the role's timeout_minutes)``."""

        if self.source == LIMIT_FROM_PROJECT:
            return f"{time_limit_words(self.seconds)} (the project's time_limit_per_run_minutes)"
        if self.source == LIMIT_FROM_ROLE:
            return f"{time_limit_words(self.seconds)} (the role's timeout_minutes)"
        if self.source == LIMIT_OFF_BY_PROJECT:
            return "no limit (the project's time_limit_per_run_minutes=off)"
        return "no limit (neither the project nor the role sets one)"

    def event_payload(self) -> dict[str, object]:
        """The fields a step's ``workflow.step_started`` event carries."""

        return {"time_limit_seconds": self.seconds, "time_limit_source": self.source}


def step_time_limit(
    project: Project,
    *,
    role_timeout_minutes: int | None = None,
) -> StepTimeLimit:
    """The time limit of an agent step of this project, by its role's ``timeout_minutes``.

    The project's ``time_limit_per_run_minutes`` when it is above zero; else,
    when it is ``off``, no limit at all; else the role's ``timeout_minutes``
    when that is above zero; else no limit.
    """

    settings = resolve_project_settings(project)
    if settings.time_limit_per_run_off:
        return StepTimeLimit(0, LIMIT_OFF_BY_PROJECT)
    if settings.time_limit_per_run_minutes > 0:
        return StepTimeLimit(settings.time_limit_per_run_minutes * 60, LIMIT_FROM_PROJECT)
    if role_timeout_minutes is not None and role_timeout_minutes > 0:
        return StepTimeLimit(role_timeout_minutes * 60, LIMIT_FROM_ROLE)
    return StepTimeLimit(0, LIMIT_NONE_SET)


def project_timeout_seconds(
    project: Project,
    *,
    role_timeout_minutes: int | None = None,
) -> int:
    """The seconds of :func:`step_time_limit`; 0 is no limit."""

    return step_time_limit(project, role_timeout_minutes=role_timeout_minutes).seconds


def time_limit_words(seconds: int) -> str:
    """A step's time limit as a prompt says it: ``10 minutes``, or ``none set``."""

    if seconds <= 0:
        return "none set"
    minutes = max(1, round(seconds / 60))
    return f"{minutes} minute" + ("" if minutes == 1 else "s")


def active_run_recovery_timeout_seconds(project: Project) -> int:
    """Return the stale-run ownership window used for crash recovery."""

    setting = resolve_project_settings(project).active_run_recovery_timeout_minutes
    if setting > 0:
        return setting * 60

    project_timeout = project_timeout_seconds(project)
    default_timeout = 5 * 60
    if project_timeout <= 0:
        return default_timeout
    return min(project_timeout, default_timeout)

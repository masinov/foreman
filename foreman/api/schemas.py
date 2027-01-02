"""The request bodies the API accepts, as types.

A route that names one of these gets a validated object, and a body with a
field of the wrong type is refused with a sentence naming the field. The
routes used to coerce with ``str(...)``, which turned ``null`` into the text
``"None"`` and a number into a title.

Fields that are required by the service (a title, a repository path) default
to empty here on purpose: the service owns the rule and its message, and
these models own only the types. Unknown fields are ignored, as before.

Settings, task-field and role updates stay free-form dicts: their keys are
open-ended and the service validates them one by one.
"""

from __future__ import annotations

from typing import Any, TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..mutations import THE_FILER
from ..services.errors import InvalidRequestError
from .context import read_json_body

_M = TypeVar("_M", bound=BaseModel)


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class ProjectCreate(_Body):
    name: str = ""
    repo_path: str = ""
    workflow_id: str = "development"


class SprintMove(_Body):
    direction: str = ""


class TaskOrderMove(_Body):
    #: One place ``up`` (sooner) or ``down`` (later).
    direction: str = ""


class SprintCreate(_Body):
    title: str = ""
    goal: str | None = None
    initial_tasks: list[dict[str, Any]] | None = None
    #: The workflow the sprint runs through, if not the project's ``sprint_workflow`` (ADR-0053).
    workflow: str | None = None


class TaskCreate(_Body):
    title: str = ""
    task_type: str = "feature"
    acceptance_criteria: str | None = None
    description: str | None = None
    #: Documents the task rests on: each `path`, `path#heading` or `{path, heading}`.
    rests_on: list[Any] | None = None
    #: Labels the project names (its `labels` setting).
    labels: list[str] | None = None
    depends_on: list[str] | None = None
    #: The responsible person, by id or login; null names nobody (the
    #: project's owners). Left out, it is the person filing.
    responsible: str | None = None


class RequestedBy(_Body):
    """Who asked, for actions that are recorded against a person."""

    requested_by: str | None = None


class EngineCommandBody(RequestedBy):
    command: str = ""
    #: The backend whose usage window a ``retry`` lifts; none lifts every one.
    backend: str | None = None


class MandateGive(_Body):
    """The manager is put in charge: of what, in which sprints, until when, at what cost a day."""

    goal: str = ""
    sprint_ids: list[str] = []
    #: A time, or ``finished``: until the work of those sprints is.
    until: str = ""
    daily_limit_usd: float | None = None


class MandateChange(_Body):
    """What of a running mandate changes: only the fields sent."""

    goal: str | None = None
    sprint_ids: list[str] | None = None
    until: str | None = None
    daily_limit_usd: float | None = None


class MandateEnd(_Body):
    reason: str | None = None


class CiAside(_Body):
    """A failure of CI put aside: up to ``commit``, the last one the person saw."""

    commit: str | None = None
    reason: str | None = None


class HoldPause(RequestedBy):
    """A Pause: ``finish_step`` lets the running step end, ``now`` cuts it (Stop)."""

    mode: str | None = None


class HoldBlock(RequestedBy):
    """A Block of a sprint or the workspace, with the reason (required)."""

    reason: str = ""


class AgentStart(RequestedBy):
    task_id: str | None = None


class BacklogFile(_Body):
    """A task a person files into the backlog (ADR-0021)."""

    title: str = ""
    task_type: str = "feature"
    description: str | None = None
    acceptance_criteria: str | None = None
    rests_on: list[Any] | None = None
    labels: list[str] | None = None
    #: The workflow the task is to run through (ADR-0053 decision 1): one the
    #: project can use. Left out, the project's rules or workflow choose.
    workflow: str | None = None
    priority: int = 0
    #: File it already accepted: the person filing it is the one deciding.
    accept: bool = False
    requested_by: str | None = None
    #: As ``TaskCreate.responsible``.
    responsible: str | None = None


class TaskDecline(_Body):
    reason: str | None = None
    requested_by: str | None = None


class FindingReport(RequestedBy):
    """A finding a person reports (ADR-0045 section 2)."""

    title: str = ""
    severity: str = ""
    detail: str | None = None
    evidence: str | None = None
    path: str | None = None
    #: The task, run and commit it was found at, where there are any.
    task: str | None = None
    run_id: str | None = None
    commit: str | None = None
    #: The escape log (section 5): the task that let it in (a task key or id of
    #: the project), the earliest check that missed it, the check to add.
    introduced_by: str | None = None
    missed_by: str | None = None
    missing_check: str | None = None


class NoteAdd(RequestedBy):
    """A note a person writes (ADR-0053 decision 7): kept from the start."""

    text: str = ""
    #: ``project`` (the default), ``worker:<name>``, ``resource:<name>`` or ``backend:<name>``.
    about: str | None = None
    #: The date (``2026-12-31``) or time it ends.
    until: str | None = None
    #: Other projects a note about a worker, a resource or a backend is kept for.
    kept_for: list[str] = []
    #: Keep for every project on the server (administrator).
    kept_for_all: bool = False


class NoteKeep(RequestedBy):
    """A person keeps a note, optionally for named other projects or for all (ADR-0053 decision 7)."""

    #: Other projects a note about a worker, a resource or a backend is kept for.
    kept_for: list[str] = []
    #: Keep for every project on the server (administrator).
    kept_for_all: bool = False


class NoteDiscard(RequestedBy):
    """A person discards a note, with a reason (ADR-0053 decision 7)."""

    reason: str = ""


class NoteFix(RequestedBy):
    """A person turns a note into a finding and ties the note to it (ADR-0053 decision 7)."""

    severity: str = "S3"
    title: str | None = None


class FindingCollect(RequestedBy):
    """A task whose review findings a person retries collecting (ADR-0045 section 2)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    task: str


class FindingAccept(RequestedBy):
    """Findings to accept into one new fix task (ADR-0045 section 3, rule 1).

    There is no field for an existing task, and a body that names one, or
    any field this does not know, is refused rather than ignored: accepting
    into a new task what was meant for an existing one would be a decision
    the person did not take.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    findings: list[str] = []
    title: str | None = None
    labels: list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_existing_task(cls, data: Any) -> Any:
        if isinstance(data, dict) and "task" in data:
            raise ValueError(
                "findings are accepted into a new task only; attaching them to an "
                "existing task is not offered (ADR-0045 section 3)"
            )
        return data


class FindingEscape(RequestedBy):
    """What let a defect through (section 5); ``clear`` names the fields to empty."""

    model_config = ConfigDict(extra="forbid", strict=True)

    introduced_by: str | None = None
    missed_by: str | None = None
    missing_check: str | None = None
    clear: list[str] = []


class FindingCheck(RequestedBy):
    """The missing check recorded as added: a path and a task (verified), or a note alone."""

    model_config = ConfigDict(extra="forbid", strict=True)

    path: str | None = None
    task: str | None = None
    note: str | None = None


class FindingDecline(RequestedBy):
    reason: str = ""


class FindingDuplicate(RequestedBy):
    #: The finding this one repeats, by id or key.
    of: str = ""


class FindingSeverity(RequestedBy):
    severity: str = ""


class NewSprint(_Body):
    title: str = ""
    goal: str | None = None


class BacklogPlan(_Body):
    """Accepted backlog tasks, and the sprint, existing or new, to plan them into."""

    task_ids: list[str] = []
    sprint_id: str | None = None
    new_sprint: NewSprint | None = None
    requested_by: str | None = None


class TaskApproval(_Body):
    #: The version the person saw: the branch's head commit (a merge approval)
    #: or the plan's fingerprint (a plan approval), from the task's `gate_version`.
    version: str | None = None
    note: str | None = None


class TaskAnswer(_Body):
    #: The number (from 1) of the option chosen, and/or the person's own words.
    option: int | None = None
    text: str | None = None
    requested_by: str | None = None
    #: Keep the answer as a note about this subject (``project``, ``worker:<name>``, ``resource:<name>`` or ``backend:<name>``).
    keep_note: str | None = None
    #: Optional text for the note; defaults to the answer's words.
    note_text: str | None = None
    #: Optional date or time the note ends.
    note_until: str | None = None
    #: Other projects a note about a worker, a resource or a backend is kept for.
    note_for: list[str] = []
    #: Keep the note for every project on the server (administrator).
    note_for_all: bool = False


class TaskDenial(_Body):
    note: str | None = None


class TaskBlock(_Body):
    reason: str = ""
    requested_by: str | None = None


class TaskComplete(TaskBlock):
    #: A commit already on the default branch carrying this task's work (hand merge).
    merged: str | None = None


class MergeCorrection(_Body):
    #: The commit on the default branch the task was merged as.
    merged: str
    #: Why the recorded commit is wrong; required, recorded with the correction.
    reason: str
    requested_by: str | None = None


class MergeWaiver(_Body):
    waiver_type: str = ""
    reason: str = ""
    approved_by: str | None = None


class TaskUnblock(_Body):
    #: Guidance for the next agent step, recorded with the unblock.
    note: str | None = None
    #: For a task blocked by a step's cap: start every visit count over.
    reset_visits: bool = False
    requested_by: str | None = None


class TaskMove(_Body):
    #: A step of the task's own workflow (ADR-0053 decision 2).
    to_step: str
    #: Why the person moves it; required, recorded with the move.
    reason: str
    #: The merge's checks passed over, by name (``domain/merge_checks.py``).
    pass_over: list[str] = Field(default_factory=list)
    requested_by: str | None = None


class TaskBlockScope(_Body):
    #: ``task`` or ``project``: what the task's block holds (ADR-0053 decision 6).
    scope: str
    requested_by: str | None = None


class FrozenAcceptance(_Body):
    #: The touched frozen files to accept; every touched file when empty.
    paths: list[str] = []
    #: The branch head the person looked at; a branch that moved since is refused.
    expected_head: str | None = None
    requested_by: str | None = None


class GuidanceNote(_Body):
    text: str = ""


class DocumentRestamp(_Body):
    """The entry of a task's documents to mark as read at the default branch's commit now."""

    path: str = ""
    heading: str = ""


class GateCreate(_Body):
    sprint_id: str = ""
    conflict_description: str = ""
    suggested_order: list[str] | None = None
    suggested_reason: str = ""


class GateResolution(_Body):
    resolution: str = ""
    resolved_by: str = "human"


def body_as(model: type[_M]):
    """Return a dependency that reads the JSON body and validates it as ``model``.

    The body is read by ``read_json_body``, so the JSON content type is still
    required (see ``foreman/api/guard.py``).
    """

    async def dependency(request: Request) -> _M:
        data = await read_json_body(request)
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            first = exc.errors()[0]
            field = ".".join(str(part) for part in first["loc"]) or "body"
            raise InvalidRequestError(f"'{field}': {first['msg']}.") from exc

    return dependency


class TokenCreate(_Body):
    name: str = ""
    scopes: list[str] | None = None
    #: The person its filed work is the responsibility of, by id or login.
    responsible: str | None = None


class WorkerEnrol(_Body):
    token: str = ""


class WorkerPoll(_Body):
    wait_seconds: float = 0.0


class WorkerSelfUpdate(_Body):
    """What a worker did when it looked at the server's commit (``--self-update``)."""

    outcome: str = ""
    message: str = ""
    server_commit: str | None = None
    from_commit: str | None = None
    to_commit: str | None = None


class WorkerRenew(_Body):
    fencing: int = 0


class WorkerHold(_Body):
    """A step's command asks for, renews, gives back or stops waiting for a resource (ADR-0051 R3)."""

    fencing: int = 0
    name: str = ""
    hold_id: str = ""
    limit_seconds: float | None = None
    command: str = ""
    ended: str = "done"
    exit_code: int | None = None
    held_seconds: float | None = None
    waited_seconds: float | None = None


class WorkerRepository(_Body):
    fencing: int = 0
    #: Commits the worker already holds; the bundle leaves their history out.
    have: list[str] = []


class WorkerEvents(_Body):
    fencing: int = 0
    events: list[dict[str, Any]] = []


class WorkerFinish(_Body):
    fencing: int = 0
    result: dict[str, Any] = {}


class TaskResponsible(_Body):
    """Who is responsible for a task: a person by id or login, or null for nobody."""

    responsible: str | None = None


def responsible_in(body: _Body) -> object:
    """What a body says about the responsible person: left out, it is the filer."""

    return body.responsible if "responsible" in body.model_fields_set else THE_FILER  # type: ignore[attr-defined]


class ChannelCreate(_Body):
    name: str = ""
    url: str = ""
    kind: str | None = None
    headers: dict[str, str] | None = None
    secret_env: str | None = None


class WorkerCreate(_Body):
    name: str = ""
    labels: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)


class SignIn(_Body):
    login: str = ""
    password: str = ""


class PasswordSet(_Body):
    password: str = ""


class PersonCreate(_Body):
    login: str = ""
    name: str = ""
    is_administrator: bool = False


class AdministratorSet(_Body):
    is_administrator: bool = False


class MemberAdd(_Body):
    login: str
    role: str = "member"


class MemberRole(_Body):
    role: str


class PersonalTokenCreate(_Body):
    name: str = ""
    expires_in_days: int | None = None


class DeviceStart(_Body):
    client_name: str = ""


class DeviceExchange(_Body):
    device_code: str = ""

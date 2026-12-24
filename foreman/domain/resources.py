"""Resources: what tasks share and a project has a fixed amount of (ADR-0051 decision 9).

A resource is anything outside a task's working copy that a step uses and
that is not unlimited: a device, a licence, a test environment, a fixed
port, a GPU, a cluster's queue, a deployment target. It is recorded once, in
one registry, and says two things besides its name:

- **where it lives**: the server (host-level, ADR-0017), one project, or one
  worker's machine;
- **who decides its use**: nobody (it is only recorded; any number of steps
  use it), Foreman (a number of holders at once, 1 being exclusive), or a
  manager outside Foreman (a cluster's scheduler, recorded with its name;
  Foreman counts nothing).

A recorded resource may say where it is (an address, a bucket's name) and
where its secret is kept, as a reference such as ``env:STAGING_TOKEN``;
never the secret itself. It says which task or person made it and how to
remove it, for a person to read: Foreman never runs that text. One an agent
reported it made (``ResourceReport``, ADR agents-report-resources) waits until
an owner of the project confirms it, and no step may name it before. A hold of
a resource is a lease (``leases``, with ``resource_type = "resource"``, the
resource's id, and the task and run that hold it). A workflow step takes the resources it needs before it starts and
gives them back when it ends (``foreman.engine.step_resources``); a step that
cannot take them waits, recorded as a ``ResourceWait``.

Every project has one resource of its own that nobody adds: its merge
(``MERGE_RESOURCE``), one holder, which the merge step holds from its
preflight to the landed commit (ADR-0051 decision 4), and a sprint's
checkpoint, changelog or copies while they are committed in the same
worktree (``foreman.mutations.merge_hold``). It is made with the
project and cannot be removed, nor a resource elsewhere take its name.

The server has one resource for each backend whose steps an operator caps
(``max_parallel_steps``, ADR-0051 decision 6): ``steps.<backend>``, Foreman
counting the number set. Every agent step of that backend, of any project
on the server, takes it with the step's other resources; a backend without
one is unlimited. It is set with ``foreman resource max-parallel-steps``,
never added, used or removed by name.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import uuid4

from .errors import ForemanError
from .findings import has_visible
from .models import utc_now_text
from .written_secrets import is_secret_reference, written_secret

#: Where a resource lives.
PLACE_SERVER = "server"
PLACE_PROJECT = "project"
PLACE_WORKER = "worker"
PLACES: tuple[str, ...] = (PLACE_SERVER, PLACE_PROJECT, PLACE_WORKER)

#: Who decides its use.
DECIDED_BY_NOBODY = "nobody"
DECIDED_BY_FOREMAN = "foreman"
DECIDED_BY_MANAGER = "manager"
DECIDERS: tuple[str, ...] = (DECIDED_BY_NOBODY, DECIDED_BY_FOREMAN, DECIDED_BY_MANAGER)

#: The ``resource_type`` of a lease that holds a resource of this registry.
RESOURCE_LEASE_TYPE = "resource"

#: The most holders a resource Foreman counts may have at once.
MAX_HOLDERS = 10_000

#: How long a step's hold of a resource lasts without a heartbeat: a step
#: whose engine is killed gives its resources back when this has passed.
RESOURCE_LEASE_SECONDS = 300.0
#: A step that waits for resources says so at every pass of its engine; a
#: wait not seen for this long is no longer anyone's (its engine stopped),
#: and the steps behind it no longer wait for it.
RESOURCE_WAIT_LAPSE_SECONDS = 60.0

#: A step's hold of the resources it declared, and an agent's of one for a command.
HOLD_KIND_STEP = "step"
HOLD_KIND_COMMAND = "command"
#: How long a command's hold lasts without a renewal: the command's ``foreman
#: resource hold`` renews it every ``COMMAND_HOLD_RENEW_SECONDS``.
COMMAND_HOLD_LEASE_SECONDS = 60.0
COMMAND_HOLD_RENEW_SECONDS = 10.0
#: A command's time limit when none is given, and the longest one may ask.
COMMAND_HOLD_DEFAULT_LIMIT_SECONDS = 900.0
COMMAND_HOLD_MAX_LIMIT_SECONDS = 6 * 3600.0
#: How long a command waits for its turn when it does not say.
COMMAND_HOLD_DEFAULT_WAIT_SECONDS = 600.0

#: The event a task or sprint gets when it starts waiting for resources.
RESOURCE_WAIT_EVENT = "engine.resource_wait"
#: The event it gets when it takes resources it waited for.
RESOURCE_WAITED_EVENT = "engine.resource_waited"

#: The name of every project's built-in resource: its merge, one at a time.
MERGE_RESOURCE = "merge"
#: The workflow role that holds it.
MERGE_ROLE = "_builtin:merge"
MERGE_DESCRIPTION = "The project's merge: one merge at a time (built in)"


#: The names of the server's resources that cap a backend's steps begin so.
BACKEND_STEPS_PREFIX = "steps."
#: The backends a cap may be set for, with the names a person knows them by.
BACKEND_WORDS: dict[str, str] = {"claude_code": "Claude Code", "codex": "Codex", "agy": "Antigravity (agy)"}


def backend_steps_name(backend: str) -> str:
    """The name of the server's resource that caps a backend's steps: ``steps.claude_code``."""

    return f"{BACKEND_STEPS_PREFIX}{backend}"


def backend_steps_resource_id(backend: str) -> str:
    """Its id: fixed, so a cap set again counts the holds of the steps still running."""

    return f"{_BACKEND_STEPS_ID_PREFIX}{backend}"


_BACKEND_STEPS_ID_PREFIX = "resource-steps-"
#: The ids of every backend's cap, as a SQL ``LIKE`` pattern.
BACKEND_STEPS_ID_PATTERN = f"{_BACKEND_STEPS_ID_PREFIX}%"


def backend_of_steps_resource(resource: "Resource") -> str | None:
    """The backend whose steps ``resource`` caps, or None for any other resource."""

    if resource.place != PLACE_SERVER or not resource.name.startswith(BACKEND_STEPS_PREFIX):
        return None
    backend = resource.name[len(BACKEND_STEPS_PREFIX):]
    return backend if backend in BACKEND_WORDS else None


def backend_steps_words(backend: str, holders: int | None) -> str:
    """"Claude Code runs 2 steps at once here"."""

    name = BACKEND_WORDS.get(backend, backend)
    if holders is None:
        return f"{name} runs any number of steps at once here"
    return f"{name} runs {holders} step{'s' if holders != 1 else ''} at once here"


def backend_steps_resource(
    backend: str, holders: int, *, created_by: str = "", created_at: str | None = None
) -> "Resource":
    """The server's resource that lets ``holders`` steps of ``backend`` run at once."""

    return Resource(
        id=backend_steps_resource_id(backend),
        name=backend_steps_name(backend),
        place=PLACE_SERVER,
        decided_by=DECIDED_BY_FOREMAN,
        holders=holders,
        description=f"How many {BACKEND_WORDS.get(backend, backend)} steps run at once on this server (max_parallel_steps)",
        created_by=created_by,
        made_by=created_by,
        created_at=created_at or utc_now_text(),
    )


def merge_resource_id(project_id: str) -> str:
    """The id of a project's merge resource: fixed, so it is made once."""

    return f"resource-merge-{project_id}"


def merge_resource(project_id: str, *, created_at: str | None = None) -> "Resource":
    """A project's built-in merge resource: the project's own, Foreman counts one holder."""

    return Resource(
        id=merge_resource_id(project_id),
        name=MERGE_RESOURCE,
        place=PLACE_PROJECT,
        decided_by=DECIDED_BY_FOREMAN,
        project_id=project_id,
        holders=1,
        description=MERGE_DESCRIPTION,
        created_by="foreman",
        created_at=created_at or utc_now_text(),
    )


_SPRINT_WRITER_PREFIX = "sprint-commit:"


def sprint_writer_id(sprint_id: str) -> str:
    """A new owner of the merge: one commit of a sprint's checkpoint, changelog or copies.

    It stands where a task's id does in the hold and the wait; no task has it.
    """

    return f"{_SPRINT_WRITER_PREFIX}{sprint_id}:{uuid4().hex[:12]}"


def sprint_of_writer(owner_id: str | None) -> str | None:
    """The sprint whose commit ``owner_id`` is (``sprint_writer_id``), or None for a task."""

    if not owner_id or not owner_id.startswith(_SPRINT_WRITER_PREFIX):
        return None
    return owner_id[len(_SPRINT_WRITER_PREFIX):].rpartition(":")[0]


def is_merge_resource(resource: "Resource") -> bool:
    return resource.place == PLACE_PROJECT and resource.name == MERGE_RESOURCE


_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_TEXT_LIMIT = 2000
#: The fields of an agent's report of a resource it made, each with its longest text.
REPORT_LIMITS: dict[str, int] = {
    "name": 63,
    "where": _TEXT_LIMIT,
    "remove_how": _TEXT_LIMIT,
    "secret_ref": 500,
}
_MANAGER_LIMIT = 200


class ResourceError(ForemanError):
    """A resource's fields are not valid. The message says why."""


@dataclass(frozen=True, slots=True)
class MakingTask:
    """The task that made a resource, as it was when that was recorded.

    Kept beside the resource with no reference to the task's row: a task that
    is deleted leaves its key here, and the project whose people may read it.
    """

    task_id: str
    task_key: str
    project_id: str


@dataclass(slots=True)
class Resource:
    """One resource of the registry."""

    id: str
    name: str
    place: str
    decided_by: str = DECIDED_BY_NOBODY
    #: The project it belongs to, for a project's.
    project_id: str | None = None
    #: The worker it belongs to, for a worker's.
    worker_id: str | None = None
    #: How many may hold it at once, when Foreman decides; else ``None``.
    holders: int | None = None
    #: The manager outside that decides its use, by name, when one does.
    manager: str = ""
    description: str = ""
    #: Where it is: an address, a bucket's name, a machine's.
    location: str = ""
    #: Where its secret is kept (``env:NAME``); never the secret.
    secret_ref: str = ""
    created_by: str = ""
    created_at: str = field(default_factory=utc_now_text)
    #: The task that made it, or None.
    made_by_task: MakingTask | None = None
    #: The actor that made it, when no task did; empty with no task: not known.
    made_by: str = ""
    #: How to remove it, in words or as a command. Foreman shows it and never runs it.
    remove_how: str = ""
    #: Who last changed the record, and when; empty while it is as it was added.
    changed_by: str = ""
    changed_at: str | None = None
    #: The agent whose report recorded it (``agent:developer``); empty when a person did.
    reported_by: str = ""
    #: Who confirmed a reported one, and when; empty while it waits.
    confirmed_by: str = ""
    confirmed_at: str | None = None

    @property
    def waits_confirmation(self) -> bool:
        """Whether an agent reported it and no owner has confirmed it: no step may name it."""

        return bool(self.reported_by) and self.confirmed_at is None

    @property
    def owner_id(self) -> str | None:
        """The project or worker it belongs to; ``None`` for the server's."""

        if self.place == PLACE_PROJECT:
            return self.project_id
        if self.place == PLACE_WORKER:
            return self.worker_id
        return None


def clean_resource_name(name: str) -> str:
    cleaned = (name or "").strip().lower()
    if not _NAME.match(cleaned):
        raise ResourceError(
            f"{name!r} is not a resource's name: 1 to 63 characters, lower-case letters, "
            "digits, `.`, `_` and `-`, starting with a letter or a digit."
        )
    return cleaned


def clean_holders(value: object) -> int:
    """A number of holders: a whole number from 1 to ``MAX_HOLDERS``."""

    if isinstance(value, bool):
        raise ResourceError("The number of holders is a whole number, 1 or more.")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ResourceError(
            f"{value!r} is not a number of holders: a whole number, 1 or more."
        ) from None
    if not 1 <= number <= MAX_HOLDERS:
        raise ResourceError(f"The number of holders is from 1 to {MAX_HOLDERS}, not {number}.")
    return number


def clean_secret_ref(value: str | None) -> str:
    """A reference to a secret, or empty. A value that is not one is refused."""

    text = (value or "").strip()
    if not text:
        return ""
    if not is_secret_reference(text):
        raise ResourceError(
            "A secret is recorded by reference only, never its value: a scheme and where "
            "the secret is kept, such as `env:STAGING_TOKEN`, `file:/etc/foreman/staging.key` "
            "or `vault:kv/staging`."
        )
    return text


def clean_remove_how(value: str | None) -> str:
    """How to remove a resource, kept as written; one that holds a secret written out is refused."""

    text = (value or "").strip()
    if len(text) > _TEXT_LIMIT:
        raise ResourceError(f"How to remove it is at most {_TEXT_LIMIT} characters.")
    if found := written_secret(text):
        raise ResourceError(
            f"How to remove it holds a secret written out ({found}), and a secret is recorded by reference "
            "only, never its value: write where it is kept, such as `env:STAGING_TOKEN` or "
            "`vault:kv/staging`, or a variable, such as `$STAGING_TOKEN`."
        )
    return text


def clean_location(value: str | None) -> str:
    """Where a resource is, on one line; one that holds a secret, as a login in an address, is refused."""

    text = _clean_text(value, "Where it is", _TEXT_LIMIT)
    if found := written_secret(text):
        raise ResourceError(
            f"Where it is holds a secret written out ({found}), and a secret is recorded by reference only, "
            "never its value: leave it out, and say where it is kept as the secret's reference."
        )
    return text


@dataclass(frozen=True, slots=True)
class ResourceReport:
    """A resource an agent says it made outside its working copy, checked."""

    name: str
    location: str
    remove_how: str
    secret_ref: str = ""


def clean_report(payload: Mapping[str, object]) -> ResourceReport:
    """An agent's report of a resource it made (the ``resource`` signal), or why it is refused.

    The reason is kept with the refused signal, so it never repeats a value.
    """

    given = {name: str(payload.get(name) or "") for name in REPORT_LIMITS}
    for name in ("name", "where", "remove_how"):
        if not has_visible(given[name]):
            raise ResourceError(f"resource missing required {name!r}")
    if found := written_secret(given["name"]):
        raise ResourceError(f"resource's 'name' holds a secret written out ({found})")
    name = given["name"].strip().lower()
    if not _NAME.match(name):
        raise ResourceError(
            "resource's 'name' is not a resource's name: 1 to 63 characters, lower-case letters, "
            "digits, `.`, `_` and `-`, starting with a letter or a digit"
        )
    return ResourceReport(
        name=name,
        location=clean_location(given["where"]),
        remove_how=clean_remove_how(given["remove_how"]),
        secret_ref=clean_secret_ref(given["secret_ref"]),
    )


def _clean_text(value: str | None, what: str, limit: int) -> str:
    text = " ".join((value or "").split())
    if len(text) > limit:
        raise ResourceError(f"{what} is at most {limit} characters.")
    return text


def new_resource_fields(
    *,
    holders: object = None,
    manager: str | None = None,
    description: str | None = None,
    location: str | None = None,
    secret_ref: str | None = None,
    remove_how: str | None = None,
) -> dict[str, object]:
    """Who decides a new resource's use, and its other fields, checked.

    A number of holders makes it Foreman's to count; a manager's name makes
    it the manager's; neither leaves it recorded only. Both is refused.
    """

    manager_name = _clean_text(manager, "A manager's name", _MANAGER_LIMIT)
    if holders is not None and manager_name:
        raise ResourceError(
            "A resource is counted by Foreman (a number of holders) or decided by a manager "
            "outside, not both."
        )
    if holders is not None:
        decided_by, number = DECIDED_BY_FOREMAN, clean_holders(holders)
    elif manager_name:
        decided_by, number = DECIDED_BY_MANAGER, None
    else:
        decided_by, number = DECIDED_BY_NOBODY, None
    return {
        "decided_by": decided_by,
        "holders": number,
        "manager": manager_name,
        "description": _clean_text(description, "A description", _TEXT_LIMIT),
        "location": clean_location(location),
        "secret_ref": clean_secret_ref(secret_ref),
        "remove_how": clean_remove_how(remove_how),
    }


def parse_resource_assignment(text: str) -> tuple[str, int]:
    """``name=N`` (or ``name``, one holder) as a worker's resource is given."""

    raw = (text or "").strip()
    name, sep, number = raw.partition("=")
    return clean_resource_name(name), clean_holders(number) if sep else 1


@dataclass(slots=True)
class ResourceWait:
    """A step that asked for its resources and could not take them yet.

    One open wait a task. The steps of every project that wait for one
    resource take it in the order they asked (``asked_at``); a wait whose
    engine stopped saying it still waits (``seen_at``) lapses.
    """

    id: str
    project_id: str
    task_id: str | None
    step: str
    holder_id: str
    #: The resources the step asked for, by name.
    needs: list[str]
    #: The registry's resources it could take (a worker's: each worker's).
    resource_ids: list[str]
    #: Those it could not take when it last asked.
    blocking_ids: list[str]
    #: Seconds waited so far, by resource id: the time each one blocked.
    waited: dict[str, float]
    asked_at: str
    seen_at: str
    ended_at: str | None = None
    outcome: str | None = None
    #: ``step`` for a step's resources, ``command`` for one command's hold.
    kind: str = "step"
    #: The workflow instance that waits: its task's, or a sprint's when ``task_id`` is None.
    instance_id: str | None = None


@dataclass(slots=True)
class ResourceTake:
    """What asking for a step's resources found.

    ``plan`` is the index of the set of resources taken (or that could be
    taken, when only asked), or ``None`` when the step waits. ``holders``
    gives, for each resource it could not take, the leases that hold it;
    ``ahead`` the steps that asked for it before this one and still wait.
    """

    plan: int | None
    taken: tuple[str, ...] = ()
    lease_ids: tuple[str, ...] = ()
    blocking: tuple[str, ...] = ()
    holders: dict[str, list] = field(default_factory=dict)
    ahead: dict[str, int] = field(default_factory=dict)
    #: Seconds waited, by resource id, when the step had waited.
    waited: dict[str, float] = field(default_factory=dict)
    #: The wait, when the step had one or has one now.
    wait: ResourceWait | None = None
    #: Resources no longer in the registry.
    missing: tuple[str, ...] = ()
    #: Whether this ask started the wait.
    started_waiting: bool = False
    #: For a command's hold refused: the resources its task holds already,
    #: which it would keep while it waited (two tasks could wait for each other).
    refused_holding: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return self.plan is not None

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
never the secret itself. A hold of a resource is a lease (``leases``, with
``resource_type = "resource"`` and the resource's id); this registry only
lists those holders, and nothing takes one yet (the build order's R2 and R3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import ForemanError
from .models import utc_now_text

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

_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
#: A reference to a secret: a scheme, a colon, and where it is under that
#: scheme (``env:NAME``, ``file:/path``, ``vault:kv/staging``).
_SECRET_REF = re.compile(r"^[a-z][a-z0-9+.-]{0,30}:\S{1,400}$")
_TEXT_LIMIT = 2000
_MANAGER_LIMIT = 200


class ResourceError(ForemanError):
    """A resource's fields are not valid. The message says why."""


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
    if not _SECRET_REF.match(text):
        raise ResourceError(
            "A secret is recorded by reference only, never its value: a scheme and where "
            "the secret is kept, such as `env:STAGING_TOKEN`, `file:/etc/foreman/staging.key` "
            "or `vault:kv/staging`."
        )
    return text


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
        "location": _clean_text(location, "Where it is", _TEXT_LIMIT),
        "secret_ref": clean_secret_ref(secret_ref),
    }


def parse_resource_assignment(text: str) -> tuple[str, int]:
    """``name=N`` (or ``name``, one holder) as a worker's resource is given."""

    raw = (text or "").strip()
    name, sep, number = raw.partition("=")
    return clean_resource_name(name), clean_holders(number) if sep else 1

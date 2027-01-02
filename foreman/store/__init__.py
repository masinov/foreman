"""Persistence layer for Foreman, on Postgres (ADR-0047 §2).

``ForemanStore`` is the one object the rest of Foreman talks to. It is put
together from a part per aggregate, each in its own module, over the
connection and write helper in ``base`` (``postgres`` is the connection,
``sql`` the fragments the parts share, ``addresses`` what reads an address):

- ``projects``: ``ProjectStore``
- ``sprints``: ``SprintStore``
- ``tasks``: ``TaskStore``
- ``runs``: ``RunStore``
- ``events``: ``EventStore``
- ``gates``: ``GateStore``
- ``meta``: ``MetaSessionStore``
- ``leases``: ``LeaseStore``
- ``commands``: ``EngineCommandStore``, ``BackendWaitStore``
- ``tokens``: ``ApiTokenStore``
- ``notifications``: ``NotificationStore``
- ``proposals``: ``ProposalStore``, the manager's proposals (ADR-0022)
- ``mandates``: ``MandateStore``, the manager put in charge, what it decided and what its turns cost
- ``ci``: ``CiStore``, what CI said of the default branch's commits, and the requests a forge was sent
- ``definitions``: ``DefinitionStore``, a project's own roles and workflows (ADR-0024)
- ``activity``: ``ActivityStore``, what happened in the projects and who did it
- ``overview``: ``OverviewStore``, the grouped cross-project reads
- ``outcomes``: ``OutcomeStore``, the records outcome numbers are computed from (ADR-0034)
- ``holds``: ``HoldStore``, a user's pauses and blocks (ADR-0043)
- ``findings``: ``FindingStore``, what is found wrong and its decision (ADR-0045)
- ``notes``: ``NoteStore``, notes for whoever works next (ADR-0053 decision 7)
- ``workers``: ``WorkerStore``, workers and the steps sent to them (ADR-0047 section 4)
- ``people``: ``PeopleStore``, people, their sessions and one-time password links (ADR-0050)
- ``resources``: ``ResourceStore``, the registry of resources and the server's a project names (ADR-0051)
"""

from __future__ import annotations

from .base import ENGINE_RESOURCE_TYPE, MigrationError, SchemaVersionError, StoreBase
from .ci import CiStore
from .commands import BackendWaitStore, EngineCommandStore
from .definitions import DefinitionStore
from .events import EventStore
from .findings import FindingStore
from .notes import NoteStore
from .gates import GateStore
from .holds import HoldStore
from .leases import LeaseStore
from .mandates import MandateStore
from .meta import MetaSessionStore
from .notifications import NotificationStore
from .outcomes import OutcomeStore
from .activity import ActivityStore
from .overview import OverviewStore
from .people import PeopleStore
from .workers import WorkerStore
from .start_waits import StartWaitStore
from .workflow_instances import WorkflowInstanceStore
from .transitions import TransitionStore
from .facts import FactStore
from .resources import ResourceStore
from .projects import ProjectStore
from .proposals import ProposalStore
from .runs import RunStore
from .sprints import SprintStore
from .tasks import TaskStore
from .tokens import ApiTokenStore
from .addresses import (
    NotADatabaseAddressError,
    database_display,
    database_handoff,
    is_database_address,
    redact_json,
    redact_text,
    redacted_address,
    require_database_address,
    scrub_secrets,
)
from .errors import DATABASE_ERRORS, INTEGRITY_ERRORS
from .rows import derive_task_key_prefix


class ForemanStore(
    ProjectStore,
    SprintStore,
    TaskStore,
    RunStore,
    EventStore,
    GateStore,
    MetaSessionStore,
    LeaseStore,
    EngineCommandStore,
    BackendWaitStore,
    ApiTokenStore,
    NotificationStore,
    ProposalStore,
    MandateStore,
    CiStore,
    DefinitionStore,
    ActivityStore,
    OverviewStore,
    OutcomeStore,
    HoldStore,
    FindingStore,
    NoteStore,
    PeopleStore,
    WorkerStore,
    ResourceStore,
    StartWaitStore,
    WorkflowInstanceStore,
    TransitionStore,
    FactStore,
):
    """Persist and query Foreman entities."""


__all__ = [
    "DATABASE_ERRORS",
    "INTEGRITY_ERRORS",
    "ENGINE_RESOURCE_TYPE",
    "ForemanStore",
    "MigrationError",
    "StoreBase",
    "SchemaVersionError",
    "NotADatabaseAddressError",
    "derive_task_key_prefix",
    "require_database_address",
    "database_handoff",
    "is_database_address",
    "database_display",
    "redact_json",
    "redact_text",
    "redacted_address",
    "scrub_secrets",
]

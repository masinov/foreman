"""Persistence layer for Foreman: SQLite, and Postgres while the move to it runs.

``ForemanStore`` is the one object the rest of Foreman talks to. It is put
together from a part per aggregate, each in its own module, over the
connection and write helper in ``base`` (the seam between SQLite and Postgres, with
``dialect`` and ``postgres``):

- ``projects``: ``ProjectStore``
- ``sprints``: ``SprintStore``
- ``tasks``: ``TaskStore``
- ``runs``: ``RunStore``
- ``events``: ``EventStore``
- ``gates``: ``GateStore``
- ``meta``: ``MetaSessionStore``
- ``leases``: ``LeaseStore``
- ``commands``: ``EngineCommandStore``
- ``tokens``: ``ApiTokenStore``
- ``notifications``: ``NotificationStore``
- ``proposals``: ``ProposalStore``, the manager's proposals (ADR-0022)
- ``definitions``: ``DefinitionStore``, a project's own roles and workflows (ADR-0024)
- ``overview``: ``OverviewStore``, the grouped cross-project reads
- ``outcomes``: ``OutcomeStore``, the records outcome numbers are computed from (ADR-0034)
- ``holds``: ``HoldStore``, a user's pauses and blocks (ADR-0043)
- ``findings``: ``FindingStore``, what is found wrong and its decision (ADR-0045)
"""

from __future__ import annotations

from .base import ENGINE_RESOURCE_TYPE, MigrationError, SchemaVersionError, StoreBase, _SCHEMA_MIGRATIONS_DDL
from .commands import EngineCommandStore
from .definitions import DefinitionStore
from .events import EventStore
from .findings import FindingStore
from .gates import GateStore
from .holds import HoldStore
from .leases import LeaseStore
from .meta import MetaSessionStore
from .notifications import NotificationStore
from .outcomes import OutcomeStore
from .overview import OverviewStore
from .projects import ProjectStore
from .proposals import ProposalStore
from .runs import RunStore
from .sprints import SprintStore
from .tasks import TaskStore
from .tokens import ApiTokenStore
from .dialect import database_display, database_folder, database_handoff, database_location, is_database_address, redact_text, redacted_address, scrub_secrets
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
    ApiTokenStore,
    NotificationStore,
    ProposalStore,
    DefinitionStore,
    OverviewStore,
    OutcomeStore,
    HoldStore,
    FindingStore,
):
    """Persist and query Foreman entities in SQLite."""


__all__ = [
    "DATABASE_ERRORS",
    "INTEGRITY_ERRORS",
    "ENGINE_RESOURCE_TYPE",
    "ForemanStore",
    "MigrationError",
    "StoreBase",
    "SchemaVersionError",
    "_SCHEMA_MIGRATIONS_DDL",
    "derive_task_key_prefix",
    "database_location",
    "database_folder",
    "database_handoff",
    "is_database_address",
    "database_display",
    "redact_text",
    "redacted_address",
    "scrub_secrets",
]

"""What a person can read and do in Foreman, for every surface (ADR-0032).

The HTTP API and the CLI call the same services, so a list, a task or an
action means the same thing in both. A service reads and writes the store
(ADR-0002), changes state only through ``foreman.mutations``, holds no
process handles, returns plain dicts and raises the errors in ``errors``.

One service per area, each in its own module:

- ``activity``: what happened in the projects, and who did it,
- ``machines``: the server and its workers, and what each runs now,
- ``default_branch``: whether a project's default branch passes its tests,
- ``ci``: what CI said of the default branch's commits (ADR ci-on-the-default-branch),
- ``projects``: projects, their settings and policy,
- ``engine``: a project's engine and the commands sent to it,
- ``sprints``: sprints, a sprint's board and activity,
- ``tasks``: a task's page and a person's actions on a task,
- ``backlog``: the backlog's reads and actions (ADR-0021),
- ``findings``: findings, their worked-out state and a person's decisions (ADR-0045),
- ``notes``: notes for whoever works next, and a person writing one (ADR-0053 decision 7),
- ``intake``: work filed by another system (ADR-0013),
- ``members``: a project's owners and members (ADR-0050 section 2),
- ``proposals``: the manager's proposals (ADR-0022),
- ``mandates``: the manager put in charge of a project (ADR manager-in-charge),
- ``decision_gates``: questions raised for a person,
- ``worktrees``: a project's task worktrees,
- ``definitions``: roles and workflows (ADR-0024),
- ``outcomes``: how well a project's agents do (ADR-0034),
- ``reports``: the terminal's status, board, history, transcript and cost,
- ``workspace``: the reads across every project.

``task_reads`` (a task's changes, checks and runs), ``workflow_reads``,
``definition_forms`` and ``access`` are the reads and forms those use or the
API calls directly. ``Services`` puts the areas together over one store.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from ..engine.control import ServeSpawner
from ..domain.people import Person
from ..store import ForemanStore
from .activity import ActivityService
from .backlog import BacklogService
from .base import Service
from .ci import CiService
from .decision_gates import DecisionGateService
from .default_branch import DefaultBranchService
from .definitions import DefinitionService
from .engine import EngineService
from .findings import FindingService
from .notes import NoteService
from .holds import HoldService
from .intake import IntakeService
from .machines import MachineService
from .members import MemberService
from .outcomes import OutcomeService
from .projects import ProjectService
from .reports import ReportService
from .mandates import MandateService
from .proposals import ProposalService
from .sprints import SprintService
from .tasks import TaskService
from .workspace import WorkspaceService
from .worktrees import WorktreeService

__all__ = ["Services"]


class Services:
    """Every area's service over one store, for one request or one command."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        now_factory: Callable[[], datetime] | None = None,
        serve_spawner: ServeSpawner | None = None,
        person: Person | None = None,
        by_script: bool = False,
    ) -> None:
        self.store = store
        self.person = person
        clock = {"now_factory": now_factory}
        self.definitions = DefinitionService(store, **clock)
        self.projects = ProjectService(store, definitions=self.definitions, **clock)
        self.engine = EngineService(store, serve_spawner=serve_spawner, **clock)
        self.sprints = SprintService(store, **clock)
        self.tasks = TaskService(store, **clock)
        self.backlog = BacklogService(store, tasks=self.tasks, **clock)
        self.findings = FindingService(store, **clock)
        self.notes = NoteService(store, **clock)
        self.intake = IntakeService(store, tasks=self.tasks, **clock)
        self.proposals = ProposalService(store, **clock)
        self.mandates = MandateService(store, **clock)
        self.decision_gates = DecisionGateService(store, **clock)
        self.worktrees = WorktreeService(store, **clock)
        self.workspace = WorkspaceService(store, **clock)
        self.activity = ActivityService(store, **clock)
        self.machines = MachineService(store, **clock)
        self.default_branch = DefaultBranchService(store, **clock)
        self.ci = CiService(store, **clock)
        self.holds = HoldService(store, **clock)
        self.outcomes = OutcomeService(store, **clock)
        self.reports = ReportService(store, **clock)
        self.members = MemberService(store, **clock)
        for service in vars(self).values():
            if isinstance(service, Service):
                service.person = person
                service.by_script = by_script

"""The workspace, needs-you and milestone reads of the dashboard.

These answer one question about every project at once, so they are built from
the grouped reads in :mod:`foreman.store.overview` rather than from the
per-sprint and per-task reads the project pages use. The query count depends
on the number of projects (the engine view costs a fixed few per project) and
never on the number of sprints or tasks.

:class:`~foreman.services.Services` exposes them; nothing
here writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

from ..definitions.gate_steps import (
    UNKNOWN_WORKFLOW,
    WorkflowGateSteps,
    resolve_gate_steps,
)
from ..definitions.layers import ProjectDefinitions, project_definitions
from ..history.blocks import blocked_kind
from ..definitions.task_workflow import open_task_instances
from ..domain.workflow_instances import WorkflowInstance
from ..domain.ci import CiCommit
from ..domain.findings import UNDECIDED_STATES, URGENT_SEVERITIES, Finding, parse_time
from ..domain.holds import LevelBlock
from ..domain.models import DecisionGate, Project, Task, sprint_ready_to_finish
from ..engine.control import (
    describe_engine,
)
from ..engine.limits import resolve_project_settings
from ..mutations.gates import current_gate_version
from ..mutations.questions import pending_question
from ..store import ForemanStore
from ..store.overview import MILESTONE_KINDS, MilestoneRow
from .running import now_running
from .views import HoldReader, serialize_backend_waits, serialize_level_block
from .work_status import sprint_work_status
from ..domain.people import Person, instant_of
from ..mutations import authority
from .base import Service, visible_projects
from .ci import waiting_failure
from .errors import InvalidRequestError
from .notes import waiting_notes

__all__ = [
    "NEEDS_YOU_KINDS",
    "MILESTONE_KINDS",
    "WorkspaceReader",
]

#: What a person can be asked for, in the order the API documents them. The
#: first four are the design's kinds, each about a task. ``settle_order`` is a
#: proposed sprint order (a decision gate): it is about a project's sprints, so
#: it has no task, and is settled by accepting or rejecting the proposal.
#: ``finish_sprint`` is an active sprint whose every task is done or
#: cancelled, in a project where a user finishes sprints (owner, 2026-11-24:
#: the sprint page said "Ready to finish" and nothing led there).
#: ``unblock_sprint`` is a sprint a user blocked (ADR-0043): nothing in it runs
#: until someone lifts the block, so it waits for a user like a blocked task.
#: ``decide_findings`` and ``decide_notes`` are one line for a project each: its
#: undecided S1 and S2 findings, and the notes an agent reported or reported
#: wrong (ADR-0053 decision 7). So is ``ci_failed``: CI fails on the project's
#: default branch, until it passes or a person puts it aside.
NEEDS_YOU_KINDS: tuple[str, ...] = (
    "accept_filed_work",
    "decide_findings",
    "decide_notes",
    "approve_plan",
    "approve_merge",
    "unblock",
    "settle_order",
    "finish_sprint",
    "unblock_sprint",
    "ci_failed",
)

#: The gate policy that asks for a plan to be approved. Every other human gate
#: is the merge gate: it is the one gate every shipped workflow has.
PLAN_APPROVAL_POLICY = "plan_approval"


@dataclass(frozen=True, slots=True)
class _Attention:
    kind: str
    project_id: str
    sprint_id: str
    since: str
    key: str
    task: Task | None = None
    gate: DecisionGate | None = None
    #: How many things this one line stands for (requests are counted, not listed).
    count: int = 0
    #: A sprint ready to finish: its tasks by status.
    task_counts: dict[str, int] | None = None
    #: A blocked sprint: why, and who blocked it.
    block: LevelBlock | None = None
    #: CI fails on the default branch: the failures that wait, the last one first.
    ci: list[CiCommit] | None = None


class WorkspaceReader:
    """Read-side views across projects, over one store."""

    def __init__(
        self, store: ForemanStore, *, now: datetime, person: Person | None = None
    ) -> None:
        self.store = store
        self._now = now
        #: Whose view this is: only their projects are read (ADR-0050 section 2).
        self._person = person
        self._definitions: dict[str, ProjectDefinitions | None] = {}
        self._instances: dict[str, dict[str, WorkflowInstance]] = {}
        #: The finding to decide first in each project: the most severe, then the oldest.
        self._first_finding: dict[str, Finding] = {}

    def _role_of(self, project_id: str) -> str | None:
        if self._person is None:
            return None
        return authority.role_in(self.store, self._person, project_id)

    # ── needs you ─────────────────────────────────────────────────────────

    def needs_you(
        self, *, project_id: str | None, limit: int, offset: int, sprint_id: str | None = None
    ) -> dict[str, Any]:
        """Return one page of what is waiting for a person, newest first.

        With ``sprint_id``, what is about that sprint of the project or a task
        of it: its findings and notes are the project's to decide, and stay out.
        """

        projects = {p.id: p for p in visible_projects(self.store, self._person)}
        if sprint_id is None:
            items = self._attention(projects, project_id)
        else:
            items = [
                item
                for item in self._attention(projects, project_id, urgent_findings={}, notes={})
                if item.sprint_id == sprint_id
            ]
        items.sort(key=lambda item: (item.since, item.key), reverse=True)
        page = items[offset : offset + limit]
        wanted: set[str] = set()
        for item in page:
            if item.sprint_id:
                wanted.add(item.sprint_id)
            if item.gate is not None:
                wanted.update(item.gate.suggested_order)
        sprints = self._sprint_titles(wanted)
        return {
            "items": [
                self._serialize_attention(item, projects, sprints) for item in page
            ],
            "total": len(items),
            "limit": limit,
            "offset": offset,
        }

    def _attention(
        self,
        projects: dict[str, Project],
        project_id: str | None,
        *,
        urgent_findings: dict[str, tuple[str, int]] | None = None,
        notes: dict[str, tuple[str, int]] | None = None,
    ) -> list[_Attention]:
        found: list[_Attention] = []
        # Requests waiting in a backlog, by project: (backlog id, newest moment, how many).
        requests: dict[str, tuple[str, str, int]] = {}
        backlogs: dict[str, str | None] = {}
        for task, since in self.store.list_tasks_awaiting_person(project_id=project_id):
            project = projects.get(task.project_id)
            if project is None:
                continue
            if task.status == "triage":
                if project.id not in backlogs:
                    backlog = self.store.get_backlog(project.id)
                    backlogs[project.id] = backlog.id if backlog is not None else None
                if task.sprint_id != backlogs[project.id]:
                    # Filed straight into a sprint by another system: accepting
                    # it is what lets it run there.
                    found.append(_attention("accept_filed_work", task, since))
                elif foreman_starts_backlog_work(project):
                    # A request waits for a person only where Foreman would
                    # otherwise start it: one line for all of a project's.
                    _, newest, number = requests.get(project.id, (task.sprint_id, since, 0))
                    requests[project.id] = (task.sprint_id, max(newest, since), number + 1)
                continue
            gates = self._gate_steps(project, task)
            if blocked_kind(task, self.store) == "question":
                kind = "answer_question"
            elif blocked_kind(task, self.store) == "gate":
                policy = gates.gate_policies.get(task.workflow_current_step or "")
                kind = "approve_plan" if policy == PLAN_APPROVAL_POLICY else "approve_merge"
            else:
                kind = "unblock"
            found.append(_attention(kind, task, since))
        for gate in self.store.list_pending_decision_gates(project_id=project_id):
            if gate.project_id not in projects:
                continue
            found.append(
                _Attention(
                    "settle_order", gate.project_id, gate.sprint_id, gate.raised_at,
                    gate.id, gate=gate,
                )
            )
        found.extend(self._sprints_ready_to_finish(projects, project_id))
        for block in self.store.list_level_blocks():
            if block.scope != "sprint" or block.project_id not in projects:
                continue
            if project_id is not None and block.project_id != project_id:
                continue
            found.append(
                _Attention(
                    "unblock_sprint", block.project_id, block.scope_id, block.set_at,
                    f"block:{block.scope_id}", block=block,
                )
            )
        for requested_project, (backlog_id, newest, number) in requests.items():
            found.append(
                _Attention(
                    "answer_requests",
                    requested_project,
                    backlog_id,
                    newest,
                    f"requests:{requested_project}",
                    count=number,
                )
            )
        target_ids = [project_id] if project_id is not None else list(projects)
        if urgent_findings is None:
            urgent_findings, _ = self._open_findings_summary(target_ids)
        for pid, (newest, number) in urgent_findings.items():
            found.append(
                _Attention(
                    "decide_findings",
                    pid,
                    "",
                    newest,
                    f"findings:{pid}",
                    count=number,
                )
            )
        if notes is None:
            notes = waiting_notes(self.store, target_ids, now=self._now)
        for pid, (newest, number) in notes.items():
            found.append(
                _Attention("decide_notes", pid, "", newest, f"notes:{pid}", count=number)
            )
        for pid, failures in self.store.ci_failures_waiting(target_ids).items():
            # Switched off, CI is not read: nothing would end what waits.
            if pid in projects and resolve_project_settings(projects[pid]).read_ci:
                found.append(
                    _Attention(
                        "ci_failed", pid, "", failures[0].settled_at or failures[0].seen_at, f"ci:{pid}",
                        count=len(failures), ci=failures,
                    )
                )
        return found

    def _open_findings_summary(
        self, project_ids: Sequence[str]
    ) -> tuple[dict[str, tuple[str, int]], dict[str, int]]:
        """Return ``(urgent_s1_s2_by_project, open_findings_by_project)``."""

        rows = self.store.list_findings_for_projects(project_ids)
        if not rows:
            return {}, {}
        states = self.store.finding_states(rows)
        urgent: dict[str, tuple[str, int]] = {}
        open_counts: dict[str, int] = {}
        for finding in rows:
            if states[finding.id] not in UNDECIDED_STATES:
                continue
            open_counts[finding.project_id] = open_counts.get(finding.project_id, 0) + 1
            if finding.severity in URGENT_SEVERITIES:
                newest, number = urgent.get(finding.project_id, ("", 0))
                urgent[finding.project_id] = (max(newest, finding.created_at), number + 1)
                first = self._first_finding.get(finding.project_id)
                if first is None or (finding.severity, finding.created_at) < (first.severity, first.created_at):
                    self._first_finding[finding.project_id] = finding
        return urgent, open_counts

    def _sprints_ready_to_finish(
        self, projects: dict[str, Project], project_id: str | None
    ) -> list[_Attention]:
        """Active sprints whose every task is finished, where a user finishes sprints.

        Where Foreman finishes sprints (``sprint_completion = "auto"``) the
        engine does it and nothing waits. Since is when Foreman recorded the
        sprint ready (``engine.sprint_ready``), else when it started.
        """

        active = {
            pid: sprint
            for pid, sprint in self.store.list_active_sprints().items()
            if pid in projects and (project_id is None or pid == project_id)
        }
        sprint_ids = [sprint.id for sprint in active.values()]
        counts = self.store.task_counts_by_sprint(sprint_ids)
        ready_at = self.store.latest_sprint_record(sprint_ids, "engine.sprint_ready")
        found: list[_Attention] = []
        for pid, sprint in active.items():
            if resolve_project_settings(projects[pid]).sprint_completion == "auto":
                continue
            sprint_counts = counts.get(sprint.id, {})
            if not sprint_ready_to_finish(sprint.status, sprint_counts):
                continue
            since = ready_at.get(sprint.id) or sprint.started_at or ""
            found.append(
                _Attention(
                    "finish_sprint", pid, sprint.id, since, f"finish:{sprint.id}",
                    task_counts=dict(sprint_counts),
                )
            )
        return found

    def _serialize_attention(
        self,
        item: _Attention,
        projects: dict[str, Project],
        sprint_titles: dict[str, str],
    ) -> dict[str, Any]:
        task = item.task
        entry: dict[str, Any] = {
            "kind": item.kind,
            "project_id": item.project_id,
            "project_name": projects[item.project_id].name,
            "sprint_id": item.sprint_id,
            "sprint_title": sprint_titles.get(item.sprint_id),
            "task_id": task.id if task else None,
            "task_key": task.task_key if task else None,
            "task_title": task.title if task else None,
            "since": item.since,
        }
        gate = item.gate
        if gate is not None:
            entry["gate"] = {
                "id": gate.id,
                "conflict_description": gate.conflict_description,
                "suggested_reason": gate.suggested_reason,
                "suggested_order": [
                    {"sprint_id": sprint_id, "title": sprint_titles.get(sprint_id)}
                    for sprint_id in gate.suggested_order
                ],
            }
        if item.kind == "approve_merge" and task is not None:
            entry["evidence"] = _merge_facts(task)
        if item.kind in ("approve_merge", "approve_plan") and task is not None:
            # What the row shows a person, and what its Approve names.
            entry["gate_version"] = self._gate_version(projects[item.project_id], task)
        if item.kind == "answer_question" and task is not None:
            # The question itself: what a person weighs, and answers on the row's page.
            found = pending_question(self.store, task)
            if found is not None:
                entry["question"] = {**found[1], "step": found[0].workflow_step}
        if item.kind == "unblock" and task is not None:
            entry["blocked"] = {
                "reason": (task.blocked_reason or "").strip() or None,
                "step": task.workflow_current_step,
            }
        if item.block is not None:
            entry["blocked"] = {"reason": item.block.reason, "by": item.block.set_by}
        if item.kind == "decide_findings":
            # The one to decide first, so that it can be decided where it is listed.
            first = self._first_finding[item.project_id]
            entry["finding"] = {
                "id": first.id,
                "finding_key": first.finding_key,
                "title": first.title,
                "severity": first.severity,
            }
        if item.ci is not None:
            entry["ci"] = waiting_failure(self.store, item.ci)
        if item.count:
            entry["count"] = item.count
        if item.task_counts is not None:
            entry["task_counts"] = item.task_counts
        return entry

    # ── milestones ────────────────────────────────────────────────────────

    def milestones(
        self,
        *,
        project_id: str | None,
        kinds: list[str] | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        """Return one page of milestones, newest first."""

        everything = self._person is None or self._person.is_administrator
        rows, total = self.store.page_milestones(
            project_id=project_id,
            kinds=kinds,
            limit=limit,
            offset=offset,
            among=None
            if everything
            else [p.id for p in visible_projects(self.store, self._person)],
        )
        return {
            "milestones": [_serialize_milestone(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    # ── workspace ─────────────────────────────────────────────────────────

    def workspace(self) -> dict[str, Any]:
        """Return everything the workspace page shows, for every project."""

        projects = visible_projects(self.store, self._person)
        by_id = {p.id: p for p in projects}
        active = self.store.list_active_sprints()
        sprint_ids = [sprint.id for sprint in active.values()]
        counts = self.store.task_counts_by_sprint(sprint_ids)
        spend = self.store.spend_by_sprint(sprint_ids)
        backlog = self.store.backlog_counts()
        planned = self.store.planned_sprint_counts()
        latest = self.store.latest_milestones()

        urgent_findings, open_findings = self._open_findings_summary(list(by_id))
        notes = waiting_notes(self.store, list(by_id), now=self._now)
        needs_by_project: dict[str, int] = {}
        needs_by_sprint: dict[str, int] = {}
        # Of those, what is decided on the backlog's page: how many requests (its
        # tab Tasks) and S1 and S2 findings (its tab Findings), not how many lines
        # of Needs you. Notes are decided in the project's settings (owner,
        # 2026-12-27).
        requests: dict[str, int] = {}
        findings: dict[str, int] = {}
        in_backlog = {"answer_requests": requests, "decide_findings": findings}
        for item in self._attention(by_id, None, urgent_findings=urgent_findings, notes=notes):
            waiting = in_backlog.get(item.kind)
            if waiting is not None:
                waiting[item.project_id] = waiting.get(item.project_id, 0) + item.count
            needs_by_project[item.project_id] = needs_by_project.get(item.project_id, 0) + 1
            if item.sprint_id:
                needs_by_sprint[item.sprint_id] = needs_by_sprint.get(item.sprint_id, 0) + 1

        holds = HoldReader(self.store)
        workspace_block = holds.workspace_block
        run_ends = self.store.last_run_ends(list(by_id))
        running = {run.task_id: run for run in self.store.list_runs(status="running") if run.project_id in by_id}
        running_now = now_running(self.store, running, told=False)
        entries = []
        for project in projects:
            engine = describe_engine(self.store, project.id, now=self._now)
            sprint = active.get(project.id)
            task = engine.current_task
            milestone = latest.get(project.id)
            tasks = self.store.list_tasks(sprint_id=sprint.id) if sprint is not None else []
            entries.append(
                {
                    "id": project.id,
                    "name": project.name,
                    "your_role": self._role_of(project.id),
                    "repo_path": project.repo_path,
                    "default_branch": project.default_branch,
                    "workflow_id": project.workflow_id,
                    "engine": {
                        # The program that runs the work (a worker, ADR-0043):
                        # whether one holds the project. Whether the work may
                        # go on is the holds' to say.
                        "state": "running" if engine.resident else "not_running",
                        "task_id": task.id if task else None,
                        "task_key": task.task_key if task else None,
                        "task_title": task.title if task else None,
                        "step": task.workflow_current_step if task else None,
                    },
                    "active_sprint": (
                        {
                            "id": sprint.id,
                            "title": sprint.title,
                            "task_counts": counts[sprint.id],
                            "needs_you": needs_by_sprint.get(sprint.id, 0),
                            "spend_usd": spend[sprint.id],
                            "block": serialize_level_block(holds.sprint_block(sprint.id)),
                            "paused": sum(1 for item in tasks if item.paused_at),
                            # The tasks a step of which runs now: where and since
                            # when. What an agent says is on the project's page.
                            "running_tasks": [
                                {
                                    "id": item.id,
                                    "task_key": item.task_key,
                                    "title": item.title,
                                    "status": item.status,
                                    "workflow_current_step": item.workflow_current_step,
                                    "hold": holds.hold(item),
                                    "step_running": True,
                                    "running": running_now[item.id],
                                }
                                for item in tasks
                                if item.id in running_now
                            ],
                        }
                        if sprint is not None
                        else None
                    ),
                    # The spent usage windows its worker waits for, and
                    # the steps they hold (ADR-0051): "Try again" lifts them.
                    "usage_waits": serialize_backend_waits(engine),
                    # What the project's work is doing now (ADR-0043).
                    "work": sprint_work_status(
                        self.store,
                        sprint,
                        workspace_block=workspace_block,
                        resident=engine.resident,
                        project_id=project.id,
                    ),
                    "planned_sprints": planned.get(project.id, 0),
                    "needs_you": needs_by_project.get(project.id, 0),
                    "backlog": backlog.get(project.id, 0),
                    "requests_to_answer": requests.get(project.id, 0),
                    "findings_to_decide": findings.get(project.id, 0),
                    "backlog_needs_you": requests.get(project.id, 0) + findings.get(project.id, 0),
                    "open_findings": open_findings.get(project.id, 0),
                    "notes_to_decide": notes.get(project.id, ("", 0))[1],
                    "latest_milestone": (
                        _serialize_milestone(milestone) if milestone else None
                    ),
                    # When something last happened in it: a step that ended, or a milestone.
                    "last_activity_at": _latest(
                        run_ends.get(project.id), milestone.at if milestone else None
                    ),
                }
            )
        return {
            "projects": entries,
            "block": serialize_level_block(workspace_block),
            # Whether the reader may pause or block every project at once.
            "can_hold_all": self._person is None or self._person.is_administrator,
        }

    # ── helpers ───────────────────────────────────────────────────────────

    def _gate_version(self, project: Project, task: Task) -> dict[str, str | None] | None:
        """The version at the gate a task waits at: its branch's head, or its plan."""

        gates = self._gate_steps(project, task)
        step = task.workflow_current_step or ""
        version = current_gate_version(
            self.store,
            project,
            task,
            gates.gate_policies.get(step),
            plan_steps=gates.gate_sources.get(step),
        )
        return version.to_dict() if version.kind else None

    def _gate_steps(self, project: Project, task: Task) -> WorkflowGateSteps:
        """The human-gate steps of a task's workflow, the one it started with (ADR-0053).

        Resolving a project's definitions reads every role and workflow TOML,
        so each project's are read once per request.
        """

        if project.id not in self._definitions:
            try:
                self._definitions[project.id] = project_definitions(self.store, project.id)
            except Exception:  # noqa: BLE001 - a broken definition must not hide tasks
                self._definitions[project.id] = None
        definitions = self._definitions[project.id]
        if definitions is None:
            return UNKNOWN_WORKFLOW
        if project.id not in self._instances:
            self._instances[project.id] = open_task_instances(self.store, project.id)
        return resolve_gate_steps(
            self.store,
            task,
            roles=definitions.roles,
            workflows=definitions.workflows,
            open_instances=self._instances[project.id],
            project=project,
        )

    def _sprint_titles(self, sprint_ids: set[str]) -> dict[str, str]:
        return self.store.sprint_titles(sorted(sprint_ids))


def _latest(*moments: str | None) -> str | None:
    known = [moment for moment in moments if moment]
    return max(known, key=instant_of) if known else None


def foreman_starts_backlog_work(project: Project) -> bool:
    """Whether this project lets Foreman take accepted backlog work on its own (ADR-0028)."""

    return resolve_project_settings(project).task_selection_mode == "autonomous"


def _attention(kind: str, task: Task, since: str) -> _Attention:
    return _Attention(kind, task.project_id, task.sprint_id, since, task.id, task=task)


def _merge_facts(task: Task) -> dict[str, Any] | None:
    """The facts a person is asked to weigh at the merge gate (ADR-0018)."""

    evidence = task.completion_evidence
    if evidence is None:
        return None
    return {
        "tests_status": evidence.tests_status,
        "tested_sha": evidence.tested_sha,
        "review_outcome": evidence.review_outcome,
        "reviewed_sha": evidence.reviewed_sha,
        "head_sha": evidence.head_sha,
        "proof_status": evidence.proof_status,
    }


def _serialize_milestone(row: MilestoneRow) -> dict[str, Any]:
    return {
        "kind": row.kind,
        "at": row.at,
        "project_id": row.project_id,
        "project_name": row.project_name,
        "sprint_id": row.sprint_id,
        "sprint_title": row.sprint_title,
        "actor": row.actor,
        "merged_count": row.merged_count if row.kind == "sprint_finished" else None,
        "detail": row.detail,
        # A finished sprint's tag, or why there is none (ADR-0036, ADR-0037).
        "checkpoint": row.checkpoint,
    }


class WorkspaceService(Service):
    """The workspace's reads: every project at once, what needs a person, milestones."""

    def get_workspace(self) -> dict[str, Any]:
        """Return every project's card for the workspace page."""

        return WorkspaceReader(self.store, now=self._now(), person=self.person).workspace()

    def spend_since(self, moments: Sequence[str]) -> dict[str, Any]:
        """What the steps that ended since each moment cost, in the projects the person sees."""

        projects = None
        if self.person is not None and not self.person.is_administrator:
            projects = [project.id for project in self._visible_projects()]
        spend = []
        for moment in moments:
            if parse_time(moment) is None:
                raise InvalidRequestError(f"since: {moment!r} is not a time.")
            spend.append({"since": moment, "cost_usd": self.store.spend_since(moment, projects=projects)})
        return {"spend": spend}

    def list_needs_you(
        self, *, project_id: str | None = None, sprint_id: str | None = None, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        """Return what is waiting for a person, newest first, across projects, in one or in one sprint."""

        if sprint_id is not None:
            project_id = self._require_sprint(sprint_id).project_id
        elif project_id is not None:
            self._require_project(project_id)
        return WorkspaceReader(self.store, now=self._now(), person=self.person).needs_you(
            project_id=project_id, sprint_id=sprint_id, limit=limit, offset=offset
        )

    def list_milestones(
        self,
        *,
        project_id: str | None = None,
        kinds: Sequence[str] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return milestones, newest first, across projects or in one."""

        if project_id is not None:
            self._require_project(project_id)
        unknown = sorted(set(kinds or ()) - set(MILESTONE_KINDS))
        if unknown:
            raise InvalidRequestError(
                f"kind: unknown {', '.join(unknown)}; expected {', '.join(MILESTONE_KINDS)}."
            )
        return WorkspaceReader(self.store, now=self._now(), person=self.person).milestones(
            project_id=project_id,
            kinds=list(kinds) if kinds else None,
            limit=limit,
            offset=offset,
        )

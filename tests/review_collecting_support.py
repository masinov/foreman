"""What the tests of collecting a review's findings share: scripted agents, a project, a repository."""

from __future__ import annotations

import json
import psycopg
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from foreman.definitions.workflows import load_workflow_text
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.review_findings import ReviewFindings
from foreman.history.records import RunRecords
from foreman.mutations import Mutations
from foreman.notifications.delivery import NotificationDispatcher
from foreman.runner.base import AgentEvent
from foreman.store import ForemanStore
from foreman.store import base as store_base

from engine_support import DEV_REPORT, SEEDED_CRITERIA, OrchestratorTestCase, ScriptedNativeRunner, scripted_review


def verdict(decision: str, findings) -> str:
    record = {
        "criteria": [{"criterion": SEEDED_CRITERIA, "status": "judgement", "evidence": "scripted",
                      "ran": [], "read": [], "from_report": False}],
        "findings": [{"severity": s, "finding": t} for s, t in findings],
    }
    return "```foreman-record\n" + json.dumps(record) + "\n```\n" + decision


def message(text: str) -> AgentEvent:
    return AgentEvent("agent.message", payload={"text": text, "phase": "result"})


def completed(session: str = "s") -> AgentEvent:
    return AgentEvent("agent.completed", payload={"session_id": session, "cost_usd": 0.0})


def failing_commits(count: int, *, skip: int = 0):
    """Fail the next ``count`` commits, as a full disk does: the transaction stays open.

    ``skip`` lets that many commits of an atomic block through first: saving an
    event is one (it holds its own write transaction, so a number is taken and
    written together).
    """

    left = {"n": count, "skip": skip}

    def commit(self_):
        if self_._atomic and left["skip"] > 0:
            left["skip"] -= 1
        elif self_._atomic and left["n"] > 0:
            left["n"] -= 1
            raise psycopg.OperationalError("database or disk is full")
        return self_._raw.commit()

    return mock.patch.object(store_base._Connection, "commit", commit, create=True)


def verdict_run(task: Task, run_id: str, role: str, step: str, at: str, text: str,
                outcome: str = "approve", **fields) -> Run:
    """A completed run holding a verdict with one S3 finding."""

    return Run(
        id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
        agent_backend="claude_code", status="completed", outcome=outcome, commit_sha=f"c-{run_id}",
        record={"kind": "review_verdict", "fields": {
            "criteria": [], "findings": [{"severity": "S3", "finding": text}]}},
        created_at=at, completed_at=at, **fields,
    )


def work_run(task: Task, run_id: str, role: str, step: str, at: str) -> Run:
    return Run(id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
               agent_backend="claude_code", status="completed", outcome="done", created_at=at,
               completed_at=at)


class StoreCase(unittest.TestCase):
    """A store with a project, and a task that merged with one review's findings."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = self.new_database()
        self.store = ForemanStore(self.db)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.store.save_project(
            Project(id="p1", name="P", repo_path=tmp.name, workflow_id="development"))
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.collector = ReviewFindings(self.store, RunRecords(self.store, NotificationDispatcher(self.store)))
        self.person = Mutations(self.store, via="cli", actor="ada", role="human")

    def merged(self, n: int = 1, findings=(("S3", "Kept"),)) -> Task:
        at, later = f"2026-11-{n:02d}T00:00:00Z", f"2026-11-{n:02d}T01:00:00Z"
        task = self.store.save_task(Task(id=f"t{n}", sprint_id="s1", project_id="p1", title=f"T{n}",
                                         status="done", created_at=at))
        self.store.save_run(Run(
            id=f"rv{n}", task_id=task.id, project_id="p1", role_id="code_reviewer", workflow_step="review",
            agent_backend="claude_code", status="completed", outcome="approve",
            record={"kind": "review_verdict", "fields": {
                "criteria": [], "findings": [{"severity": s, "finding": t} for s, t in findings]}},
            created_at=at, completed_at=at))
        self.store.save_run(Run(id=f"mr{n}", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at=later, completed_at=later))
        self.store.save_event(Event(id=f"me{n}", run_id=f"mr{n}", task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp=later, payload={"sha": "m"}))
        return task

    def lines(self, event_type: str) -> list[Event]:
        return [e for e in self.store.list_events(project_id="p1") if e.event_type == event_type]


class EngineCase(OrchestratorTestCase):
    """The engine over a real repository, with scripted agents."""

    def setUp(self) -> None:
        self.repo_path, self.db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.write_text(self.repo_path / "docs" / "notes.md", "base\n")
        self.commit_all(self.repo_path, "docs: base")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()

    def seed(self, workflow_id: str = "development", workflow_toml: str | None = None, **settings) -> Task:
        """Seed the project; ``workflow_toml`` is a workflow of its own, in place of a shipped one."""

        if workflow_toml is not None:
            custom = load_workflow_text(workflow_toml, "test", available_role_ids=set(self.roles))
            self.workflows = {**self.workflows, custom.id: custom}
            workflow_id = custom.id
        project, _, task = self.seed_project(self.store, repo_path=self.repo_path, workflow_id=workflow_id)
        project.settings["completion_guard_enabled"] = False
        project.settings.update(settings)
        self.project = self.store.save_project(project)
        return task

    def developer(self, text: str = "branch\n"):
        def handler(config):
            tree = Path(config.working_dir)
            self.write_text(tree / "docs" / "notes.md", text)
            self.write_text(tree / "ready.txt", "ready\n")
            self.commit_all(tree, "docs: update")
            return (message("Did it.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))
        return handler

    def reviewer(self, findings, decision: str = "APPROVE", *, reads: bool = False):
        read = (AgentEvent("agent.tool_use", payload={"tool": "Read", "input": {}}),) if reads else ()
        return lambda config: (*read, *scripted_review(config, verdict(decision, findings)), completed("rev"))

    def orchestrator(self, handlers, roles=None) -> ForemanOrchestrator:
        return ForemanOrchestrator(self.store, roles=roles or self.roles, workflows=self.workflows,
                                   agent_runners={"claude_code": ScriptedNativeRunner(handlers)})

    def collected(self) -> dict[str, str | None]:
        """Each finding collected, by title, with the commit it names."""

        return {f.title: f.found_commit for f in self.store.list_findings(self.project.id)}

    def commit_of(self, step: str, outcome: str | None = None, nth: int = 0) -> str | None:
        """The commit the ``nth`` run of a step (with the outcome, when given) left."""

        runs = [r for r in self.store.list_runs(task_id="task-1")
                if r.workflow_step == step and (outcome is None or r.outcome == outcome)]
        return runs[nth].commit_sha

    def head(self) -> str:
        return self.git(self.repo_path, "rev-parse", self.store.get_task("task-1").branch_name).stdout.strip()

    def events(self, event_type: str, task_id: str = "task-1") -> list[Event]:
        return [e for e in self.store.list_events(task_id=task_id) if e.event_type == event_type]

"""The machines that run steps: this server and its workers, and what each runs now.

What the dashboard's home and a project's Overview show beside the work. A
worker's own page (``services/workers.py``) is an administrator's; who works
for a project is known to its members, as its resources are.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..domain.models import Run
from ..domain.workers import Worker, WorkerStep
from ..engine.control import describe_engine
from .base import Service


class MachineService(Service):
    """The server and the workers, over every project the person sees or for one."""

    def list_machines(self, project_id: str | None = None) -> dict[str, Any]:
        """The server first, then the workers by name, each with the steps it runs now.

        With ``project_id``, the workers that may serve it. A step of a project
        that is not asked about, or that the person does not see, is counted
        and not named: the machine is busy with it.
        """

        if project_id is not None:
            projects = [self._require_project(project_id)]
        else:
            projects = self._visible_projects()
        shown = {project.id for project in projects}
        steps: dict[str, list[WorkerStep]] = {}
        on_workers: set[str | None] = set()
        for step in self.store.running_worker_steps():
            steps.setdefault(step.worker_id or "", []).append(step)
            on_workers.update({step.task_id, step.instance_id})
        on_workers.discard(None)
        here = [
            run
            for run in self.store.list_runs(status="running")
            if (run.task_id or run.instance_id) not in on_workers
        ]
        now = self._now()
        server = {
            "kind": "server",
            "name": None,
            # Whether an engine runs one of the projects from here.
            "working": any(describe_engine(self.store, project.id, now=now).resident for project in projects),
            "last_seen_at": None,
            "steps": [self._step(run, named=run.project_id in shown) for run in here],
        }
        workers = [
            {
                "kind": "worker",
                "name": worker.name,
                "working": True,
                "last_seen_at": worker.last_seen_at,
                "steps": [self._step(step, named=step.project_id in shown) for step in steps.get(worker.id, [])],
            }
            for worker in self.store.list_workers()
            if worker.is_enrolled and worker.revoked_at is None and _serves(worker, shown)
        ]
        return {"machines": [server, *workers]}

    def _step(self, step: Run | WorkerStep, *, named: bool = True) -> dict[str, Any]:
        task = self.store.get_task(step.task_id) if named and step.task_id else None
        name = step.workflow_step if isinstance(step, Run) else None
        return {
            "project_id": step.project_id if named else None,
            "task_id": task.id if task else None,
            "task_key": task.task_key if task else None,
            "step": (name or (task.workflow_current_step if task else None)) if named else None,
        }


def _serves(worker: Worker, projects: Sequence[str] | set[str]) -> bool:
    return not worker.project_ids or bool(set(worker.project_ids) & set(projects))

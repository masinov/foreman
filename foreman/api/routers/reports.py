"""Terminal reports served over the HTTP API (ADR-0047 §2, ADR-0032).

Each route calls ``ReportService`` directly so ``foreman status``, ``board``,
``cost``, ``history``, ``transcript``, ``projects``, ``project``, ``sprint list``,
``task list``, ``task show`` and ``engine status`` return the exact same
document over the API as against a local store, respecting project visibility.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from ..context import ApiContext


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for terminal reports, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/reports/status")
    def report_status() -> dict[str, Any]:
        return with_api(lambda api: api.reports.status())

    @router.get("/reports/projects")
    def report_projects() -> dict[str, Any]:
        return with_api(lambda api: api.reports.projects())

    @router.get("/projects/{project_id}/report")
    def report_project(project_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.reports.project(project_id))

    @router.get("/projects/{project_id}/sprints/report")
    def report_sprints(project_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.reports.sprints(project_id))

    @router.get("/projects/{project_id}/tasks")
    def report_tasks(
        project_id: str,
        sprint: str | None = None,
        rests_on: str | None = None,
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.reports.tasks(project_id, sprint_id=sprint, rests_on=rests_on)
        )

    @router.get("/projects/{project_id}/board")
    def report_board(project_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.reports.board(project_id))

    @router.get("/projects/{project_id}/cost")
    def report_cost(project_id: str, sprint: str | None = None) -> dict[str, Any]:
        return with_api(lambda api: api.reports.cost(project_id, sprint_id=sprint))

    @router.get("/projects/{project_id}/engine/status")
    def report_engine(
        project_id: str,
        limit: int = Query(default=10, ge=1, le=200),
    ) -> dict[str, Any]:
        return with_api(lambda api: api.reports.engine(project_id, command_limit=limit))

    @router.get("/tasks/{task_id}/history")
    def report_task_history(task_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.reports.history(task_id))

    @router.get("/runs/{run_id}/transcript")
    def report_run_transcript(run_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.reports.transcript(run_id))

    return router

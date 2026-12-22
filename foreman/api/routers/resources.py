"""The registry of resources (ADR-0051 decision 9): reads only.

The server's and the workers' resources are host-level (ADR-0017), and a
project's are changed with its settings at the terminal for now, so no route
changes one. ``GET /resources`` is an administrator's whole registry; a
project's people read what their project may use.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ...mutations.authority import NotAllowed
from ...services import resources as resource_reads
from ..context import ACTING_PERSON, ApiContext


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()

    @router.get("/resources")
    def list_resources(
        worker: str | None = None,
        server_only: bool = False,
    ) -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator sees the server's whole registry of resources.")
        return ctx.with_store(
            lambda store: resource_reads.list_resources(
                store, worker_name=worker, server_only=server_only
            )
        )

    @router.get("/resources/{resource_name}")
    def show_resource(resource_name: str, worker: str | None = None) -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator sees the server's whole registry of resources.")
        return ctx.with_store(
            lambda store: resource_reads.show_resource(
                store, resource_name, worker_name=worker
            )
        )

    @router.get("/projects/{project_id}/resources")
    def list_project_resources(project_id: str) -> dict[str, Any]:
        return ctx.with_store(
            lambda store: resource_reads.list_resources(store, project_id=project_id)
        )

    @router.get("/projects/{project_id}/resources/{resource_name}")
    def show_project_resource(project_id: str, resource_name: str) -> dict[str, Any]:
        return ctx.with_store(
            lambda store: resource_reads.show_resource(
                store, resource_name, project_id=project_id
            )
        )

    return router

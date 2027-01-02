"""What CI says of a project's default branch, and a person putting a failure aside (ADR ci-on-the-default-branch)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ...services.ci import COMMITS_SHOWN
from ..context import MAX_PAGE_LIMIT, ApiContext
from ..schemas import CiAside, body_as


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/projects/{project_id}/ci")
    def read_ci(
        project_id: str, limit: int = Query(default=COMMITS_SHOWN, ge=1, le=MAX_PAGE_LIMIT)
    ) -> dict[str, Any]:
        """Whether CI passes on the default branch, the failures that wait, and the last commits."""
        return with_api(lambda api: api.ci.read(project_id, limit=limit))

    @router.post("/projects/{project_id}/ci/aside")
    def put_ci_aside(project_id: str, body: CiAside = Depends(body_as(CiAside))) -> dict[str, Any]:
        """Put the failures aside, up to the commit the person saw."""
        return with_api(lambda api: api.ci.put_aside(project_id, commit=body.commit, reason=body.reason))

    return router

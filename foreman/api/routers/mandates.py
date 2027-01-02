"""The manager put in charge of a project: who, for what, until when, and what it decided (ADR manager-in-charge)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ...services.mandates import DECISIONS_SHOWN
from ..context import MAX_PAGE_LIMIT, ApiContext
from ..schemas import MandateChange, MandateEnd, MandateGive, body_as


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/projects/{project_id}/mandate")
    def read_mandate(
        project_id: str, limit: int = Query(default=DECISIONS_SHOWN, ge=1, le=MAX_PAGE_LIMIT)
    ) -> dict[str, Any]:
        return with_api(lambda api: api.mandates.read(project_id, limit=limit))

    @router.post("/projects/{project_id}/mandate", status_code=201)
    def give_mandate(project_id: str, body: MandateGive = Depends(body_as(MandateGive))) -> dict[str, Any]:
        return with_api(
            lambda api: api.mandates.give(
                project_id,
                goal=body.goal,
                sprint_ids=body.sprint_ids,
                until=body.until,
                daily_limit_usd=body.daily_limit_usd,
            )
        )

    @router.patch("/projects/{project_id}/mandate")
    def change_mandate(
        project_id: str, body: MandateChange = Depends(body_as(MandateChange))
    ) -> dict[str, Any]:
        changes = body.model_dump(exclude_unset=True)
        return with_api(lambda api: api.mandates.change(project_id, changes))

    @router.post("/projects/{project_id}/mandate/end")
    def end_mandate(project_id: str, body: MandateEnd = Depends(body_as(MandateEnd))) -> dict[str, Any]:
        return with_api(lambda api: api.mandates.end(project_id, reason=body.reason))

    return router

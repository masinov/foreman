"""Notes for whoever works next (ADR-0053 decision 7): a project's list, one note, and a person writing one.

The routes sit under the project, like the findings', and open with the
dashboard's credential. Only a person writes a note here, kept from the
start; the mutation layer refuses anyone else whatever the route. An agent
writes one by a signal.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ..context import ApiContext, split_values
from ..schemas import NoteAdd, body_as


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/projects/{project_id}/notes")
    def list_notes(
        project_id: str,
        state: list[str] = Query(default=[]),
        about: list[str] = Query(default=[]),
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.notes.list_notes(
                project_id, states=split_values(state), about=split_values(about)
            )
        )

    @router.post("/projects/{project_id}/notes", status_code=201)
    def add_note(project_id: str, body: NoteAdd = Depends(body_as(NoteAdd))) -> dict[str, Any]:
        return with_api(
            lambda api: api.notes.add_note(
                project_id,
                text=body.text,
                about=body.about,
                until=body.until,
                kept_for=body.kept_for,
                requested_by=body.requested_by,
            )
        )

    @router.get("/projects/{project_id}/notes/{note}")
    def get_note(project_id: str, note: str) -> dict[str, Any]:
        return with_api(lambda api: api.notes.get_note(project_id, note))

    return router

"""Workspace settings: this machine, runners, API tokens and notification channels."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ...services import access
from ..context import ACTING_PERSON, ApiContext
from ..schemas import ChannelCreate, TokenCreate, body_as


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_store = ctx.with_store

    @router.get("/machine")
    def get_machine(request: Request) -> dict[str, Any]:
        # The address is the one this request used, so it is what a person
        # would type to come back.
        return access.describe_machine(
            db_path=ctx.db_path, address=str(request.base_url)
        )

    @router.get("/runners")
    def get_runners() -> dict[str, Any]:
        return with_store(access.describe_runner_backends)

    @router.get("/tokens")
    def list_tokens() -> dict[str, Any]:
        return with_store(lambda store: access.list_tokens(store, ACTING_PERSON.get()))

    @router.get("/projects/{project_id}/tokens")
    def list_project_tokens(project_id: str) -> dict[str, Any]:
        return with_store(lambda store: access.project_tokens(store, project_id))

    @router.post("/projects/{project_id}/tokens")
    def create_token(project_id: str, body: TokenCreate = Depends(body_as(TokenCreate))) -> dict[str, Any]:
        return with_store(
            lambda store: access.create_token(
                store,
                project_id,
                name=body.name,
                scopes=body.scopes,
                person=ACTING_PERSON.get(),
                responsible=body.responsible,
            )
        )

    @router.post("/tokens/{token_id}/revoke")
    def revoke_token(token_id: str) -> dict[str, Any]:
        return with_store(lambda store: access.revoke_token(store, token_id, ACTING_PERSON.get()))

    @router.get("/notification-channels")
    def list_channels() -> dict[str, Any]:
        return with_store(lambda store: access.list_channels(store, ACTING_PERSON.get()))

    @router.get("/projects/{project_id}/notification-channels")
    def list_project_channels(project_id: str) -> dict[str, Any]:
        return with_store(lambda store: access.project_channels(store, project_id))

    @router.get("/projects/{project_id}/notification-deliveries")
    def list_project_deliveries(
        project_id: str,
        status: str | None = None,
        limit: int | None = Query(default=None, ge=1, le=500),
    ) -> dict[str, Any]:
        return with_store(
            lambda store: access.project_deliveries(
                store, project_id, status=status, limit=limit
            )
        )

    @router.post("/projects/{project_id}/notification-channels")
    def create_channel(
        project_id: str, body: ChannelCreate = Depends(body_as(ChannelCreate))
    ) -> dict[str, Any]:
        return with_store(
            lambda store: access.create_channel(
                store,
                project_id,
                name=body.name,
                url=body.url,
                kind=body.kind,
                headers=body.headers,
                secret_env=body.secret_env,
                person=ACTING_PERSON.get(),
            )
        )

    @router.post("/notification-channels/{channel_id}/test")
    def test_channel(channel_id: str) -> dict[str, Any]:
        return with_store(lambda store: access.test_channel(store, channel_id, ACTING_PERSON.get()))

    @router.delete("/notification-channels/{channel_id}")
    def delete_channel(channel_id: str) -> dict[str, Any]:
        return with_store(lambda store: access.delete_channel(store, channel_id, ACTING_PERSON.get()))

    return router

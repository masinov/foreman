"""Signing in and out, one-time password links, and the accounts an administrator manages."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ...mutations import people as changes
from ...services import people
from ..context import ApiContext
from ..schemas import (
    AdministratorSet,
    MemberAdd,
    MemberRole,
    PasswordSet,
    PersonCreate,
    SignIn,
    body_as,
)
from ..sessions import (
    clear_session_cookie,
    presented_session,
    set_session_cookie,
    signed_in_person,
)


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_store = ctx.with_store

    def _signed_in(request: Request, result: changes.SignedIn) -> JSONResponse:
        response = JSONResponse(people.describe_session(result.person))
        set_session_cookie(response, request, result.secret)
        return response

    @router.post("/auth/sign-in")
    def sign_in(request: Request, body: SignIn = Depends(body_as(SignIn))) -> JSONResponse:
        return _signed_in(
            request, with_store(lambda store: people.sign_in(store, body.login, body.password))
        )

    @router.post("/auth/sign-out")
    def sign_out(request: Request) -> JSONResponse:
        secret = presented_session(request)
        if secret:
            with_store(lambda store: changes.sign_out(store, secret))
        response = JSONResponse({"signed_out": True})
        clear_session_cookie(response, request)
        return response

    @router.get("/auth/password-links/{secret}")
    def describe_link(secret: str) -> dict[str, Any]:
        return with_store(lambda store: people.describe_link(store, secret))

    @router.post("/auth/password-links/{secret}")
    def use_link(
        secret: str, request: Request, body: PasswordSet = Depends(body_as(PasswordSet))
    ) -> JSONResponse:
        return _signed_in(
            request,
            with_store(lambda store: people.set_password_with_link(store, secret, body.password)),
        )

    @router.get("/session")
    def get_session(request: Request) -> dict[str, Any]:
        return people.describe_session(signed_in_person(request))

    @router.get("/people")
    def list_people(request: Request) -> dict[str, Any]:
        people.require_administrator(signed_in_person(request))
        return with_store(people.list_people)

    @router.post("/people")
    def add_person(
        request: Request, body: PersonCreate = Depends(body_as(PersonCreate))
    ) -> dict[str, Any]:
        actor = signed_in_person(request)
        people.require_administrator(actor)
        return with_store(
            lambda store: people.add_person(
                store,
                login=body.login,
                name=body.name,
                administrator=body.is_administrator,
                actor=people.actor_of(actor),
            )
        )

    @router.post("/people/{person_id}/reset-password")
    def reset_password(person_id: str, request: Request) -> dict[str, Any]:
        actor = signed_in_person(request)
        people.require_administrator(actor)
        return with_store(
            lambda store: people.reset_password(store, person_id, actor=people.actor_of(actor))
        )

    @router.post("/people/{person_id}/disable")
    def disable(person_id: str, request: Request) -> dict[str, Any]:
        people.require_administrator(signed_in_person(request))
        return with_store(lambda store: people.set_disabled(store, person_id, True))

    @router.post("/people/{person_id}/enable")
    def enable(person_id: str, request: Request) -> dict[str, Any]:
        people.require_administrator(signed_in_person(request))
        return with_store(lambda store: people.set_disabled(store, person_id, False))

    @router.post("/people/{person_id}/administrator")
    def administrator(
        person_id: str,
        request: Request,
        body: AdministratorSet = Depends(body_as(AdministratorSet)),
    ) -> dict[str, Any]:
        actor = signed_in_person(request)
        people.require_administrator(actor)
        return with_store(
            lambda store: people.set_administrator(
                store, person_id, body.is_administrator, actor=people.actor_of(actor)
            )
        )

    @router.get("/projects/{project_id}/members")
    def list_members(project_id: str) -> dict[str, Any]:
        return ctx.with_api(lambda api: api.members.list_members(project_id))

    @router.post("/projects/{project_id}/members")
    def add_member(
        project_id: str, body: MemberAdd = Depends(body_as(MemberAdd))
    ) -> dict[str, Any]:
        return ctx.with_api(
            lambda api: api.members.add_member(project_id, login=body.login, role=body.role)
        )

    @router.patch("/projects/{project_id}/members/{person_id}")
    def set_member_role(
        project_id: str, person_id: str, body: MemberRole = Depends(body_as(MemberRole))
    ) -> dict[str, Any]:
        return ctx.with_api(
            lambda api: api.members.set_role(project_id, person_id, role=body.role)
        )

    @router.delete("/projects/{project_id}/members/{person_id}")
    def remove_member(project_id: str, person_id: str) -> dict[str, Any]:
        return ctx.with_api(lambda api: api.members.remove_member(project_id, person_id))

    return router

"""The model gateway (ADR-0047 section 7): a relay to a model's API that holds the key.

``/gateway/{provider}/...`` takes the gateway credential of a running step,
which a worker gives its agent's harness, and never a person's session. The
request is sent on to the provider with the server's key in place of the
credential, and the answer is passed back as it arrives. The tokens it
reports are counted for the step's task on the way through.

Errors of the relay itself are written the way the provider writes its own,
so the harness shows them as it shows any other.

``GET /gateway`` is an administrator's: which providers the server holds a
key for, and what was counted.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ...domain.gateway import (
    MAX_REQUEST_BYTES,
    PROVIDERS,
    ModelUsage,
    UsageMeter,
    Upstream,
    looks_like_gateway_token,
    upstream_of,
)
from ...domain.workers import WorkerStep
from ...mutations import workers
from ...mutations.authority import NotAllowed
from ...services import gateway as gateway_reads
from ..context import ACTING_PERSON, ApiContext, open_store

_LOGGER = logging.getLogger("foreman.gateway")

#: Request headers sent on as they came. The credential, cookies and the
#: connection's own headers are not among them.
_FORWARDED_REQUEST_HEADERS = ("content-type", "accept", "user-agent", "x-app")
_FORWARDED_REQUEST_PREFIXES = ("anthropic-", "x-stainless-", "x-claude-")
#: Answer headers passed back. The body's length and coding are the
#: connection's own and are set again here.
_DROPPED_RESPONSE_HEADERS = frozenset(
    {
        "content-length", "transfer-encoding", "connection", "keep-alive", "set-cookie",
        "server", "date", "via", "alt-svc", "strict-transport-security",
    }
)  # fmt: skip

#: A model can think for a long time before its first byte, and between two.
_TIMEOUT = httpx.Timeout(900.0, connect=20.0, pool=20.0)


def gateway_token_of(request: Request) -> str | None:
    """The gateway credential a harness presents: a bearer token, or the provider's key header."""

    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    key = request.headers.get("x-api-key")
    return key.strip() if key else None


def gateway_error(status: int, kind: str, message: str) -> JSONResponse:
    """An error of the relay, in the shape a model's API gives its own."""

    return JSONResponse(
        {"type": "error", "error": {"type": kind, "message": message}}, status_code=status
    )


def _client(request: Request) -> httpx.AsyncClient:
    """The one connection pool the relay's requests share."""

    state = request.app.state
    client = getattr(state, "gateway_client", None)
    if client is None:
        client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            follow_redirects=False,
            # A test, or an operator's own stand-in for a provider.
            transport=getattr(state, "gateway_transport", None),
        )
        state.gateway_client = client
        request.app.router.on_shutdown.append(client.aclose)
    return client


def _upstream_headers(request: Request, upstream: Upstream) -> dict[str, str]:
    headers = {
        name: value
        for name, value in request.headers.items()
        if name in _FORWARDED_REQUEST_HEADERS or name.startswith(_FORWARDED_REQUEST_PREFIXES)
    }
    headers["x-api-key"] = upstream.api_key
    # The answer is read on its way through, so it is asked for as it is.
    headers["accept-encoding"] = "identity"
    return headers


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()

    def _step(token: str | None) -> WorkerStep | None:
        with open_store(ctx.db_path) as store:
            return workers.step_of_gateway_token(store, token)

    def _count(step: WorkerStep, provider: str, usage: ModelUsage) -> None:
        with open_store(ctx.db_path) as store:
            workers.record_gateway_usage(store, step, provider, usage)

    @router.get("/gateway")
    def status() -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator sees the server's model gateway.")
        return ctx.with_store(gateway_reads.gateway_status)

    @router.get("/gateway-usage")
    def usage(project_id: str | None = None) -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator sees the server's model gateway.")
        return ctx.with_store(
            lambda store: gateway_reads.gateway_usage(store, project_id=project_id)
        )

    @router.api_route(
        "/gateway/{provider}/{upstream_path:path}",
        methods=["GET", "POST", "HEAD"],
        include_in_schema=False,
    )
    async def relay(provider: str, upstream_path: str, request: Request) -> Response:
        known = PROVIDERS.get(provider)
        if known is None or not known.allows(request.method, upstream_path):
            return gateway_error(
                404, "not_found_error", "Foreman's gateway does not relay this route."
            )
        token = gateway_token_of(request)
        step = (
            await run_in_threadpool(_step, token) if looks_like_gateway_token(token) else None
        )
        if step is None:
            return gateway_error(
                401,
                "authentication_error",
                "Foreman's gateway does not know this credential: its step ended, was "
                "stopped, or its worker stopped answering.",
            )
        upstream = upstream_of(known)
        if upstream is None:
            return gateway_error(
                503,
                "api_error",
                f"Foreman's server holds no key for {provider} "
                f"(`foreman gateway set-key {provider}` on the server).",
            )
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_REQUEST_BYTES:
            return gateway_error(413, "request_too_large", "The request is too large.")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_REQUEST_BYTES:
                return gateway_error(413, "request_too_large", "The request is too large.")

        outgoing = _client(request).build_request(
            request.method,
            f"{upstream.base_url}/{upstream_path.strip('/')}",
            params=request.query_params.multi_items(),
            headers=_upstream_headers(request, upstream),
            content=bytes(body),
        )
        try:
            answer = await _client(request).send(outgoing, stream=True)
        except httpx.HTTPError as exc:
            # The exception's text names the address, never the key.
            _LOGGER.warning("The gateway could not reach %s: %s", provider, type(exc).__name__)
            return gateway_error(
                502,
                "api_error",
                f"Foreman's gateway could not reach {provider} ({type(exc).__name__}).",
            )

        metered = (
            upstream_path.strip("/") == known.metered_path
            and answer.status_code == 200
            and "content-encoding" not in answer.headers
        )
        meter = UsageMeter(answer.headers.get("content-type", "")) if metered else None

        async def passed_on() -> AsyncIterator[bytes]:
            try:
                async for chunk in answer.aiter_raw():
                    if meter is not None:
                        meter.feed(chunk)
                    yield chunk
            finally:
                # Also when the harness went away mid-answer: what was read
                # of it was spent.
                with anyio.CancelScope(shield=True):
                    await answer.aclose()
                    usage = meter.close() if meter is not None else None
                    if usage is not None:
                        try:
                            await run_in_threadpool(_count, step, provider, usage)
                        except Exception:  # noqa: BLE001 - counting never breaks an answer
                            _LOGGER.exception("The gateway could not record a step's tokens.")

        headers = {
            name: value
            for name, value in answer.headers.items()
            if name.lower() not in _DROPPED_RESPONSE_HEADERS
        }
        return StreamingResponse(passed_on(), status_code=answer.status_code, headers=headers)

    return router

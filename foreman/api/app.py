"""FastAPI backend for the Foreman dashboard."""

from __future__ import annotations

import mimetypes
import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import logging

from fastapi import Depends, FastAPI, Request
from starlette.concurrency import run_in_threadpool

from .. import __version__
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .assets import (
    DASHBOARD_ASSETS_DIR,
    DASHBOARD_INDEX_PATH,
    MISSING_BUNDLE_MESSAGE,
    build_frontend_dev_redirect_url,
    dashboard_assets_present,
    normalize_frontend_dev_url,
)
from ..domain.api_tokens import looks_like_api_token
from ..domain.errors import DatabaseCopyError
from ..domain.on_a_copy import COPY_REFUSAL, piece_of_work
from ..domain.gateway import looks_like_gateway_token
from .guard import SAFE_METHODS, browser_request_violation
from ..manager.proposals import MANAGER_SESSION_HEADER
from ..mutations import NotAllowed
from ..domain.people import TOKEN_KIND_PERSONAL, looks_like_personal_token
from ..mutations.people import holder_of_token, person_of_session
from ..mutations.workers import WorkerRefused
from ..domain.workers import looks_like_worker_secret
from ..services.errors import (
    ActionFailedError,
    UnauthenticatedError,
    NotFoundError,
    ForbiddenError,
    InvalidRequestError,
    VersionChangedError,
)
from ..store import ForemanStore
from .context import (
    ACTING_BY_SCRIPT,
    ACTING_PERSON,
    API_PREFIXES,
    TOKEN_HEADER,
    ApiContext,
    DashboardForbiddenError,
    open_store,
    presented_token,
)
from .sessions import (
    CSRF_HEADER,
    PLAIN_HTTP_HOSTS_VARIABLE,
    SIGN_IN_REQUIRED,
    parse_plain_http_hosts,
    presented_session,
)
from .routers import (
    access,
    auth,
    backlog,
    ci,
    engine,
    findings,
    gates,
    gateway,
    holds,
    intake,
    meta,
    notes,
    projects,
    mandates,
    proposals,
    reports,
    resources,
    roles,
    sprints,
    tasks,
    worktrees,
    workers,
)

#: Mounted in this order under every API prefix.
ROUTERS = (
    projects,
    reports,
    intake,
    backlog,
    findings,
    notes,
    mandates,
    ci,
    proposals,
    sprints,
    meta,
    gates,
    engine,
    holds,
    worktrees,
    tasks,
    roles,
    access,
    auth,
    workers,
    resources,
    gateway,
)

_LOGGER = logging.getLogger("foreman.dashboard")

#: A built file whose name carries the digest of what it holds (`index-BgcDtz6v.css`).
_HASHED_ASSET = re.compile(r"-[\w-]{8}\.(?:js|css|woff2)$")


def _error_body(message: str, code: str, field: str | None = None) -> dict[str, str]:
    """The one shape of an API error: a sentence for people, a code for programs.

    ``field`` is added only when the error is about one field of the request.
    """

    body = {"error": message, "code": code}
    if field:
        body["field"] = field
    return body


#: Said to a manager session that asks for a change it may only propose.
MANAGER_SESSION_REFUSAL = (
    "Foreman's manager cannot change project state itself: it reads, and proposes changes to its own project."
)


def _proposes_for(path: str, project_id: str) -> bool:
    """True for ``<api prefix>/projects/<project_id>/proposals``: a manager session's one change."""

    return path in {f"{prefix}/projects/{project_id}/proposals" for prefix in API_PREFIXES}


def _is_intake_path(path: str) -> bool:
    """True for ``<api prefix>/projects/{id}/intake`` and nothing else.

    Project ids are opaque but never contain a slash, so the segment count is
    an exact test rather than a prefix guess. Every prefix the API is served
    under is recognised, longest first, so ``/api/v1/...`` is not mistaken
    for a project called ``v1``.
    """

    for prefix in sorted(API_PREFIXES, key=len, reverse=True):
        if path.startswith(prefix + "/"):
            parts = path[len(prefix) :].strip("/").split("/")
            return len(parts) == 3 and parts[0] == "projects" and parts[2] == "intake"
    return False


#: Routes a person reaches before they are signed in: signing in and out, and
#: the one-time link that sets a password.
_OPEN_ROUTES = (
    "auth/sign-in",
    "auth/sign-out",
    "auth/password-links/",
    # The command line starts its sign-in and asks for its token before it has one.
    "auth/device",
    "auth/device/token",
)


def _is_worker_path(path: str) -> bool:
    """True for the worker protocol's routes, ``<api prefix>/worker/...``."""

    for prefix in sorted(API_PREFIXES, key=len, reverse=True):
        if path.startswith(prefix + "/"):
            return path[len(prefix) :].startswith("/worker/")
    return False


def _is_gateway_path(path: str) -> bool:
    """True for the model gateway's relay, ``<api prefix>/gateway/<provider>/...``.

    ``<api prefix>/gateway`` itself is an administrator's page and is not one.
    """

    for prefix in sorted(API_PREFIXES, key=len, reverse=True):
        if path.startswith(prefix + "/"):
            return path[len(prefix) :].startswith("/gateway/")
    return False


def _needs_no_session(path: str) -> bool:
    for prefix in sorted(API_PREFIXES, key=len, reverse=True):
        if path.startswith(prefix + "/"):
            rest = path[len(prefix) + 1 :]
            return any(rest == route or (route.endswith("/") and rest.startswith(route)) for route in _OPEN_ROUTES)
    return False


def create_dashboard_app(
    db_path: str,
    *,
    frontend_mode: str = "dist",
    frontend_dev_url: str | None = None,
    allowed_origins: tuple[str, ...] | list[str] = (),
    manager_enabled: bool = True,
    trusted_hosts: tuple[str, ...] | list[str] | None = None,
    plain_http_hosts: Iterable[str] = (),
) -> FastAPI:
    """Create the FastAPI application used for dashboard delivery.

    Every ``/api`` route needs a signed-in person's session (ADR-0050), except
    signing in, the one-time password link, and intake, which takes a project
    API token. ``allowed_origins`` enables CORS only for the listed origins;
    the shipped frontend is same-origin and needs none. ``manager_enabled``
    gates the manager chat, whose agent session reads the repository and runs
    foreman commands on the server, and must stay off on non-loopback binds
    unless explicitly allowed. ``trusted_hosts`` lists the host names the API
    answers to; the runtime sets it on a loopback bind, so a hostile name
    re-pointed at this machine is refused. ``None`` leaves the ``Host`` header
    unchecked. ``plain_http_hosts`` names the host names, besides this
    machine's, where a person signs in over plain http (``sessions``).
    """

    frontend_dev_url = _checked_frontend_mode(frontend_mode, frontend_dev_url)
    serves_a_copy = _prepare_store(db_path)

    app = FastAPI(
        title="Foreman Dashboard API",
        version=__version__,
        # The generated schema carries no request or response models yet, and
        # these routes sit outside /api, so they would be served without a
        # session. They return with the typed API contract.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.db_path = db_path
    # The one Postgres pool the requests share goes with the dashboard.
    from ..store.postgres import close_shared_pools

    app.router.on_shutdown.append(close_shared_pools)
    app.state.frontend_mode = frontend_mode
    app.state.frontend_dev_url = frontend_dev_url
    app.state.manager_enabled = bool(manager_enabled)
    origins = tuple(origin.strip() for origin in allowed_origins if origin and origin.strip())
    app.state.trusted_hosts = tuple(trusted_hosts) if trusted_hosts is not None else None
    app.state.plain_http_hosts = parse_plain_http_hosts(plain_http_hosts)
    # In dev mode the browser talks to the Vite server, which proxies /api
    # here and forwards its own origin.
    guard_origins = origins + ((frontend_dev_url,) if frontend_mode == "dev" and frontend_dev_url else ())
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(origins),
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", TOKEN_HEADER, CSRF_HEADER],
            allow_credentials=True,
        )

    _add_access_checks(app, db_path, guard_origins)
    _add_error_envelope(app)
    _add_routers(app, db_path, manager_enabled=manager_enabled)
    _add_frontend_routes(app, frontend_mode, frontend_dev_url)
    if serves_a_copy:
        # Added last, so it runs first: whatever answers a request is inside it.
        app.add_middleware(LeavesTheRealRepositories)
    return app


class LeavesTheRealRepositories:
    """A dashboard on a copy of the database: each request is one piece of work on it (``domain/on_a_copy.py``).

    A request something of which was refused is answered with that refusal,
    also when its route caught the error and went on, or failed for it. An
    answer that streams has begun by then: its route refuses before it
    (``routers/meta.py``).
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        begun = said = False
        with piece_of_work(on_a_copy=True) as request:

            async def answer(message: Message) -> None:
                nonlocal begun, said
                if request.refused and not begun:
                    begun = said = True
                    await _copy_refusal(COPY_REFUSAL)(scope, receive, send)
                begun = True
                if not said:
                    await send(message)

            try:
                await self._app(scope, receive, answer)
            except Exception:
                if begun or not request.refused:
                    raise
                await _copy_refusal(COPY_REFUSAL)(scope, receive, send)


def _copy_refusal(message: str) -> JSONResponse:
    return JSONResponse(_error_body(message, DatabaseCopyError.code), status_code=409)


def _checked_frontend_mode(frontend_mode: str, frontend_dev_url: str | None) -> str | None:
    """Refuse an unknown frontend mode; return the dev server's URL, normalised."""

    # The API does not depend on the bundle: it is built, not committed
    # (ADR-0020), so the app starts without it and the shell route says so.
    if frontend_mode == "dist":
        return frontend_dev_url
    if frontend_mode == "dev":
        if frontend_dev_url is None:
            raise RuntimeError("Frontend dev mode requires a frontend dev URL.")
        return normalize_frontend_dev_url(frontend_dev_url)
    raise RuntimeError(
        f"Unsupported dashboard frontend mode: {frontend_mode}. Expected `dist` or `dev`."
    )


def _prepare_store(db_path: str) -> bool:
    """Refuse a database whose schema is not this code's; never migrate it. Whether it is a copy."""

    init_store = ForemanStore(db_path)
    try:
        init_store.check_schema()
        # Manager replies are written by the dashboard process: one still in
        # progress now was left by a dashboard that stopped mid-reply.
        init_store.close_unfinished_meta_replies()
        return init_store.is_copy()
    finally:
        init_store.close()


def _add_access_checks(app: FastAPI, db_path: str, guard_origins: tuple[str, ...]) -> None:
    """Which credential opens which route, and refusing foreign browser requests.

    Starlette runs the middleware added last first, so the browser check
    runs before the credential check.
    """

    def _person_for(secret: str | None):
        if not secret:
            return None
        with open_store(db_path) as store:
            return person_of_session(store, secret)

    def _holder_for(secret: str):
        with open_store(db_path) as store:
            return holder_of_token(store, secret)

    @app.middleware("http")
    async def require_session(request: Request, call_next):
        """Separate the two credentials that can reach ``/api``.

        A person's session opens every route except intake; a project API
        token opens intake and nothing else, so a leaked intake token is never
        a way into the dashboard. The intake route authenticates its own token
        against the database: here it is only decided which credential is
        allowed where. A request that changes something must carry the CSRF
        header as well, signing in included.
        """

        path = request.url.path
        if path.startswith("/api/") and request.method != "OPTIONS":
            managed = request.headers.get(MANAGER_SESSION_HEADER)
            if managed and request.method not in SAFE_METHODS and not _proposes_for(path, managed):
                # A terminal marked as a project's manager reads and proposes
                # for that project, and nothing else, whoever signed it in.
                return JSONResponse(_error_body(MANAGER_SESSION_REFUSAL, "forbidden"), status_code=403)
            presented = presented_token(request)
            if _is_gateway_path(path):
                # The relay takes the gateway credential of a running step
                # (ADR-0047 section 7), which the route checks against the
                # database, and answers in the model API's own shape.
                if not looks_like_gateway_token(gateway.gateway_token_of(request)):
                    return gateway.gateway_error(
                        401,
                        "authentication_error",
                        "Foreman's gateway takes the credential a worker gives its step's agent.",
                    )
            elif looks_like_gateway_token(presented):
                return JSONResponse(
                    _error_body(
                        "Forbidden: a gateway credential is only valid on the model gateway.",
                        "forbidden",
                    ),
                    status_code=403,
                )
            elif _is_worker_path(path):
                # The worker protocol takes a worker's own secrets and never a
                # person's session (ADR-0047 section 4); each route checks
                # the one it needs against the database.
                # Enrolling carries its one-time token in the body.
                if not looks_like_worker_secret(presented) and not path.endswith("/worker/enrol"):
                    return JSONResponse(
                        _error_body(
                            "Unauthorized: this route is a worker's "
                            "(`foreman worker enrol`, `foreman worker run`).",
                            "unauthorized",
                        ),
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
            elif looks_like_worker_secret(presented):
                return JSONResponse(
                    _error_body(
                        "Forbidden: a worker's credential is only valid on the worker routes.",
                        "forbidden",
                    ),
                    status_code=403,
                )
            elif _is_intake_path(path):
                # Intake records which system filed the work, so it takes a
                # project's token and never a person's session.
                if not looks_like_api_token(presented):
                    return JSONResponse(
                        {
                            "error": (
                                "Unauthorized: intake requires a project API token "
                                "(`foreman token create`) as `Authorization: Bearer <token>`."
                            )
                        },
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
            elif looks_like_api_token(presented):
                return JSONResponse(
                    _error_body(
                        "Forbidden: a project API token is only valid on "
                        "POST /api/v1/projects/{id}/intake.",
                        "forbidden",
                    ),
                    status_code=403,
                )
            elif looks_like_personal_token(presented):
                # A person's token: a script's, or the command line's sign-in
                # (ADR-0047 section 3). No browser sends one by itself, so no
                # CSRF header is asked for.
                holder = await run_in_threadpool(_holder_for, presented)
                if holder is None:
                    return JSONResponse(
                        _error_body(
                            "This token is not known, has expired or was revoked.", "unauthorized"
                        ),
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                request.state.person = holder.person
                request.state.credential = "token"
                acting = ACTING_PERSON.set(holder.person)
                script = ACTING_BY_SCRIPT.set(holder.token.kind == TOKEN_KIND_PERSONAL)
                try:
                    return await call_next(request)
                finally:
                    ACTING_BY_SCRIPT.reset(script)
                    ACTING_PERSON.reset(acting)
            else:
                if request.method not in SAFE_METHODS and not request.headers.get(CSRF_HEADER):
                    return JSONResponse(
                        _error_body(
                            f"Forbidden: a request that changes something carries the {CSRF_HEADER} header.",
                            "forbidden",
                        ),
                        status_code=403,
                    )
                if not _needs_no_session(path):
                    person = await run_in_threadpool(_person_for, presented_session(request))
                    if person is None:
                        return JSONResponse(
                            _error_body(SIGN_IN_REQUIRED, "unauthorized"), status_code=401
                        )
                    request.state.person = person
                    # The routes' services are made for this person.
                    acting = ACTING_PERSON.set(person)
                    try:
                        return await call_next(request)
                    finally:
                        ACTING_PERSON.reset(acting)
        return await call_next(request)

    @app.middleware("http")
    async def refuse_foreign_browser_requests(request: Request, call_next):
        """Refuse cross-site and rebinding requests before any credential check.

        Intake is exempt from the origin rules: it is a server-to-server route
        that authenticates its own project API token, which no web page holds.
        """

        path = request.url.path
        if path.startswith("/api/") and request.method != "OPTIONS" and not _is_intake_path(path):
            violation = browser_request_violation(
                method=request.method,
                headers=request.headers,
                trusted_hosts=app.state.trusted_hosts,
                allowed_origins=guard_origins,
            )
            if violation is not None:
                return JSONResponse(_error_body(violation, "forbidden"), status_code=403)
        return await call_next(request)


def _add_error_envelope(app: FastAPI) -> None:
    """Every error inside the API answers with the same envelope (ADR-0019)."""

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> Response:
        # An unknown route or a method the route does not take. Inside the
        # API the body is the same envelope as every other error.
        if not request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return JSONResponse(
            _error_body(str(exc.detail), code),
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(part) for part in first.get("loc", ()) if part != "query")
        message = f"{where}: {first.get('msg', 'invalid value')}" if where else "Invalid request"
        return JSONResponse(_error_body(message, "invalid_request"), status_code=400)

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # A bug. The caller gets the envelope and no internals; the log gets
        # the traceback.
        _LOGGER.error(
            "Unhandled error in %s %s", request.method, request.url.path, exc_info=exc
        )
        return JSONResponse(
            _error_body("Internal error. See the dashboard log.", "internal_error"),
            status_code=500,
        )

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "not_found"), status_code=404)

    @app.exception_handler(InvalidRequestError)
    async def handle_validation(_: Request, exc: InvalidRequestError) -> JSONResponse:
        return JSONResponse(
            _error_body(str(exc), "invalid_request", exc.field), status_code=400
        )

    @app.exception_handler(VersionChangedError)
    async def handle_version_changed(_: Request, exc: VersionChangedError) -> JSONResponse:
        body: dict[str, Any] = _error_body(str(exc), "version_changed")
        body["current"] = exc.current  # type: ignore[assignment]
        return JSONResponse(body, status_code=409)

    @app.exception_handler(ActionFailedError)
    async def handle_action(_: Request, exc: ActionFailedError) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "action_failed"), status_code=500)

    @app.exception_handler(UnauthenticatedError)
    async def handle_auth(_: Request, exc: UnauthenticatedError) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "unauthorized"), status_code=401)

    @app.exception_handler(ForbiddenError)
    async def handle_permission(_: Request, exc: ForbiddenError) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "not_permitted"), status_code=403)

    @app.exception_handler(WorkerRefused)
    async def handle_worker_refused(_: Request, exc: WorkerRefused) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "conflict"), status_code=409)

    @app.exception_handler(DatabaseCopyError)
    async def handle_database_copy(_: Request, exc: DatabaseCopyError) -> JSONResponse:
        return _copy_refusal(str(exc))

    @app.exception_handler(NotAllowed)
    async def handle_not_allowed(_: Request, exc: NotAllowed) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "not_permitted"), status_code=403)

    @app.exception_handler(DashboardForbiddenError)
    async def handle_forbidden(_: Request, exc: DashboardForbiddenError) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "forbidden"), status_code=403)


def _add_routers(app: FastAPI, db_path: str, *, manager_enabled: bool) -> None:
    """Mount every router under every prefix the API is served under."""

    context = ApiContext(db_path=db_path, manager_enabled=bool(manager_enabled))
    for prefix in API_PREFIXES:
        for module in ROUTERS:
            app.include_router(
                module.build_router(context),
                prefix=prefix,
                # Only a project's people see what is in it (ADR-0050 section 2).
                dependencies=[Depends(context.require_visible)],
            )


def _add_frontend_routes(app: FastAPI, frontend_mode: str, frontend_dev_url: str | None) -> None:
    """The dashboard shell and its assets, or redirects to the dev server."""

    def _resolve_asset_path(asset_path: str) -> Path | None:
        candidate = (DASHBOARD_ASSETS_DIR / asset_path).resolve()
        try:
            candidate.relative_to(DASHBOARD_ASSETS_DIR.resolve())
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        return candidate

    @app.get("/", include_in_schema=False)
    async def dashboard_root() -> RedirectResponse:
        if frontend_mode == "dev":
            return RedirectResponse(
                url=build_frontend_dev_redirect_url(frontend_dev_url, "/dashboard")
            )
        return RedirectResponse(url="/dashboard")

    @app.get("/assets/{asset_path:path}", include_in_schema=False)
    async def dashboard_asset(asset_path: str) -> Response:
        if frontend_mode != "dist":
            return Response(status_code=404)
        asset_file = _resolve_asset_path(asset_path)
        if asset_file is None:
            return Response(status_code=404)
        # A font's type is not in every system's list of types.
        if asset_file.suffix == ".woff2":
            media_type = "font/woff2"
        else:
            media_type = mimetypes.guess_type(asset_file.name)[0] or "application/octet-stream"
        # The build puts a digest in a file's name, so what one name holds never
        # changes: the browser keeps it, and text does not change face on each page.
        headers = {"Cache-Control": "public, max-age=31536000, immutable"} if _HASHED_ASSET.search(asset_file.name) else None
        return Response(asset_file.read_bytes(), media_type=media_type, headers=headers)

    @app.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/dashboard/{path:path}", response_class=HTMLResponse, include_in_schema=False)
    async def dashboard_shell(path: str = "") -> Response:
        if frontend_mode == "dev":
            route_path = "/dashboard"
            if path:
                route_path = f"{route_path}/{path}"
            return RedirectResponse(
                url=build_frontend_dev_redirect_url(frontend_dev_url, route_path)
            )
        # Read per request, so a rebuilt bundle is served without a restart.
        if not dashboard_assets_present():
            return HTMLResponse(
                f"<!doctype html><title>Foreman</title><p>{MISSING_BUNDLE_MESSAGE}</p>",
                status_code=503,
            )
        return HTMLResponse(DASHBOARD_INDEX_PATH.read_text(encoding="utf-8"))


def create_dashboard_app_from_env() -> FastAPI:
    """Create the dashboard app from environment for uvicorn reload mode."""

    db_path = os.environ.get("FOREMAN_DASHBOARD_DB_PATH")
    if not db_path:
        raise RuntimeError("FOREMAN_DASHBOARD_DB_PATH is required for dashboard reload mode.")

    frontend_mode = os.environ.get("FOREMAN_DASHBOARD_FRONTEND_MODE", "dist")
    frontend_dev_url = os.environ.get("FOREMAN_DASHBOARD_FRONTEND_DEV_URL")
    allowed_origins = tuple(
        origin for origin in os.environ.get("FOREMAN_DASHBOARD_ALLOWED_ORIGINS", "").split(",") if origin
    )
    manager_enabled = os.environ.get("FOREMAN_DASHBOARD_MANAGER", "1") != "0"
    trusted_hosts_setting = os.environ.get("FOREMAN_DASHBOARD_TRUSTED_HOSTS")
    trusted_hosts = (
        tuple(name for name in trusted_hosts_setting.split(",") if name)
        if trusted_hosts_setting
        else None
    )
    return create_dashboard_app(
        db_path,
        frontend_mode=frontend_mode,
        frontend_dev_url=frontend_dev_url,
        allowed_origins=allowed_origins,
        manager_enabled=manager_enabled,
        trusted_hosts=trusted_hosts,
        plain_http_hosts=(os.environ.get(PLAIN_HTTP_HOSTS_VARIABLE, ""),),
    )

"""Running the dashboard: its bind, its security posture, and the server.

The frontend bundle it serves is ``assets``.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field

from .app import create_dashboard_app
from .assets import normalize_frontend_dev_url, prepare_dashboard_assets
from .guard import trusted_hosts_for_bind
from .sessions import PLAIN_HTTP_HOSTS_VARIABLE, parse_plain_http_hosts
from ..store import ForemanStore, redacted_address


DEFAULT_DASHBOARD_HOST = "localhost"
DEFAULT_DASHBOARD_PORT = 8080
DEFAULT_FRONTEND_DEV_URL = "http://127.0.0.1:5173"

def is_loopback_host(host: str) -> bool:
    """Return whether a bind host only reaches this machine."""

    candidate = host.strip().lower()
    if candidate in {"localhost", "ip6-localhost"}:
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class DashboardSecurity:
    """Resolved security posture for one dashboard process."""

    host: str
    manager_enabled: bool
    notices: tuple[str, ...] = field(default_factory=tuple)
    #: Host names, besides this machine's, signed in to over plain http.
    plain_http_hosts: frozenset[str] = frozenset()


def dashboard_security_policy(
    host: str,
    *,
    allow_remote_manager: bool = False,
    plain_http_hosts: frozenset[str] = frozenset(),
) -> DashboardSecurity:
    """Decide what a bind host is allowed to expose.

    People sign in on any bind (ADR-0050): over HTTPS, and over plain http at
    localhost and at the ``plain_http_hosts`` the operator named
    (docs/adr/new-plain-http-sign-in.md). The manager chat, whose agent
    session reads the repository and runs foreman commands on the server,
    stays loopback-only unless explicitly allowed.
    """

    loopback = is_loopback_host(host)
    notices: list[str] = []
    if plain_http_hosts:
        names = ", ".join(sorted(plain_http_hosts))
        notices.append(
            f"People sign in over plain http at {names}: their passwords and session cookies "
            "cross the network unencrypted, so name only addresses on a network that is itself "
            "encrypted (a VPN) or trusted. Every other address needs HTTPS."
        )
    elif not loopback:
        notices.append(
            f"The dashboard is reachable on {host}. A browser keeps the session cookie only "
            "over HTTPS: put a TLS proxy in front of this address, or, on a VPN or a trusted "
            "network, name the address people open with --plain-http-host. Plain http works "
            "at http://localhost on this machine."
        )
    manager_enabled = loopback or allow_remote_manager
    if not manager_enabled:
        notices.append(
            "Manager chat disabled: its agent session reads the repository and runs foreman commands on this "
            "host, so it is loopback-only unless --allow-remote-manager is passed."
        )
    elif not loopback:
        notices.append(
            "WARNING: the manager chat is enabled on a non-loopback bind; every signed-in "
            "person can start an agent session that reads the project repositories and runs "
            "foreman commands on this host."
        )
    return DashboardSecurity(
        host=host,
        manager_enabled=manager_enabled,
        notices=tuple(notices),
        plain_http_hosts=plain_http_hosts,
    )


def run_dashboard_server(
    db_path: str,
    *,
    host: str = DEFAULT_DASHBOARD_HOST,
    port: int = DEFAULT_DASHBOARD_PORT,
    frontend_mode: str = "dist",
    frontend_dev_url: str = DEFAULT_FRONTEND_DEV_URL,
    reload: bool = False,
    allowed_origins: tuple[str, ...] = (),
    allow_remote_manager: bool = False,
    plain_http_hosts: tuple[str, ...] = (),
) -> None:
    """Run the dashboard web server through the FastAPI backend.

    ``plain_http_hosts`` are host names or IP addresses, each of them or a
    comma-separated list; a value that is not one raises ``ValueError``.
    """

    security = dashboard_security_policy(
        host,
        allow_remote_manager=allow_remote_manager,
        plain_http_hosts=parse_plain_http_hosts(plain_http_hosts),
    )

    try:
        import uvicorn
    except ImportError as exc:
        raise RuntimeError(
            "Dashboard backend dependencies are missing; install FastAPI and uvicorn."
        ) from exc

    with ForemanStore(db_path) as schema_store:
        schema_store.check_schema()
        nobody_yet = not schema_store.list_people()

    if frontend_mode == "dist":
        prepare_dashboard_assets()
    elif frontend_mode == "dev":
        frontend_dev_url = normalize_frontend_dev_url(frontend_dev_url)
    else:
        raise RuntimeError(
            f"Unsupported dashboard frontend mode: {frontend_mode}. Expected `dist` or `dev`."
        )

    if frontend_mode == "dist":
        print(f"Foreman dashboard running at http://{host}:{port}/dashboard")
    else:
        print(f"Foreman dashboard backend running at http://{host}:{port}")
        print(f"Frontend dev server: {frontend_dev_url}/dashboard")
    print(f"Database: {redacted_address(str(db_path))}")
    if nobody_yet:
        print(
            "Nobody can sign in yet. Add the first administrator: "
            "`foreman user add <login> --name \"<name>\" --administrator`."
        )
    for notice in security.notices:
        print(notice)
    print("Press Ctrl+C to stop.")
    # On a loopback bind the names the dashboard answers to are known, so a
    # hostile name re-pointed at this machine is refused. Behind a proxy the
    # public name is the proxy's to check.
    trusted_hosts = trusted_hosts_for_bind(host) if is_loopback_host(host) else None
    if reload:
        os.environ["FOREMAN_DASHBOARD_DB_PATH"] = db_path
        os.environ["FOREMAN_DASHBOARD_FRONTEND_MODE"] = frontend_mode
        os.environ["FOREMAN_DASHBOARD_ALLOWED_ORIGINS"] = ",".join(allowed_origins)
        os.environ["FOREMAN_DASHBOARD_MANAGER"] = "1" if security.manager_enabled else "0"
        os.environ[PLAIN_HTTP_HOSTS_VARIABLE] = ",".join(sorted(security.plain_http_hosts))
        if trusted_hosts is None:
            os.environ.pop("FOREMAN_DASHBOARD_TRUSTED_HOSTS", None)
        else:
            os.environ["FOREMAN_DASHBOARD_TRUSTED_HOSTS"] = ",".join(trusted_hosts)
        if frontend_mode == "dev":
            os.environ["FOREMAN_DASHBOARD_FRONTEND_DEV_URL"] = frontend_dev_url
        else:
            os.environ.pop("FOREMAN_DASHBOARD_FRONTEND_DEV_URL", None)
        app_target = "foreman.api.app:create_dashboard_app_from_env"
        app_kwargs = {"factory": True}
    else:
        app_target = create_dashboard_app(
            db_path,
            frontend_mode=frontend_mode,
            frontend_dev_url=frontend_dev_url if frontend_mode == "dev" else None,
            allowed_origins=allowed_origins,
            manager_enabled=security.manager_enabled,
            trusted_hosts=trusted_hosts,
            plain_http_hosts=security.plain_http_hosts,
        )
        app_kwargs = {}

    uvicorn.run(
        app_target,
        host=host,
        port=port,
        log_level="warning",
        reload=reload,
        **app_kwargs,
    )

"""The model gateway, as a surface shows it (ADR-0047 section 7)."""

from __future__ import annotations

from typing import Any

from ..domain.gateway import PROVIDERS, USAGE_FIELDS, upstream_of
from ..store import ForemanStore


def providers_payload() -> list[dict[str, Any]]:
    """Each provider the gateway can relay to, and whether the server holds its key.

    The key itself is never part of it.
    """

    listing = []
    for name, provider in PROVIDERS.items():
        upstream = upstream_of(provider)
        listing.append(
            {
                "provider": name,
                "configured": upstream is not None,
                "base_url": upstream.base_url if upstream else provider.default_url,
                "key_from": upstream.key_from if upstream else None,
                "backends": list(provider.backends),
            }
        )
    return listing


def _totals(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {
        name: sum(int(row[name]) for row in rows) for name in ("requests", *USAGE_FIELDS)
    }


def gateway_usage(store: ForemanStore, project_id: str | None = None) -> dict[str, Any]:
    """What the gateway counted, for each task and model, the latest first."""

    rows = store.gateway_usage_by_task(project_id)
    return {"project_id": project_id, "usage": rows, "totals": _totals(rows)}


def gateway_status(store: ForemanStore) -> dict[str, Any]:
    """The providers, and the totals of everything counted."""

    return {
        "providers": providers_payload(),
        "totals": _totals(store.gateway_usage_by_task()),
    }

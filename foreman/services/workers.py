"""The server's workers, as a surface shows them (ADR-0047 section 4)."""

from __future__ import annotations

from typing import Any

from ..domain.workers import Worker
from ..store import ForemanStore


def worker_payload(worker: Worker) -> dict[str, Any]:
    """A worker without its secrets."""

    return {
        "id": worker.id,
        "name": worker.name,
        "labels": list(worker.labels),
        "project_ids": list(worker.project_ids),
        "enrolled": worker.is_enrolled,
        "created_by": worker.created_by,
        "created_at": worker.created_at,
        "enrolled_at": worker.enrolled_at,
        "last_seen_at": worker.last_seen_at,
        "revoked_at": worker.revoked_at,
    }


def list_workers(store: ForemanStore) -> dict[str, Any]:
    """Every worker of the server, by name."""

    return {"workers": [worker_payload(worker) for worker in store.list_workers()]}

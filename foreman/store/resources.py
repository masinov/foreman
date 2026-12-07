"""The registry of resources and the server's resources each project names (ADR-0051 decision 9)."""

from __future__ import annotations

from typing import Any

from ..domain.models import Lease
from ..domain.resources import (
    PLACE_PROJECT,
    PLACE_SERVER,
    PLACE_WORKER,
    RESOURCE_LEASE_TYPE,
    Resource,
)
from .base import StoreBase
from .rows import _row_to_lease


def _row_to_resource(row: Any) -> Resource:
    return Resource(
        id=row["id"],
        name=row["name"],
        place=row["place"],
        decided_by=row["decided_by"],
        project_id=row["project_id"],
        worker_id=row["worker_id"],
        holders=int(row["holders"]) if row["holders"] is not None else None,
        manager=row["manager"],
        description=row["description"],
        location=row["location"],
        secret_ref=row["secret_ref"],
        created_by=row["created_by"],
        created_at=row["created_at"],
    )


#: The order a listing gives: the server's, then each project's, then each worker's.
_ORDER = (
    "ORDER BY CASE place WHEN 'server' THEN 0 WHEN 'project' THEN 1 ELSE 2 END, "
    "COALESCE(project_id, ''), COALESCE(worker_id, ''), name"
)


class ResourceStore(StoreBase):
    """Resources at the server, a project or a worker, and what holds them."""

    def save_resource(self, resource: Resource) -> Resource:
        """Insert a resource. A name already taken in its place raises the store's integrity error."""

        def _insert(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO resources (
                    id, name, place, project_id, worker_id, decided_by, holders, manager,
                    description, location, secret_ref, created_by, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    resource.id,
                    resource.name,
                    resource.place,
                    resource.project_id,
                    resource.worker_id,
                    resource.decided_by,
                    resource.holders,
                    resource.manager,
                    resource.description,
                    resource.location,
                    resource.secret_ref,
                    resource.created_by,
                    resource.created_at,
                ),
            )

        self._write(_insert)
        return resource

    def set_resource_holders(self, resource_id: str, holders: int) -> None:
        """Change how many may hold a resource Foreman counts."""

        self._write(
            lambda connection: connection.execute(
                "UPDATE resources SET holders = %s WHERE id = %s AND decided_by = 'foreman'",
                (holders, resource_id),
            )
        )

    def get_resource(self, resource_id: str) -> Resource | None:
        row = self._connection.execute(
            "SELECT * FROM resources WHERE id = %s", (resource_id,)
        ).fetchone()
        return _row_to_resource(row) if row else None

    def find_resource(
        self,
        name: str,
        *,
        project_id: str | None = None,
        worker_id: str | None = None,
    ) -> Resource | None:
        """The resource of that name at the server, or at the project or worker given."""

        if project_id is not None:
            where, params = "place = %s AND project_id = %s", (PLACE_PROJECT, project_id)
        elif worker_id is not None:
            where, params = "place = %s AND worker_id = %s", (PLACE_WORKER, worker_id)
        else:
            where, params = "place = %s", (PLACE_SERVER,)
        row = self._connection.execute(
            f"SELECT * FROM resources WHERE {where} AND name = %s",  # noqa: S608 - fixed clauses
            (*params, name),
        ).fetchone()
        return _row_to_resource(row) if row else None

    def resources_named(self, name: str) -> list[Resource]:
        """Every resource of that name, in any place."""

        rows = self._connection.execute(
            f"SELECT * FROM resources WHERE name = %s {_ORDER}", (name,)  # noqa: S608 - fixed order
        ).fetchall()
        return [_row_to_resource(row) for row in rows]

    def list_resources(
        self,
        *,
        place: str | None = None,
        project_id: str | None = None,
        worker_id: str | None = None,
    ) -> list[Resource]:
        """Resources, all of them or those of one place, project or worker."""

        conditions: list[str] = []
        params: list[Any] = []
        if place is not None:
            conditions.append("place = %s")
            params.append(place)
        if project_id is not None:
            conditions.append("project_id = %s")
            params.append(project_id)
        if worker_id is not None:
            conditions.append("worker_id = %s")
            params.append(worker_id)
        where = f"WHERE {' AND '.join(conditions)} " if conditions else ""
        rows = self._connection.execute(
            f"SELECT * FROM resources {where}{_ORDER}", tuple(params)  # noqa: S608 - fixed clauses
        ).fetchall()
        return [_row_to_resource(row) for row in rows]

    def delete_resource(self, resource_id: str) -> bool:
        """Remove a resource; the projects that named it name it no more."""

        return (
            self._write(
                lambda connection: connection.execute(
                    "DELETE FROM resources WHERE id = %s", (resource_id,)
                ).rowcount
            )
            > 0
        )

    # The server's resources a project names --------------------------------

    def name_server_resource(
        self, project_id: str, resource_id: str, *, added_by: str, at: str
    ) -> bool:
        """Let a project use a server resource; ``False`` when it already did."""

        return (
            self._write(
                lambda connection: connection.execute(
                    "INSERT INTO project_resources (project_id, resource_id, added_by, added_at) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (project_id, resource_id, added_by, at),
                ).rowcount
            )
            > 0
        )

    def unname_server_resource(self, project_id: str, resource_id: str) -> bool:
        """The project stops using a server resource; ``False`` when it did not."""

        return (
            self._write(
                lambda connection: connection.execute(
                    "DELETE FROM project_resources WHERE project_id = %s AND resource_id = %s",
                    (project_id, resource_id),
                ).rowcount
            )
            > 0
        )

    def server_resources_of_project(self, project_id: str) -> list[Resource]:
        """The server's resources the project names, by name."""

        rows = self._connection.execute(
            "SELECT r.* FROM resources r JOIN project_resources p ON p.resource_id = r.id "
            "WHERE p.project_id = %s ORDER BY r.name",
            (project_id,),
        ).fetchall()
        return [_row_to_resource(row) for row in rows]

    def projects_naming(self, resource_ids: list[str]) -> dict[str, list[str]]:
        """For each server resource, the projects that name it, by id."""

        if not resource_ids:
            return {}
        rows = self._connection.execute(
            "SELECT resource_id, project_id FROM project_resources "
            "WHERE resource_id = ANY(%s) ORDER BY project_id",
            (list(resource_ids),),
        ).fetchall()
        found: dict[str, list[str]] = {}
        for row in rows:
            found.setdefault(row["resource_id"], []).append(row["project_id"])
        return found

    # Who holds them --------------------------------------------------------

    def resource_holders(self, resource_ids: list[str]) -> dict[str, list[Lease]]:
        """For each resource, the leases that hold it now, the oldest first.

        A lease counts while it is active and its expiry, on the database's
        clock, has not passed, as for a task's (``task_ids_in_use``).
        """

        if not resource_ids:
            return {}
        rows = self._connection.execute(
            "SELECT * FROM leases WHERE resource_type = %s AND resource_id = ANY(%s) "
            "AND status = 'active' AND expires_at >= clock_timestamp() "
            "ORDER BY acquired_at, id",
            (RESOURCE_LEASE_TYPE, list(resource_ids)),
        ).fetchall()
        found: dict[str, list[Lease]] = {}
        for row in rows:
            lease = _row_to_lease(row)
            found.setdefault(lease.resource_id, []).append(lease)
        return found

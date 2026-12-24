"""The registry of resources and the server's resources each project names (ADR-0051 decision 9)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from . import fragments
from ..domain.models import Lease
from ..domain.resources import (
    BACKEND_STEPS_ID_PATTERN,
    DECIDED_BY_FOREMAN,
    HOLD_KIND_COMMAND,
    HOLD_KIND_STEP,
    PLACE_PROJECT,
    PLACE_SERVER,
    PLACE_WORKER,
    RESOURCE_LEASE_SECONDS,
    RESOURCE_LEASE_TYPE,
    RESOURCE_WAIT_LAPSE_SECONDS,
    MakingTask,
    Resource,
    merge_resource_id,
    ResourceTake,
    ResourceWait,
)
from .base import StoreBase, retried_on_lock
from .rows import _json_dumps, _load_json_dict, _optional, _row_to_lease
from .workflow_instances import ROW_INSTANCE_SQL


def _owner_clause(
    task_id: str | None, instance_id: str | None, *, alias: str = ""
) -> tuple[str, tuple[Any, ...]]:
    """SQL clause identifying the owner of a resource lease or wait: a task, or a sprint's instance."""

    prefix = f"{alias}." if alias else ""
    if task_id is not None:
        return f"{prefix}task_id = %s", (task_id,)
    if instance_id is not None:
        return f"{prefix}task_id IS NULL AND {prefix}instance_id = %s", (instance_id,)
    raise ValueError("A resource hold or wait must name a task or a workflow instance.")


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
        made_by_task=(
            MakingTask(
                task_id=row["made_by_task_id"] or "",
                task_key=row["made_by_task_key"] or "",
                project_id=row["made_by_project_id"],
            )
            if row["made_by_project_id"] is not None
            else None
        ),
        made_by=row["made_by"],
        remove_how=row["remove_how"],
        changed_by=row["changed_by"],
        changed_at=row["changed_at"],
        reported_by=row["reported_by"],
        confirmed_by=row["confirmed_by"],
        confirmed_at=row["confirmed_at"],
    )


def _making_task_values(task: MakingTask | None) -> tuple[str | None, str | None, str | None]:
    return (task.task_id, task.task_key, task.project_id) if task is not None else (None, None, None)


def _row_to_wait(row: Any) -> ResourceWait:
    return ResourceWait(
        id=row["id"],
        project_id=row["project_id"],
        task_id=row["task_id"],
        step=row["step"],
        holder_id=row["holder_id"],
        needs=list(row["needs"] or []),
        resource_ids=list(row["resource_ids"] or []),
        blocking_ids=list(row["blocking_ids"] or []),
        waited={key: float(value) for key, value in _load_json_dict(row["waited"]).items()},
        asked_at=row["asked_at"],
        seen_at=row["seen_at"],
        ended_at=row["ended_at"],
        outcome=row["outcome"],
        kind=_optional(row, "kind") or HOLD_KIND_STEP,
        instance_id=_optional(row, "instance_id"),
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
                    description, location, secret_ref, created_by, created_at,
                    made_by, made_by_task_id, made_by_task_key, made_by_project_id, remove_how,
                    reported_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    resource.made_by,
                    *_making_task_values(resource.made_by_task),
                    resource.remove_how,
                    resource.reported_by,
                ),
            )

        self._write(_insert)
        return resource

    def set_resource_holders(
        self, resource_id: str, holders: int, *, changed_by: str, changed_at: str
    ) -> None:
        """Change how many may hold a resource Foreman counts."""

        self._write(
            lambda connection: connection.execute(
                "UPDATE resources SET holders = %s, changed_by = %s, changed_at = %s "
                "WHERE id = %s AND decided_by = 'foreman'",
                (holders, changed_by, changed_at, resource_id),
            )
        )

    def change_resource_record(
        self,
        resource_id: str,
        *,
        maker: tuple[str, MakingTask | None] | None = None,
        remove_how: str | None = None,
        location: str | None = None,
        secret_ref: str | None = None,
        changed_by: str,
        changed_at: str,
    ) -> bool:
        """Say who made a resource (an actor, or the task), where it and its secret are, how to remove it.

        ``None`` leaves what is recorded. ``False`` when the resource is no longer there.
        """

        columns, values = ["changed_by", "changed_at"], [changed_by, changed_at]
        if maker is not None:
            made_by, task = maker
            columns += ["made_by", "made_by_task_id", "made_by_task_key", "made_by_project_id"]
            values += [made_by, *_making_task_values(task)]
        for column, value in (
            ("remove_how", remove_how), ("location", location), ("secret_ref", secret_ref),
        ):  # fmt: skip
            if value is not None:
                columns.append(column)
                values.append(value)
        assignments = ", ".join(f"{column} = %s" for column in columns)
        return (
            self._write(
                lambda connection: connection.execute(
                    f"UPDATE resources SET {assignments} WHERE id = %s",  # noqa: S608 - fixed columns
                    (*values, resource_id),
                ).rowcount
            )
            > 0
        )

    def confirm_resource(self, resource_id: str, *, confirmed_by: str, confirmed_at: str) -> bool:
        """Confirm a resource an agent reported; ``False`` when it does not wait for that."""

        return (
            self._write(
                lambda connection: connection.execute(
                    "UPDATE resources SET confirmed_by = %s, confirmed_at = %s "
                    "WHERE id = %s AND reported_by <> '' AND confirmed_at IS NULL",
                    (confirmed_by, confirmed_at, resource_id),
                ).rowcount
            )
            > 0
        )

    # What a task's agents reported they made (ADR agents-report-resources) ---

    def resource_report_recorded(self, project_id: str, digest: str) -> bool:
        """Whether an agent's report with this digest was recorded, whatever became of the resource."""

        row = self._connection.execute(
            "SELECT 1 FROM agent_resource_reports WHERE project_id = %s AND digest = %s",
            (project_id, digest),
        ).fetchone()
        return row is not None

    def resource_reports_count(self, project_id: str, task_key: str) -> int:
        """How many resources a task's agents reported, those removed since included."""

        row = self._connection.execute(
            "SELECT COUNT(*) FROM agent_resource_reports WHERE project_id = %s AND task_key = %s",
            (project_id, task_key),
        ).fetchone()
        return int(row[0])

    def save_resource_report(
        self, project_id: str, *, digest: str, task_key: str, resource_name: str, created_at: str
    ) -> None:
        self._write(
            lambda connection: connection.execute(
                "INSERT INTO agent_resource_reports "
                "(project_id, digest, task_key, resource_name, created_at) VALUES (%s, %s, %s, %s, %s)",
                (project_id, digest, task_key, resource_name, created_at),
            )
        )

    def resources_made_by(self, task_id: str, task_key: str) -> list[Resource]:
        """The resources still recorded that a task made.

        By its key too: a deleted task's id may be given to a new one.
        """

        rows = self._connection.execute(
            "SELECT * FROM resources WHERE made_by_task_id = %s AND made_by_task_key = %s "
            f"{_ORDER}",  # noqa: S608 - fixed order
            (task_id, task_key),
        ).fetchall()
        return [_row_to_resource(row) for row in rows]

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

    def merge_held_by_another(self, project_id: str, task_id: str) -> Lease | None:
        """A live hold of the project's merge by another task than ``task_id``, or None.

        The merge step asks this before it lands (ADR-0051 decision 4): a
        step whose own hold lapsed while another took the merge does not land.
        """

        row = self._connection.execute(
            "SELECT * FROM leases WHERE resource_type = %s AND resource_id = %s "
            "AND status = 'active' AND expires_at >= clock_timestamp() "
            "AND task_id IS DISTINCT FROM %s ORDER BY acquired_at LIMIT 1",
            (RESOURCE_LEASE_TYPE, merge_resource_id(project_id), task_id),
        ).fetchone()
        return _row_to_lease(row) if row else None

    # A step's hold of its resources (ADR-0051 decision 9) --------------------

    @retried_on_lock
    def take_resources(
        self,
        *,
        project_id: str,
        task_id: str | None = None,
        instance_id: str | None = None,
        step: str,
        holder_id: str,
        lease_token: str,
        needs: Sequence[str],
        plans: Sequence[Sequence[str]],
        take: bool = True,
        lease_seconds: float = RESOURCE_LEASE_SECONDS,
        lapse_seconds: float = RESOURCE_WAIT_LAPSE_SECONDS,
        kind: str = HOLD_KIND_STEP,
        limit_seconds: float | None = None,
        run_id: str | None = None,
    ) -> ResourceTake:
        """Take every resource of one of ``plans`` for a task's step, or wait in turn.

        Each plan is a set of resource ids that would do (more than one where
        a worker's resource may be any of several workers'); the first that
        can be taken whole is taken, as one lease per resource, or nothing is.
        The resources' rows are locked in one fixed order (by id) for the
        time of the decision, so engines of any project decide one at a time.

        A resource can be taken while its holders, and the steps that asked
        for it before this one and still wait, are fewer than its number:
        the steps waiting for a resource take it in the order they asked. A
        step that cannot take its resources has an open wait, which records
        the time each resource blocked it; taking them ends it.

        With ``take=False`` nothing is taken: the wait is kept alive and
        what could be taken now is said.

        ``kind="command"`` is an agent's hold for one command (``foreman
        resource hold``), made while its task's step runs: the step's own
        holds stay, the wait is the task's command wait (apart from its
        step's), and the lease is given back by ``limit_seconds`` whatever
        its renewals. A command whose task already holds another resource
        and would have to wait is refused (``refused_holding``), and waits
        for nothing: two tasks could each hold what the other waits for.
        """

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        command = kind == HOLD_KIND_COMMAND

        all_ids = sorted({resource_id for plan in plans for resource_id in plan})
        with self._connection:
            connection = self._connection
            now = connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            capacity: dict[str, int] = {}
            #: In the registry but not counted by Foreman (a worker's that
            #: nobody decides): its lease only says which worker runs the step.
            uncounted: set[str] = set()
            for row in connection.execute(
                "SELECT id, decided_by, holders FROM resources WHERE id = ANY(%s) "
                "ORDER BY id FOR UPDATE",
                (all_ids,),
            ).fetchall():
                if row["decided_by"] == DECIDED_BY_FOREMAN and row["holders"] is not None:
                    capacity[row["id"]] = int(row["holders"])
                else:
                    uncounted.add(row["id"])
            missing = tuple(
                resource_id
                for resource_id in all_ids
                if resource_id not in capacity and resource_id not in uncounted
            )
            connection.execute(
                "UPDATE leases SET status = 'expired' WHERE resource_type = %s "
                "AND resource_id = ANY(%s) AND status = 'active' "
                "AND expires_at < CAST(%s AS TIMESTAMPTZ)",
                (RESOURCE_LEASE_TYPE, all_ids, now),
            )
            if take and not command:
                # A task or sprint runs one step at a time: a hold it still has
                # is a step's that ended without giving it back (its engine
                # stopped), not one to wait for.
                connection.execute(
                    f"UPDATE leases SET status = 'expired' WHERE resource_type = %s "
                    f"AND {owner_sql} AND status = 'active'",
                    (RESOURCE_LEASE_TYPE, *owner_params),
                )
            holders: dict[str, list[Lease]] = {}
            for row in connection.execute(
                "SELECT * FROM leases WHERE resource_type = %s AND resource_id = ANY(%s) "
                "AND status = 'active' ORDER BY acquired_at, id",
                (RESOURCE_LEASE_TYPE, all_ids),
            ).fetchall():
                lease = _row_to_lease(row)
                holders.setdefault(lease.resource_id, []).append(lease)

            wait = self._open_wait(task_id=task_id, instance_id=instance_id, lock=True, kind=kind)
            if wait is not None and (
                wait.step != step
                or (command and sorted(wait.resource_ids) != all_ids)
                or self._lapsed(wait.seen_at, now, lapse_seconds)
            ):
                # A wait for another step, or one its engine stopped keeping:
                # the step asks again, from the back.
                self._end_wait(wait.id, now, "left", wait.waited)
                wait = None

            ahead = self._waits_ahead(all_ids, task_id, instance_id, wait, now, lapse_seconds)

            def free(resource_id: str) -> bool:
                if resource_id in uncounted:
                    return True
                number = capacity.get(resource_id)
                if number is None:
                    return False
                return len(holders.get(resource_id, [])) + ahead.get(resource_id, 0) < number

            chosen = next(
                (index for index, plan in enumerate(plans) if all(free(r) for r in plan)),
                None,
            )
            waited = dict(wait.waited) if wait is not None else {}
            if wait is not None:
                since_seen = connection.execute(
                    "SELECT EXTRACT(EPOCH FROM (CAST(%s AS TIMESTAMPTZ) - seen_at)) AS seconds "
                    "FROM resource_waits WHERE id = %s",
                    (now, wait.id),
                ).fetchone()["seconds"]
                for resource_id in wait.blocking_ids:
                    waited[resource_id] = round(
                        waited.get(resource_id, 0.0) + max(0.0, float(since_seen)), 3
                    )
            blocking = tuple(r for r in all_ids if not free(r))
            blocked_holders = {r: holders.get(r, []) for r in blocking}
            blocked_ahead = {r: ahead.get(r, 0) for r in blocking}

            if command and chosen is None:
                # A backend's cap (``steps.<backend>``) is left out: it is
                # only ever taken at a step's start, holding nothing else, so
                # no step waits for it while holding what this one waits for.
                holding = tuple(
                    row["resource_id"]
                    for row in connection.execute(
                        f"SELECT DISTINCT resource_id FROM leases WHERE resource_type = %s "
                        f"AND {owner_sql} AND status = 'active' "
                        "AND expires_at >= CAST(%s AS TIMESTAMPTZ) "
                        "AND NOT (resource_id = ANY(%s)) AND resource_id NOT LIKE %s "
                        "ORDER BY resource_id",
                        (RESOURCE_LEASE_TYPE, *owner_params, now, all_ids, BACKEND_STEPS_ID_PATTERN),
                    ).fetchall()
                )
                if holding:
                    if wait is not None:
                        self._end_wait(wait.id, now, "left", waited)
                    return ResourceTake(
                        plan=None,
                        blocking=blocking,
                        holders=blocked_holders,
                        ahead=blocked_ahead,
                        missing=missing,
                        refused_holding=holding,
                    )

            if chosen is not None and take:
                taken = tuple(sorted(plans[chosen]))
                lease_ids: list[str] = []
                limit = float(limit_seconds) if command and limit_seconds is not None else None
                for resource_id in taken:
                    lease_id = f"lease-{uuid4().hex[:12]}"
                    connection.execute(
                        f"""
                        INSERT INTO leases (
                            id, project_id, resource_type, resource_id, holder_id,
                            lease_token, fencing_token, status,
                            acquired_at, heartbeat_at, expires_at, released_at, task_id,
                            run_id, hold_kind, limit_at, instance_id
                        )
                        SELECT %s, %s, %s, %s, %s, %s, COALESCE(MAX(fencing_token), 0) + 1,
                               'active', clock_timestamp(), clock_timestamp(),
                               LEAST(
                                   {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")},
                                   {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")}
                               ),
                               NULL, %s, %s, %s,
                               CASE WHEN %s THEN
                                   {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")}
                               END,
                               {ROW_INSTANCE_SQL}
                        FROM leases WHERE resource_type = %s AND resource_id = %s
                        """,
                        (
                            lease_id, project_id, RESOURCE_LEASE_TYPE, resource_id, holder_id,
                            lease_token, float(lease_seconds),
                            float(limit if limit is not None else lease_seconds),
                            task_id, run_id, kind,
                            limit is not None, float(limit or 0.0),
                            instance_id, task_id,
                            RESOURCE_LEASE_TYPE, resource_id,
                        ),
                    )
                    lease_ids.append(lease_id)
                if wait is not None:
                    self._end_wait(wait.id, now, "taken", waited)
                    wait = self._get_wait(wait.id)
                return ResourceTake(
                    plan=chosen,
                    taken=taken,
                    lease_ids=tuple(lease_ids),
                    waited=waited,
                    wait=wait,
                    missing=missing,
                )

            started = False
            if wait is None:
                if chosen is not None:
                    # Only asked, and nothing to wait for.
                    return ResourceTake(plan=chosen, missing=missing)
                wait_id = f"rwait-{uuid4().hex[:12]}"
                connection.execute(
                    f"""
                    INSERT INTO resource_waits (
                        id, project_id, task_id, step, holder_id, needs, resource_ids,
                        blocking_ids, waited, asked_at, seen_at, kind, instance_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CAST(%s AS JSONB),
                              CAST(%s AS TIMESTAMPTZ), CAST(%s AS TIMESTAMPTZ), %s,
                              {ROW_INSTANCE_SQL})
                    """,
                    (
                        wait_id, project_id, task_id, step, holder_id, list(needs), all_ids,
                        list(blocking), _json_dumps({}), now, now, kind, instance_id, task_id,
                    ),
                )
                started = True
            else:
                wait_id = wait.id
                connection.execute(
                    "UPDATE resource_waits SET seen_at = CAST(%s AS TIMESTAMPTZ), "
                    "blocking_ids = %s, waited = CAST(%s AS JSONB), holder_id = %s, "
                    "resource_ids = %s WHERE id = %s",
                    (now, list(blocking), _json_dumps(waited), holder_id, all_ids, wait_id),
                )
            return ResourceTake(
                plan=chosen,
                blocking=blocking,
                holders=blocked_holders,
                ahead=blocked_ahead,
                waited=waited,
                wait=self._get_wait(wait_id),
                missing=missing,
                started_waiting=started,
            )

    def _lapsed(self, seen_at: str, now: str, lapse_seconds: float) -> bool:
        row = self._connection.execute(
            "SELECT CAST(%s AS TIMESTAMPTZ) < CAST(%s AS TIMESTAMPTZ) "
            "- CAST(%s AS DOUBLE PRECISION) * interval '1 second' AS lapsed",
            (seen_at, now, float(lapse_seconds)),
        ).fetchone()
        return bool(row["lapsed"])

    def _waits_ahead(
        self,
        resource_ids: list[str],
        task_id: str | None,
        instance_id: str | None,
        wait: ResourceWait | None,
        now: str,
        lapse_seconds: float,
    ) -> dict[str, int]:
        """For each resource, the live waits of other tasks or sprints that asked before this one."""

        if task_id is not None:
            other_sql, other_params = "w.task_id IS DISTINCT FROM %s", (task_id,)
        else:
            other_sql, other_params = (
                "(w.task_id IS NOT NULL OR w.instance_id IS DISTINCT FROM %s)",
                (instance_id,),
            )
        clause, params = "", ()
        if wait is not None:
            clause = " AND (w.asked_at, w.id) < (CAST(%s AS TIMESTAMPTZ), %s)"
            params = (wait.asked_at, wait.id)
        rows = self._connection.execute(
            "SELECT r AS resource_id, count(*) AS waiting "
            "FROM resource_waits w, unnest(w.resource_ids) AS r "
            f"WHERE w.ended_at IS NULL AND {other_sql} AND r = ANY(%s) "
            "AND w.seen_at >= CAST(%s AS TIMESTAMPTZ) "
            "- CAST(%s AS DOUBLE PRECISION) * interval '1 second'"
            + clause
            + " GROUP BY r",
            (*other_params, resource_ids, now, float(lapse_seconds), *params),
        ).fetchall()
        return {row["resource_id"]: int(row["waiting"]) for row in rows}

    def _open_wait(
        self,
        task_id: str | None = None,
        *,
        instance_id: str | None = None,
        lock: bool = False,
        kind: str = HOLD_KIND_STEP,
    ) -> ResourceWait | None:
        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        row = self._connection.execute(
            f"SELECT * FROM resource_waits WHERE {owner_sql} AND kind = %s AND ended_at IS NULL"
            + (" FOR UPDATE" if lock else ""),
            (*owner_params, kind),
        ).fetchone()
        return _row_to_wait(row) if row else None

    def _get_wait(self, wait_id: str) -> ResourceWait | None:
        row = self._connection.execute(
            "SELECT * FROM resource_waits WHERE id = %s", (wait_id,)
        ).fetchone()
        return _row_to_wait(row) if row else None

    def _end_wait(self, wait_id: str, now: str, outcome: str, waited: dict[str, float]) -> None:
        self._connection.execute(
            "UPDATE resource_waits SET ended_at = CAST(%s AS TIMESTAMPTZ), outcome = %s, "
            "waited = CAST(%s AS JSONB), blocking_ids = '{}' WHERE id = %s",
            (now, outcome, _json_dumps(waited), wait_id),
        )

    def leave_resource_wait(
        self,
        task_id: str | None = None,
        *,
        instance_id: str | None = None,
        kind: str = HOLD_KIND_STEP,
    ) -> bool:
        """End a task's or sprint's open wait (its step's, or its command's) without taking anything."""

        owner_sql, owner_params = _owner_clause(task_id, instance_id)

        def _leave(connection: Any) -> bool:
            return (
                connection.execute(
                    f"UPDATE resource_waits SET ended_at = clock_timestamp(), outcome = 'left', "
                    f"blocking_ids = '{{}}' WHERE {owner_sql} AND kind = %s AND ended_at IS NULL",
                    (*owner_params, kind),
                ).rowcount
                > 0
            )

        return self._write(_leave)

    def open_resource_waits(
        self,
        *,
        project_id: str | None = None,
        task_id: str | None = None,
        instance_id: str | None = None,
        lapse_seconds: float = RESOURCE_WAIT_LAPSE_SECONDS,
        kind: str | None = HOLD_KIND_STEP,
    ) -> list[ResourceWait]:
        """The waits still kept, of a project, task or sprint instance, the first asked first.

        A step's by default; ``kind=None`` gives its commands' too.
        """

        conditions = [
            "ended_at IS NULL",
            "seen_at >= clock_timestamp() - CAST(%s AS DOUBLE PRECISION) * interval '1 second'",
        ]
        params: list[Any] = [float(lapse_seconds)]
        if project_id is not None:
            conditions.append("project_id = %s")
            params.append(project_id)
        if task_id is not None:
            conditions.append("task_id = %s")
            params.append(task_id)
        if instance_id is not None:
            conditions.append("instance_id = %s")
            params.append(instance_id)
        if kind is not None:
            conditions.append("kind = %s")
            params.append(kind)
        rows = self._connection.execute(
            f"SELECT * FROM resource_waits WHERE {' AND '.join(conditions)} "  # noqa: S608 - fixed clauses
            "ORDER BY asked_at, id",
            tuple(params),
        ).fetchall()
        return [_row_to_wait(row) for row in rows]

    def resources_waited(
        self, sprint_id: str, resource_ids: Sequence[str]
    ) -> dict[str, tuple[float, int]]:
        """For each resource that kept the sprint's project waiting: the seconds, and the number of waits.

        Of the project's own waits only, a step's and a command's alike,
        finished or still open, those asked while this sprint was the active
        one: since it started, and not while a sprint started after it ran
        (this one was reopened). A task counts by when it waited, not by the
        sprint it is in now. The time is as recorded: an open wait's is up to
        when its engine last asked.
        """

        rows = self._connection.execute(
            """
            SELECT b.resource_id, count(*) AS waits,
                   COALESCE(sum(CAST(w.waited->>b.resource_id AS DOUBLE PRECISION)), 0) AS seconds
            FROM sprints s
            JOIN resource_waits w ON w.project_id = s.project_id
                 AND w.asked_at >= COALESCE(s.started_at, s.created_at)
            CROSS JOIN LATERAL (
                SELECT jsonb_object_keys(w.waited) AS resource_id
                UNION SELECT unnest(w.blocking_ids)
            ) AS b
            WHERE s.id = %s AND b.resource_id = ANY(%s)
              AND NOT EXISTS (
                SELECT 1 FROM sprints o
                WHERE o.project_id = s.project_id AND o.id <> s.id
                  AND o.started_at > COALESCE(s.started_at, s.created_at)
                  AND w.asked_at >= o.started_at
                  AND (o.completed_at IS NULL OR w.asked_at < o.completed_at)
              )
            GROUP BY b.resource_id
            """,
            (sprint_id, list(resource_ids)),
        ).fetchall()
        return {row["resource_id"]: (float(row["seconds"]), int(row["waits"])) for row in rows}

    @retried_on_lock
    def renew_resource_leases(
        self,
        *,
        task_id: str | None = None,
        instance_id: str | None = None,
        holder_id: str,
        lease_token: str,
        duration_seconds: float = RESOURCE_LEASE_SECONDS,
    ) -> int:
        """Renew a step's holds of its resources; the number renewed.

        A hold whose time has passed is not renewed: the resource may be
        another step's by now.
        """

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        with self._connection:
            cursor = self._connection.execute(
                f"""
                UPDATE leases
                SET heartbeat_at = clock_timestamp(),
                    expires_at = {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")}
                WHERE resource_type = %s AND {owner_sql} AND holder_id = %s
                  AND lease_token = %s AND status = 'active' AND hold_kind = 'step'
                  AND expires_at >= clock_timestamp()
                """,
                (float(duration_seconds), RESOURCE_LEASE_TYPE, *owner_params, holder_id, lease_token),
            )
            return int(cursor.rowcount)

    @retried_on_lock
    def release_resource_leases(
        self,
        *,
        task_id: str | None = None,
        instance_id: str | None = None,
        holder_id: str,
        lease_token: str,
    ) -> int:
        """Give back a step's resources; the number given back."""

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        with self._connection:
            cursor = self._connection.execute(
                f"""
                UPDATE leases SET status = 'released', released_at = clock_timestamp()
                WHERE resource_type = %s AND {owner_sql} AND holder_id = %s
                  AND lease_token = %s AND status = 'active'
                """,
                (RESOURCE_LEASE_TYPE, *owner_params, holder_id, lease_token),
            )
            return int(cursor.rowcount)

    def note_run_on_resource_leases(
        self,
        task_id: str | None = None,
        run_id: str = "",
        *,
        instance_id: str | None = None,
    ) -> None:
        """Name the run of the step that holds the task's or sprint's resources now."""

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        self._write(
            lambda connection: connection.execute(
                f"UPDATE leases SET run_id = %s WHERE resource_type = %s AND {owner_sql} "
                "AND status = 'active' AND hold_kind = 'step'",
                (run_id, RESOURCE_LEASE_TYPE, *owner_params),
            )
        )

    def worker_held_by_task(self, task_id: str) -> str | None:
        """The worker whose resource the task's step holds now: only it may run the step."""

        return self._worker_held_by(task_id=task_id)

    def worker_held_by_instance(self, instance_id: str) -> str | None:
        """The worker whose resource a sprint's step holds now: only it may run the step."""

        return self._worker_held_by(instance_id=instance_id)

    def _worker_held_by(
        self, *, task_id: str | None = None, instance_id: str | None = None
    ) -> str | None:
        owner_sql, owner_params = _owner_clause(task_id, instance_id, alias="l")
        row = self._connection.execute(
            "SELECT r.worker_id FROM leases l JOIN resources r ON r.id = l.resource_id "
            f"WHERE l.resource_type = %s AND {owner_sql} AND l.status = 'active' "
            "AND l.hold_kind = 'step' "
            "AND l.expires_at >= clock_timestamp() AND r.place = %s "
            "ORDER BY l.acquired_at LIMIT 1",
            (RESOURCE_LEASE_TYPE, *owner_params, PLACE_WORKER),
        ).fetchone()
        return row["worker_id"] if row else None

    # An agent's hold of a resource for one command (``foreman resource hold``) --

    @retried_on_lock
    def renew_command_hold(
        self,
        *,
        task_id: str | None = None,
        instance_id: str | None = None,
        lease_token: str,
        duration_seconds: float,
    ) -> tuple[int, float | None]:
        """Renew a command's hold; the leases renewed and the seconds left of its limit.

        Never past its limit: at the limit the hold is given back (released
        here), and the command is to be ended. A hold that lapsed is not
        renewed: the resource may be another's by now.
        """

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        with self._connection:
            connection = self._connection
            connection.execute(
                "UPDATE leases SET status = 'released', released_at = clock_timestamp() "
                f"WHERE resource_type = %s AND {owner_sql} AND lease_token = %s "
                "AND hold_kind = 'command' AND status = 'active' "
                "AND limit_at <= clock_timestamp()",
                (RESOURCE_LEASE_TYPE, *owner_params, lease_token),
            )
            rows = connection.execute(
                f"""
                UPDATE leases
                SET heartbeat_at = clock_timestamp(),
                    expires_at = LEAST(
                        {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")}, limit_at
                    )
                WHERE resource_type = %s AND {owner_sql} AND lease_token = %s
                  AND hold_kind = 'command' AND status = 'active'
                  AND expires_at >= clock_timestamp()
                RETURNING EXTRACT(EPOCH FROM (limit_at - clock_timestamp())) AS left_seconds
                """,
                (float(duration_seconds), RESOURCE_LEASE_TYPE, *owner_params, lease_token),
            ).fetchall()
            if not rows:
                return 0, None
            return len(rows), min(float(row["left_seconds"]) for row in rows)

    @retried_on_lock
    def release_command_hold(
        self,
        *,
        task_id: str | None = None,
        instance_id: str | None = None,
        lease_token: str,
    ) -> list[Lease]:
        """Give back a command's hold; the leases it had (those still active given back)."""

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        with self._connection:
            connection = self._connection
            connection.execute(
                "UPDATE leases SET status = 'released', released_at = clock_timestamp() "
                f"WHERE resource_type = %s AND {owner_sql} AND lease_token = %s "
                "AND hold_kind = 'command' AND status = 'active'",
                (RESOURCE_LEASE_TYPE, *owner_params, lease_token),
            )
            rows = connection.execute(
                f"SELECT * FROM leases WHERE resource_type = %s AND {owner_sql} "
                "AND lease_token = %s AND hold_kind = 'command' ORDER BY resource_id",
                (RESOURCE_LEASE_TYPE, *owner_params, lease_token),
            ).fetchall()
            return [_row_to_lease(row) for row in rows]

    @retried_on_lock
    def release_command_holds(
        self, task_id: str | None = None, *, instance_id: str | None = None
    ) -> int:
        """Give back every command's hold of a task or sprint instance (its step ended); the number given back."""

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        with self._connection:
            cursor = self._connection.execute(
                "UPDATE leases SET status = 'released', released_at = clock_timestamp() "
                f"WHERE resource_type = %s AND {owner_sql} AND hold_kind = 'command' "
                "AND status = 'active'",
                (RESOURCE_LEASE_TYPE, *owner_params),
            )
            self._connection.execute(
                "UPDATE resource_waits SET ended_at = clock_timestamp(), outcome = 'left', "
                f"blocking_ids = '{{}}' WHERE {owner_sql} AND kind = %s AND ended_at IS NULL",
                (*owner_params, HOLD_KIND_COMMAND),
            )
            return int(cursor.rowcount)

    def task_resource_holds(self, task_id: str) -> list[Lease]:
        """The resources a task holds now, its step's and its commands', the oldest first."""

        return self.resource_holds(task_id=task_id)

    def resource_holds(
        self, *, task_id: str | None = None, instance_id: str | None = None
    ) -> list[Lease]:
        """The resources a task or sprint instance holds now, its step's and its commands', oldest first."""

        owner_sql, owner_params = _owner_clause(task_id, instance_id)
        rows = self._connection.execute(
            f"SELECT * FROM leases WHERE resource_type = %s AND {owner_sql} "
            "AND status = 'active' AND expires_at >= clock_timestamp() "
            "ORDER BY acquired_at, id",
            (RESOURCE_LEASE_TYPE, *owner_params),
        ).fetchall()
        return [_row_to_lease(row) for row in rows]

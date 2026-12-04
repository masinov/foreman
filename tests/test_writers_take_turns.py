"""Writers take turns on both engines (FOR-F26): SQLite's BEGIN IMMEDIATE, Postgres's one lock."""

from __future__ import annotations

import threading
import time

import pytest

from foreman.domain.models import Project, Sprint
from foreman.manager.proposals import MANAGER, ProposalError, Proposals
from foreman.store import ForemanStore


def _seed(store: ForemanStore) -> Project:
    project = Project(id="p1", name="P", repo_path="/tmp", workflow_id="development")
    store.save_project(project)
    store.save_sprint(Sprint(id="s2", project_id="p1", title="Sprint 2", status="planned"))
    return project


def test_two_people_confirming_one_proposal_create_one_task(store, database) -> None:
    project = _seed(store)
    proposal = Proposals(store, via="cli", actor="m").create(
        project,
        reason="Because.",
        operations=[{"kind": "add_task", "sprint_id": "s2", "title": "Once"}],
        leaves=None,
        proposed_by=MANAGER,
    )
    results: list[object] = []
    barrier = threading.Barrier(2)

    def confirm() -> None:
        with ForemanStore(database) as mine:
            barrier.wait()
            try:
                results.append(Proposals(mine, via="dashboard", actor="ada").confirm(proposal.id))
            except ProposalError as exc:
                results.append(exc)

    threads = [threading.Thread(target=confirm) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(type(r).__name__ for r in results) == ["Proposal", "ProposalError"]
    assert len([t for t in store.list_tasks(project_id="p1") if t.title == "Once"]) == 1


def test_writers_in_opposite_orders_do_not_deadlock(store, database) -> None:
    """A project-row lock then a task, and the task then the project, finish on both engines."""

    project = _seed(store)
    errors: list[BaseException] = []

    def work(first_project: bool) -> None:
        try:
            with ForemanStore(database) as mine:
                for _ in range(15):
                    with mine.atomic():
                        if first_project:
                            mine._connection.execute(
                                "UPDATE projects SET name = name WHERE id = %s", (project.id,)
                            )
                            mine._connection.execute(
                                "UPDATE sprints SET title = title WHERE id = 's2'"
                            )
                        else:
                            mine._connection.execute(
                                "UPDATE sprints SET title = title WHERE id = 's2'"
                            )
                            mine._connection.execute(
                                "UPDATE projects SET name = name WHERE id = %s", (project.id,)
                            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(order,)) for order in (True, False)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []


def test_a_blocked_writer_gives_up_after_its_busy_timeout(store, database) -> None:
    _seed(store)
    started = time.monotonic()
    with store.atomic():
        with ForemanStore(database, busy_timeout_seconds=0.2, write_retries=0) as other:
            with pytest.raises(Exception) as caught:
                with other.atomic():
                    pass
    assert time.monotonic() - started < 5
    text = str(caught.value).lower()
    assert "locked" in text or "lock timeout" in text or "lock" in text

"""A project's history, pruned by the real retention, and the outcome numbers left.

Shared by ``tests/test_findings.py`` and by a run of fa46447's code (before
findings and ``task_merges``) on the same data: it uses only what both have,
so the numbers recorded from fa46447 in ``EXPECTED`` can be compared with
today's. Re-record them from a checkout of fa46447 (``git worktree add
--detach <dir> fa46447``) with::

    PYTHONPATH=<dir>:tests ./venv/bin/python tests/outcomes_scenario.py

It prints the file of the ``foreman`` package it ran on to standard error, so
a run on today's code by mistake shows. The same command without
``PYTHONPATH=<dir>:`` runs today's and must print the same numbers, besides
the counts added since (``tasks.ended_without_merge``, FOR-271: 0 here).

Retention prunes run by run and event by event (ADR-0045 section 7): a task
whose history spans the cutoff is cut in part.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.domain.outcome_numbers import outcome_numbers
from foreman.engine.retention import Retention
from foreman.history.records import RunRecords
from foreman.notifications.delivery import NotificationDispatcher
from foreman.store import ForemanStore

#: The clock retention is run at; 30 days before it is the cutoff.
NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
OLD = "2026-01-{:02d}T10:00:00+00:00"  # before the cutoff
NEW = "2026-05-{:02d}T10:00:00+00:00"  # after it

#: Each retention setting alone, and both.
SETTINGS: dict[str, dict[str, int]] = {
    "events": {"event_retention_days": 30},
    "runs": {"run_retention_days": 30},
    "both": {"event_retention_days": 30, "run_retention_days": 30},
}


def _run(store, task_id, step, role, at, *, backend="claude_code", cost=0.0, status="completed"):
    run = Run(
        id=f"run-{task_id}-{step}-{at[:10]}", task_id=task_id, project_id="p1", role_id=role,
        workflow_step=step, agent_backend=backend, status=status, cost_usd=cost,
        created_at=at, started_at=at, completed_at=at,
    )
    store.save_run(run)
    return run


def _event(store, run, event_type, at, **payload):
    store.save_event(Event(
        id=f"evt-{run.id}-{event_type}", run_id=run.id, task_id=run.task_id, project_id="p1",
        event_type=event_type, role_id=run.role_id, timestamp=at, payload=payload,
    ))


def _task(store, task_id, status, at):
    store.save_task(Task(
        id=task_id, sprint_id="s1", project_id="p1", title=f"Task {task_id}", status=status,
        task_type="feature", created_at=at, started_at=at,
    ))


def build(store: ForemanStore, tmp: str) -> None:
    """Four tasks: old and merged first time, old and sent back, spanning the cutoff, recent."""

    store.save_project(Project(id="p1", name="Foreman", repo_path=tmp, workflow_id="development"))
    store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint 1", status="active"))
    # Old, passed first time, merged.
    _task(store, "old-pass", "done", OLD.format(1))
    run = _run(store, "old-pass", "develop", "developer", OLD.format(1), cost=3.0)
    _event(store, run, "workflow.step_started", OLD.format(1), step="develop")
    run = _run(store, "old-pass", "merge", "_builtin:merge", OLD.format(2), backend="builtin")
    _event(store, run, "workflow.step_started", OLD.format(2), step="merge")
    _event(store, run, "engine.merge", OLD.format(2), sha="a1", target_before="a0")
    # Old, sent back once, merged.
    _task(store, "old-back", "done", OLD.format(3))
    run = _run(store, "old-back", "develop", "developer", OLD.format(3), cost=5.0)
    _event(store, run, "workflow.step_started", OLD.format(3), step="develop")
    run = _run(store, "old-back", "review", "code_reviewer", OLD.format(4), cost=2.0)
    _event(store, run, "workflow.step_started", OLD.format(4), step="review")
    _event(store, run, "workflow.transition", OLD.format(5), from_step="review", to_step="develop")
    run = _run(store, "old-back", "merge", "_builtin:merge", OLD.format(6), backend="builtin")
    _event(store, run, "engine.merge", OLD.format(6), sha="b1")
    # Started before the cutoff, sent back, merged after it.
    _task(store, "spans", "done", OLD.format(7))
    run = _run(store, "spans", "develop", "developer", OLD.format(7), cost=4.0)
    _event(store, run, "workflow.step_started", OLD.format(7), step="develop")
    run = _run(store, "spans", "review", "code_reviewer", NEW.format(1), cost=1.0)
    _event(store, run, "workflow.step_started", NEW.format(1), step="review")
    _event(store, run, "workflow.transition", NEW.format(2), from_step="review", to_step="develop")
    run = _run(store, "spans", "merge", "_builtin:merge", NEW.format(3), backend="builtin")
    _event(store, run, "engine.merge", NEW.format(3), sha="c1", target_before="c0")
    # Recent, passed first time, merged.
    _task(store, "recent", "done", NEW.format(4))
    run = _run(store, "recent", "develop", "developer", NEW.format(4), cost=6.0)
    _event(store, run, "workflow.step_started", NEW.format(4), step="develop")
    run = _run(store, "recent", "merge", "_builtin:merge", NEW.format(5), backend="builtin")
    _event(store, run, "engine.merge", NEW.format(5), sha="d1")
    # Still running: protected from retention.
    _task(store, "running", "in_progress", OLD.format(8))
    run = _run(store, "running", "develop", "developer", OLD.format(8), cost=1.5, status="running")
    _event(store, run, "workflow.step_started", OLD.format(8), step="develop")
    settle_review_collections(store)


def settle_review_collections(store: ForemanStore, project_id: str = "p1") -> None:
    """Mark each merge's review findings collected, as the merge step does.

    Retention keeps a merged task's runs until they are (ADR-0045 section 2,
    rule 2); these numbers are about retention after that. A store from
    before collecting has nothing waiting, and nothing to settle.
    """

    waiting = getattr(store, "waiting_review_collections", None)
    if waiting is None:
        return
    for collection in waiting(project_id):
        store.mark_review_collected(
            project_id, collection.task_key, at=collection.merged_at, reported=0, sighted=0
        )


def prune(store: ForemanStore, settings: dict[str, int]) -> None:
    """The real retention, as the engine runs it, at ``NOW``."""

    project = store.get_project("p1")
    project.settings = {**project.settings, **settings}
    store.save_project(project)
    Retention(
        store, RunRecords(store, NotificationDispatcher(store)), lambda: NOW
    ).prune_old_history(store.get_project("p1"))


def numbers(store: ForemanStore) -> dict:
    return json.loads(json.dumps(dataclasses.asdict(outcome_numbers(*store.outcome_records("p1")))))


def record(new_database, extra=None) -> dict[str, dict]:
    """The numbers before any prune and after each setting, each on fresh data.

    ``new_database`` returns a fresh Postgres database address for each run.
    ``extra(store)`` adds what the caller wants to the data first (findings,
    in today's code), which must not change a number.
    """

    found: dict[str, dict] = {}
    for name in ("none", *SETTINGS):
        with tempfile.TemporaryDirectory() as tmp:
            with ForemanStore(new_database()) as store:
                store.initialize()
                build(store, tmp)
                if extra is not None:
                    extra(store)
                if name != "none":
                    prune(store, SETTINGS[name])
                found[name] = numbers(store)
    return found


#: Recorded from fa46447 (before findings) with this file.
EXPECTED: dict[str, dict] = {}

_EXPECTED_FILE = Path(__file__).with_name("outcomes_scenario_fa46447.json")
if _EXPECTED_FILE.exists():
    EXPECTED = json.loads(_EXPECTED_FILE.read_text())


if __name__ == "__main__":
    import foreman
    from postgres_support import connect_server

    print(f"foreman package: {foreman.__file__}", file=sys.stderr)
    server = connect_server()
    if server is None:
        raise SystemExit("Set FOREMAN_TEST_POSTGRES_URL to run outcomes_scenario.py.")
    created: list[str] = []

    def _new_db() -> str:
        name, address = server.new_database(migrated=True)
        created.append(name)
        return address

    try:
        json.dump(record(_new_db), sys.stdout, indent=1, sort_keys=True)
        sys.stdout.write("\n")
    finally:
        for name in created:
            server.drop(name)
        server.close()

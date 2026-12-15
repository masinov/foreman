"""A run, an event and a worker's step may belong to a sprint's workflow instance (FOR-278).

A row has a task, or an instance a sprint owns: the store's side and the
worker protocol's side, before any engine code runs a sprint's step.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.domain.errors import ForemanError
from foreman.domain.facts import ENGINE_RAN, make_fact
from foreman.domain.gateway import ModelUsage
from foreman.domain.models import Event, Run
from foreman.domain.transitions import Transition
from foreman.domain.workers import WorkerStep
from foreman.domain.workflow_instances import WorkflowInstance
from foreman.engine.control import running_task, steps_waiting
from foreman.mutations import Mutations, workers
from foreman.runner import wire
from foreman.runner.base import QuotaExhaustedError
from foreman.services.gateway import gateway_usage
from foreman.services.workers import list_workers
from foreman.store import ForemanStore

BASE = "/api/v1"
LONG_AGO = "2026-01-01T00:00:00+00:00"
CUTOFF = "2026-06-01T00:00:00+00:00"


def _instance(owner_kind: str, owner_id: str, project_id: str) -> WorkflowInstance:
    return WorkflowInstance(
        id=f"wfi-{owner_kind}-{owner_id}",
        owner_kind=owner_kind,
        owner_id=owner_id,
        project_id=project_id,
        workflow_id="development",
        definition_text="",
        definition_digest="0" * 64,
        chosen_by="project",
        started_at="2026-12-01T10:00:00+00:00",
    )


def _world(store: ForemanStore, name: str = "Alpha"):
    """A project, a sprint with one task in it, and the sprint's instance."""

    mutations = Mutations(store, via="tests")
    project = mutations.register_project(
        name=name, repo_path=f"/tmp/{name.lower()}", workflow_id="development"
    )
    sprint = mutations.create_sprint(project, title=f"Sprint of {name}")
    task = mutations.file_task(project, title=f"A task of {name}").task
    backlog = store.get_backlog(project.id)
    store.move_tasks_to_sprint(
        [task.id], from_sprint_id=backlog.id, from_statuses=("todo",), to_sprint_id=sprint.id
    )
    instance = store.start_workflow_instance(_instance("sprint", sprint.id, project.id))
    return project, sprint, store.get_task(task.id), instance


def _run(
    run_id: str,
    project_id: str,
    *,
    task_id: str | None = None,
    instance_id: str | None = None,
    cost: float = 0.0,
    tokens: int = 0,
    duration: int = 0,
    status: str = "completed",
    completed_at: str | None = None,
) -> Run:
    return Run(
        id=run_id,
        task_id=task_id,
        project_id=project_id,
        role_id="checker",
        workflow_step="check",
        agent_backend="claude_code",
        instance_id=instance_id,
        status=status,  # type: ignore[arg-type]
        cost_usd=cost,
        token_count=tokens,
        duration_ms=duration,
        created_at=completed_at or "2026-12-01T10:00:00+00:00",
        completed_at=completed_at,
    )


def _refused(store: ForemanStore, sql: str, params: tuple) -> None:
    with pytest.raises(Exception):
        with store._connection:
            store._connection.execute(sql, params)


# --- The schema: added columns, relaxed constraints ------------------------------------


def test_the_tables_gain_an_instance_and_the_task_may_be_left_out(store: ForemanStore) -> None:
    for table in ("runs", "events", "worker_steps", "gateway_usage"):
        columns = {
            row["column_name"]: row["is_nullable"]
            for row in store._connection.execute(
                "SELECT column_name, is_nullable FROM information_schema.columns WHERE table_name = %s",
                (table,),
            ).fetchall()
        }
        assert columns["instance_id"] == "YES", table
        assert columns["task_id"] == "YES", table


def test_rows_written_the_way_the_older_code_writes_them_are_accepted(store: ForemanStore) -> None:
    """The column lists of the version before: a task, no instance."""

    project, _sprint, task, _instance = _world(store)
    connection = store._connection
    with connection:
        connection.execute(
            "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, status, "
            "agent_backend, created_at) VALUES ('old-run', %s, %s, 'developer', 'develop', "
            "'completed', 'claude_code', %s)",
            (task.id, project.id, LONG_AGO),
        )
        connection.execute(
            "INSERT INTO events (run_id, task_id, sprint_id, finding_id, project_id, event_type, "
            "role_id, timestamp, payload_json, id, seq) VALUES ('old-run', %s, NULL, NULL, %s, "
            "'agent.message', 'developer', %s, '{}', 'old-event', 900)",
            (task.id, project.id, LONG_AGO),
        )
        connection.execute(
            "INSERT INTO events (run_id, task_id, sprint_id, finding_id, project_id, event_type, "
            "role_id, timestamp, payload_json, id, seq) VALUES (NULL, NULL, NULL, NULL, %s, "
            "'project.note', NULL, %s, '{}', 'old-project-event', 901)",
            (project.id, LONG_AGO),
        )
        connection.execute(
            "INSERT INTO worker_steps (id, project_id, task_id, backend, config_json, labels_json, "
            "pinned_worker_id, state, created_at) VALUES ('old-step', %s, %s, 'claude_code', '{}', "
            "'[]', NULL, 'queued', %s)",
            (project.id, task.id, LONG_AGO),
        )
        connection.execute(
            "INSERT INTO gateway_usage (step_id, provider, model, project_id, task_id, requests, "
            "input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens, "
            "first_at, last_at) VALUES ('old-step', 'anthropic', 'm', %s, %s, 1, 1, 1, 0, 0, %s, %s)",
            (project.id, task.id, LONG_AGO, LONG_AGO),
        )
    assert store.get_run("old-run").task_id == task.id
    assert store.get_run("old-run").instance_id is None
    assert store.get_event("old-event").instance_id is None
    assert store.get_worker_step("old-step").task_id == task.id
    # The older rule still holds: an event of a task is of one of its runs.
    _refused(
        store,
        "INSERT INTO events (id, seq, run_id, task_id, project_id, event_type, timestamp) "
        "VALUES ('no-run', 902, NULL, %s, %s, 'x', %s)",
        (task.id, project.id, LONG_AGO),
    )


def test_a_row_has_a_task_or_an_instance_a_sprint_owns_and_nothing_else(store: ForemanStore) -> None:
    project, _sprint, task, sprint_instance = _world(store)
    other, _other_sprint, _other_task, other_instance = _world(store, "Beta")
    task_instance = store.start_workflow_instance(_instance("task", task.id, project.id))
    insert = (
        "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, agent_backend, "
        "created_at, instance_id) VALUES (%s, %s, %s, 'r', 's', 'claude_code', %s, %s)"
    )
    # Neither a task nor an instance.
    _refused(store, insert, ("r1", None, project.id, LONG_AGO, None))
    # A task with a sprint's instance.
    _refused(store, insert, ("r2", task.id, project.id, LONG_AGO, sprint_instance.id))
    # No task, with a task's instance.
    _refused(store, insert, ("r3", None, project.id, LONG_AGO, task_instance.id))
    # Another project's instance.
    _refused(store, insert, ("r4", None, project.id, LONG_AGO, other_instance.id))
    # An event of a run with neither a task nor an instance.
    store.save_run(_run("sprint-run", project.id, instance_id=sprint_instance.id))
    _refused(
        store,
        "INSERT INTO events (id, seq, run_id, task_id, project_id, event_type, timestamp) "
        "VALUES ('e2', 904, 'sprint-run', NULL, %s, 'x', %s)",
        (project.id, LONG_AGO),
    )
    _refused(
        store,
        "INSERT INTO worker_steps (id, project_id, task_id, backend, created_at) "
        "VALUES ('s1', %s, NULL, 'claude_code', %s)",
        (project.id, LONG_AGO),
    )
    assert other.id != project.id


# --- The store: a sprint's instance, its runs and its events ---------------------------


def test_the_store_creates_an_instance_a_sprint_owns_and_only_a_sprints(store: ForemanStore) -> None:
    project, sprint, _task, instance = _world(store)

    assert instance.owner_kind == "sprint" and instance.owner_id == sprint.id
    assert store.sprint_workflow_instance(sprint.id) == instance
    assert store.get_workflow_instance(instance.id) == instance
    # Started again, the one that stands is returned.
    assert store.start_workflow_instance(_instance("sprint", sprint.id, project.id)) == instance
    backlog = store.get_backlog(project.id)
    with pytest.raises(ForemanError):
        store.start_workflow_instance(_instance("sprint", backlog.id, project.id))
    with pytest.raises(ForemanError):
        store.start_workflow_instance(_instance("sprint", "no-such-sprint", project.id))
    other, *_ = _world(store, "Beta")
    with pytest.raises(ForemanError):
        store.start_workflow_instance(_instance("sprint", sprint.id + "-x", other.id))


def test_a_sprints_run_and_its_events_are_written_and_read_by_instance(store: ForemanStore) -> None:
    project, sprint, task, instance = _world(store)

    run = store.save_run(_run("sprint-run", project.id, instance_id=instance.id, status="running"))
    assert run.instance_id == instance.id
    run.status = "completed"
    store.save_run(run)
    event = store.save_event(
        Event(
            id="sprint-event",
            run_id=run.id,
            task_id=None,
            instance_id=instance.id,
            project_id=project.id,
            event_type="agent.message",
            payload={"text": "checked"},
        )
    )
    assert event.seq > 0 and event.instance_id == instance.id

    read = store.get_run("sprint-run")
    assert read.task_id is None and read.instance_id == instance.id and read.status == "completed"
    assert [r.id for r in store.list_runs(instance_id=instance.id)] == ["sprint-run"]
    assert [e.id for e in store.list_events(instance_id=instance.id)] == ["sprint-event"]
    assert [e.id for e in store.list_recent_events(instance_id=instance.id)] == ["sprint-event"]
    assert [e.id for e in store.list_events(run_id=run.id)] == ["sprint-event"]
    # A sprint's events are its tasks', its own and its instance's runs'.
    assert "sprint-event" in [e.id for e in store.list_sprint_events(sprint.id)]
    assert "sprint-event" in [e.id for e in store.list_recent_sprint_events(sprint.id)]
    # Nothing of the sprint's is read as a task's.
    assert "sprint-run" not in [r.id for r in store.list_runs(task_id=task.id)]


def test_a_tasks_rows_carry_its_instance_from_when_it_started(store: ForemanStore) -> None:
    project, _sprint, task, _sprint_instance = _world(store)

    before = store.save_run(_run("before", project.id, task_id=task.id))
    assert before.instance_id is None
    task_instance = store.start_workflow_instance(_instance("task", task.id, project.id))
    after = store.save_run(_run("after", project.id, task_id=task.id))
    assert after.instance_id == task_instance.id
    event = store.save_event(
        Event(id="ev", run_id="after", task_id=task.id, project_id=project.id, event_type="agent.message")
    )
    assert event.instance_id == task_instance.id
    # Written again, the row before its instance is given its task's.
    assert store.save_run(before).instance_id == task_instance.id
    assert {r.id for r in store.list_runs(instance_id=task_instance.id)} == {"before", "after"}
    step = store.queue_worker_step(
        WorkerStep(id="wstep-t", project_id=project.id, task_id=task.id, backend="claude_code")
    )
    assert step.instance_id == task_instance.id


def test_the_transitions_and_facts_take_a_sprints_rows(store: ForemanStore) -> None:
    project, sprint, _task, instance = _world(store)
    store.save_run(_run("sprint-run", project.id, instance_id=instance.id))

    store.write_moves_alone(
        [
            Transition(
                id="move-1",
                project_id=project.id,
                owner_kind="sprint",
                owner_id=sprint.id,
                from_step="tasks",
                to_step="check",
                outcome="done",
                made_by="step",
                run_id="sprint-run",
                visit=1,
                at="2026-12-01T10:00:00+00:00",
            )
        ]
    )
    store.record_facts(
        [
            make_fact(
                project_id=project.id,
                owner_kind="sprint",
                owner_id=sprint.id,
                name="tests.result",
                value={"command": "true", "exit_code": 0, "timed_out": False},
                level=ENGINE_RAN,
                actor="engine",
                step="check",
                visit=1,
                run_id="sprint-run",
                subject="abc",
            )
        ]
    )
    [move] = store.transitions(sprint.id, owner_kind="sprint")
    [fact] = store.facts(sprint.id, owner_kind="sprint")
    assert move.instance_id == instance.id and move.run_id == "sprint-run"
    assert fact.instance_id == instance.id and fact.run_id == "sprint-run"


# --- Totals ----------------------------------------------------------------------------


def test_a_sprints_totals_count_its_own_runs_with_its_tasks(store: ForemanStore, capsys) -> None:
    project, sprint, task, instance = _world(store)
    other, other_sprint, other_task, other_instance = _world(store, "Beta")
    # Filing a task records a run of its own: the counts below are added to it.
    before = store.run_totals(sprint_id=sprint.id)
    filed = store.task_run_totals(sprint_id=sprint.id)[0]["run_count"]
    store.save_run(_run("task-run", project.id, task_id=task.id, cost=1.0, tokens=10, duration=100))
    store.save_run(_run("own-run", project.id, instance_id=instance.id, cost=2.5, tokens=30, duration=400))
    store.save_run(_run("elsewhere", other.id, instance_id=other_instance.id, cost=7.0, tokens=70))

    totals = store.run_totals(sprint_id=sprint.id)
    assert totals["run_count"] == before["run_count"] + 2
    assert totals["total_cost_usd"] == pytest.approx(before["total_cost_usd"] + 3.5)
    assert totals["total_token_count"] == before["total_token_count"] + 40
    assert totals["total_duration_ms"] == before["total_duration_ms"] + 500
    assert store.run_totals(project_id=project.id, sprint_id=sprint.id) == totals
    assert store.run_totals(task_id=task.id)["run_count"] == filed + 1
    assert store.spend_by_sprint([sprint.id, other_sprint.id]) == {
        sprint.id: pytest.approx(before["total_cost_usd"] + 3.5),
        other_sprint.id: pytest.approx(7.0),
    }
    # The per-task rows stay the tasks': the sprint's own run is in no task's.
    rows = store.task_run_totals(sprint_id=sprint.id)
    assert [(row["task_id"], row["run_count"]) for row in rows] == [(task.id, filed + 1)]
    assert other_task.id != task.id


# --- Pruning ---------------------------------------------------------------------------


def test_pruning_keeps_a_sprints_runs_while_its_instance_goes_on_then_removes_them(
    store: ForemanStore,
) -> None:
    project, _sprint, _task, instance = _world(store)
    store.save_run(_run("old-own", project.id, instance_id=instance.id, completed_at=LONG_AGO))
    store.save_event(
        Event(
            id="old-own-event", run_id="old-own", task_id=None, instance_id=instance.id,
            project_id=project.id, event_type="agent.message", timestamp=LONG_AGO,
        )
    )

    assert store.prune_old_events(project_id=project.id, older_than=CUTOFF) == 0
    assert store.prune_old_runs(project_id=project.id, older_than=CUTOFF) == 0
    assert store.get_run("old-own") is not None and store.get_event("old-own-event") is not None

    with store._connection:
        store._connection.execute(
            "UPDATE workflow_instances SET ended_at = %s WHERE id = %s", (CUTOFF, instance.id)
        )
    assert store.strip_old_run_prompts(project_id=project.id, older_than=CUTOFF) == 0
    assert store.prune_old_runs(project_id=project.id, older_than=CUTOFF) == 1
    assert store.get_run("old-own") is None and store.get_event("old-own-event") is None
    # The instance and its ledgers are kept for good.
    assert store.get_workflow_instance(instance.id) is not None


def test_pruning_events_of_an_ended_sprint_instance(store: ForemanStore) -> None:
    project, _sprint, _task, instance = _world(store)
    store.save_run(_run("own", project.id, instance_id=instance.id))
    store.save_event(
        Event(
            id="own-event", run_id="own", task_id=None, instance_id=instance.id,
            project_id=project.id, event_type="agent.message", timestamp=LONG_AGO,
        )
    )
    with store._connection:
        store._connection.execute(
            "UPDATE workflow_instances SET ended_at = %s WHERE id = %s", (CUTOFF, instance.id)
        )
    assert store.prune_old_events(project_id=project.id, older_than=CUTOFF) == 1
    assert store.get_run("own") is not None


# --- A backend's usage window ----------------------------------------------------------


def test_a_backends_usage_window_reads_past_a_sprints_running_run(store: ForemanStore) -> None:
    project, _sprint, _task, instance = _world(store)
    store.save_run(_run("own", project.id, instance_id=instance.id, status="running"))
    wait = store.set_backend_wait(
        project_id=project.id,
        backend="claude_code",
        holder_id="engine-1",
        until_at="2026-12-01T15:00:00+00:00",
        retry_after=None,
        detail="spent",
    )

    # The task an engine runs is a task's run's: a sprint's running run names none.
    assert running_task(store, project.id) is None
    # The steps a wait holds are tasks' steps; the sprint's run is not one, and nothing fails on it.
    assert all(waiting.task.id for waiting in steps_waiting(store, project.id, [wait]))
    assert [w.backend for w in store.list_backend_waits(project.id)] == ["claude_code"]


# --- The worker's protocol -------------------------------------------------------------


def test_a_worker_takes_a_sprints_step_sends_its_events_and_ends_it(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, sprint, _task, instance = _world(store)
        added = workers.add_worker(store, name="box", actor="tests")
        credential = workers.enrol_worker(store, added.enrol_token).credential
        queued = store.queue_worker_step(
            WorkerStep(
                id="wstep-sprint",
                project_id=project.id,
                task_id=None,
                instance_id=instance.id,
                backend="claude_code",
            )
        )
        assert queued.instance_id == instance.id
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    as_worker = {"Authorization": f"Bearer {credential}"}

    polled = client.post(f"{BASE}/worker/poll", json={"wait_seconds": 0}, headers=as_worker)
    assert polled.status_code == 200, polled.text
    assert polled.json()["step"] == {
        "id": "wstep-sprint",
        "project_id": project.id,
        "task_id": None,
        "instance_id": instance.id,
        "backend": "claude_code",
    }
    acquired = client.post(f"{BASE}/worker/steps/wstep-sprint/acquire", headers=as_worker)
    assert acquired.status_code == 200, acquired.text
    body = acquired.json()
    assert body["task_id"] is None and body["instance_id"] == instance.id
    as_step = {"Authorization": f"Bearer {body['step_token']}"}
    fencing = body["fencing"]

    sent = client.post(
        f"{BASE}/worker/steps/wstep-sprint/events",
        json={"fencing": fencing, "events": [{"seq": 1, "event_type": "agent.message", "payload": {"text": "hi"}}]},
        headers=as_step,
    )
    assert sent.status_code == 200, sent.text
    assert sent.json() == {"acknowledged": 1, "cancel": False}
    renewed = client.post(
        f"{BASE}/worker/steps/wstep-sprint/renew", json={"fencing": fencing}, headers=as_step
    )
    assert renewed.status_code == 200 and renewed.json()["cancel"] is False
    # A sprint step's command hold uses the sprint's workflow instance (FOR-309);
    # with no running run for the sprint instance yet, it is refused clearly.
    held = client.post(
        f"{BASE}/worker/steps/wstep-sprint/holds/ask",
        json={"fencing": fencing, "name": "screen"},
        headers=as_step,
    )
    assert held.status_code == 200
    assert held.json()["state"] == "refused"
    assert "No step of this sprint is running" in held.json()["reason"]

    with ForemanStore(database) as store:
        step = store.get_worker_step("wstep-sprint")
        # The gateway counts its tokens for its instance, and lists them by its sprint.
        workers.record_gateway_usage(
            store, step, "anthropic", ModelUsage(model="m", input_tokens=5, output_tokens=7)
        )
        [usage] = gateway_usage(store, project.id)["usage"]
        assert usage["task_id"] is None and usage["sprint_id"] == sprint.id
        assert usage["output_tokens"] == 7
        # The administrator's list of workers names the sprint's step.
        [listed] = list_workers(store)["workers"]
        assert listed["step"]["task_id"] is None
        assert listed["step"]["instance_id"] == instance.id and listed["step"]["sprint_id"] == sprint.id
    assert main(["worker", "list", "--db", database]) == 0
    assert f"running a step of sprint {sprint.id} ({project.id})" in capsys.readouterr().out

    # A spent usage window, as the step's end reports it.
    spent = wire.failure_to_wire(QuotaExhaustedError("The usage window is spent.", retry_after=None))
    finished = client.post(
        f"{BASE}/worker/steps/wstep-sprint/finish",
        json={"fencing": fencing, "result": spent},
        headers=as_step,
    )
    assert finished.status_code == 200, finished.text
    with ForemanStore(database) as store:
        ended = store.get_worker_step("wstep-sprint")
        assert ended.state == "finished" and ended.task_id is None
        assert ended.instance_id == instance.id
        assert ended.result == spent
        assert [e.event_type for e in store.worker_step_events_after("wstep-sprint", 0)] == ["agent.message"]

    assert main(["gateway", "usage", project.id, "--db", database]) == 0
    assert f"sprint {sprint.id}" in capsys.readouterr().out

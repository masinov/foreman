"""Workers and the protocol they speak (ADR-0047 section 4)."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.domain.models import Task
from foreman.domain.settings import SettingsError, settings_of
from foreman.domain.workers import STEP_LEASE_SECONDS
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import MutationError, Mutations, people, workers
from foreman.runner import wire
from foreman.runner.base import (
    AgentEvent,
    AgentRunConfig,
    InfrastructureError,
    PreflightError,
    QuotaExhaustedError,
    run_with_retry,
)
from foreman.runner.worker_steps import WorkerStepRunner
from foreman.services import workers as worker_reads
from foreman.store import ForemanStore
from foreman.store.review_copy import TABLES_EMPTIED_IN_A_COPY
from foreman.store.session_login import UNREADABLE_TABLES
from foreman.worker import ServerRefused, Worker, WorkerState, read_worker_state, write_worker_state

from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from sign_in_support import signed_in_dashboard_app

BASE = "/api/v1"


def _project_and_task(store: ForemanStore, name: str = "Alpha"):
    mutations = Mutations(store, via="tests")
    project = mutations.register_project(
        name=name, repo_path=f"/tmp/{name.lower()}", workflow_id="development"
    )
    task = mutations.file_task(project, title=f"A task of {name}").task
    return project, task


def _enrolled(store: ForemanStore, name: str = "box", **kwargs):
    added = workers.add_worker(store, name=name, actor="tests", **kwargs)
    enrolled = workers.enrol_worker(store, added.enrol_token)
    return enrolled.worker, enrolled.credential


def _config(**changes) -> AgentRunConfig:
    values = dict(
        backend="claude_code",
        model="a-model",
        prompt="Do the work.",
        working_dir=Path("/tmp/somewhere"),
        session_id=None,
        permission_mode="default",
    )
    values.update(changes)
    return AgentRunConfig(**values)


def _queue(store: ForemanStore, project, task, **kwargs):
    """Queue a step as the engine's runner does, without following it."""

    runner = WorkerStepRunner(
        store, project_id=project.id, task_id=task.id, tick_seconds=0.0, poll_seconds=0.01, **kwargs
    )
    following = runner.run(_config())
    # Reading starts the generator: the step is queued at its first look.
    first = next(following)
    assert first.event_type in ("agent.tick", "agent.worker_acquired")
    return following


def _call_through(app):
    """The worker's ``call_server``, answered by the app in this process."""

    def call(server, method, path, body=None, token=None, *, timeout=30.0):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = TestClient(app, base_url="https://testserver").request(
            method, f"{BASE}{path}", json=body, headers=headers
        )
        if response.status_code >= 400:
            answer = response.json()
            raise ServerRefused(
                str(answer.get("error")), status=response.status_code, code=str(answer.get("code"))
            )
        return response.json()

    return call


class _Runner:
    """A harness that does what a test tells it."""

    def __init__(self, behave) -> None:
        self.behave = behave
        self.configs: list[AgentRunConfig] = []
        self.closed = threading.Event()

    def run(self, config: AgentRunConfig):
        self.configs.append(config)
        try:
            yield from self.behave(config)
        finally:
            self.closed.set()


def _start_worker(database: str, credential: str, runner, **kwargs):
    app = create_dashboard_app(database)
    stop = threading.Event()
    worker = Worker(
        "https://testserver",
        credential,
        runners={"claude_code": runner},
        call=_call_through(app),
        poll_seconds=0.2,
        flush_seconds=0.05,
        **kwargs,
    )
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    return stop, thread


# --- Enrolling -------------------------------------------------------------------


def test_a_worker_enrols_once_with_its_one_time_token(store: ForemanStore) -> None:
    added = workers.add_worker(store, name="Box-1", labels=["Windows", "gpu"], actor="tests")

    assert added.worker.name == "box-1"
    assert added.worker.labels == ["gpu", "windows"]
    assert not added.worker.is_enrolled
    enrolled = workers.enrol_worker(store, added.enrol_token)
    assert enrolled.worker.is_enrolled
    assert workers.worker_of_credential(store, enrolled.credential).id == added.worker.id
    with pytest.raises(workers.WorkerRefused, match="used already"):
        workers.enrol_worker(store, added.enrol_token)
    # Neither secret is kept as it was given.
    row = store.get_worker(added.worker.id)
    assert added.enrol_token not in repr(row) and enrolled.credential not in repr(row)


def test_an_enrol_token_lapses_and_a_bad_name_or_label_is_refused(store: ForemanStore) -> None:
    added = workers.add_worker(store, name="late", actor="tests")
    later = lambda: datetime.now(timezone.utc) + timedelta(hours=2)  # noqa: E731

    with pytest.raises(workers.WorkerRefused):
        workers.enrol_worker(store, added.enrol_token, now=later)
    with pytest.raises(MutationError, match="already a worker named late"):
        workers.add_worker(store, name="late")
    with pytest.raises(MutationError, match="worker's name"):
        workers.add_worker(store, name="no spaces please")
    with pytest.raises(MutationError, match="not a label"):
        workers.add_worker(store, name="other", labels=["has space"])
    with pytest.raises(MutationError, match="no project"):
        workers.add_worker(store, name="other", project_ids=["nowhere"])


def test_a_revoked_worker_is_not_known_and_its_step_is_lost(store: ForemanStore) -> None:
    project, task = _project_and_task(store)
    worker, credential = _enrolled(store)
    following = _queue(store, project, task)
    step = workers.offered_step(store, worker)
    acquired = workers.acquire_step(store, worker, step.id)

    workers.revoke_worker(store, "box")

    assert workers.worker_of_credential(store, credential) is None
    assert workers.step_of_token(store, acquired.step_token) is None
    ends = [event for event in following if event.event_type == "agent.error"]
    assert ends and ends[0].payload["worker_lost"] is True


def test_the_worker_tables_are_private_and_never_copied() -> None:
    for table in ("workers", "worker_steps", "worker_step_events"):
        assert table in UNREADABLE_TABLES
        assert table in TABLES_EMPTIED_IN_A_COPY


# --- Which step a worker is offered -------------------------------------------------


def test_a_step_goes_to_a_worker_with_its_labels_that_serves_its_project(
    store: ForemanStore,
) -> None:
    alpha, alpha_task = _project_and_task(store, "Alpha")
    beta, beta_task = _project_and_task(store, "Beta")
    plain, _ = _enrolled(store, "plain")
    windows, _ = _enrolled(store, "win", labels=["windows", "cad"])
    only_beta, _ = _enrolled(store, "beta-only", project_ids=[beta.id])
    following = _queue(store, alpha, alpha_task, labels=["windows"])

    assert workers.offered_step(store, plain) is None
    assert workers.offered_step(store, only_beta) is None
    offered = workers.offered_step(store, windows)
    assert offered is not None and offered.task_id == alpha_task.id
    with pytest.raises(workers.WorkerRefused):
        workers.acquire_step(store, plain, offered.id)
    following.close()

    beta_following = _queue(store, beta, beta_task)
    assert workers.offered_step(store, only_beta).task_id == beta_task.id
    beta_following.close()


def test_a_task_stays_on_the_worker_its_earlier_step_ran_on(store: ForemanStore) -> None:
    project, task = _project_and_task(store)
    first, _ = _enrolled(store, "first")
    second, _ = _enrolled(store, "second")
    following = _queue(store, project, task)
    acquired = workers.acquire_step(store, first, workers.offered_step(store, first).id)
    workers.finish_step(store, acquired.step, acquired.step.fencing, wire.completed())
    list(following)

    again = _queue(store, project, task)

    assert workers.offered_step(store, second) is None
    assert workers.offered_step(store, first) is not None
    again.close()
    # A revoked worker holds no task: its next step goes to whoever can take it.
    workers.revoke_worker(store, "first")
    after = _queue(store, project, task)
    assert workers.offered_step(store, second) is not None
    after.close()


# --- The lease, the fencing number and the events -----------------------------------


def test_one_worker_takes_a_step_and_an_older_fencing_number_is_refused(
    store: ForemanStore,
) -> None:
    project, task = _project_and_task(store)
    one, _ = _enrolled(store, "one")
    two, _ = _enrolled(store, "two")
    following = _queue(store, project, task)
    step = workers.offered_step(store, one)

    acquired = workers.acquire_step(store, one, step.id)

    assert acquired.step.fencing == 1 and acquired.step.config["prompt"] == "Do the work."
    with pytest.raises(workers.WorkerRefused, match="taken by another worker"):
        workers.acquire_step(store, two, step.id)
    assert workers.renew_step(store, acquired.step, 1) is False
    with pytest.raises(workers.WorkerRefused):
        workers.renew_step(store, acquired.step, 0)
    with pytest.raises(workers.WorkerRefused):
        workers.record_step_events(store, acquired.step, 0, [{"seq": 1, "event_type": "agent.message"}])
    with pytest.raises(workers.WorkerRefused):
        workers.finish_step(store, acquired.step, 0, wire.completed())
    following.close()


def test_events_are_numbered_kept_once_and_never_with_a_gap(store: ForemanStore) -> None:
    project, task = _project_and_task(store)
    worker, _ = _enrolled(store)
    following = _queue(store, project, task)
    acquired = workers.acquire_step(store, worker, workers.offered_step(store, worker).id)
    step, fencing = acquired.step, acquired.step.fencing

    def event(seq: int) -> dict:
        return {"seq": seq, "event_type": "agent.message", "payload": {"text": f"line {seq}"}}

    assert workers.record_step_events(store, step, fencing, [event(1), event(2)]) == 2
    # The answer was lost: the batch comes again, with one more.
    assert workers.record_step_events(store, step, fencing, [event(1), event(2), event(3)]) == 3
    # A gap is not taken: the answer says where to send from.
    assert workers.record_step_events(store, step, fencing, [event(5)]) == 3
    with pytest.raises(MutationError, match="An event carries"):
        workers.record_step_events(store, step, fencing, [{"seq": 0, "event_type": "x"}])
    workers.finish_step(store, step, fencing, wire.completed())

    texts = [e.payload["text"] for e in following if e.event_type == "agent.message"]
    assert texts == ["line 1", "line 2", "line 3"]
    # Nothing of what it ran with is kept once the server has read it.
    kept = store.get_worker_step(step.id)
    assert kept.state == "finished" and kept.config == {}
    assert store.worker_step_events_after(step.id, 0) == []


def test_a_worker_that_stops_renewing_loses_its_step(store: ForemanStore) -> None:
    project, task = _project_and_task(store)
    worker, _ = _enrolled(store)
    clock = {"now": datetime.now(timezone.utc)}
    runner = WorkerStepRunner(
        store, project_id=project.id, task_id=task.id, now=lambda: clock["now"], poll_seconds=0.01, tick_seconds=0.0
    )
    following = runner.run(_config())
    next(following)
    acquired = workers.acquire_step(
        store, worker, workers.offered_step(store, worker).id, now=lambda: clock["now"]
    )

    clock["now"] += timedelta(seconds=STEP_LEASE_SECONDS + 1)
    ends = [event for event in following if event.event_type == "agent.error"]

    assert ends[0].payload["worker_lost"] is True
    assert ends[0].payload["lease_expired"] is True
    assert "stopped answering" in ends[0].payload["error"]
    assert store.get_worker_step(acquired.step.id).state == "lost"
    with pytest.raises(workers.WorkerRefused):
        workers.finish_step(store, acquired.step, acquired.step.fencing, wire.completed())


def test_a_lost_worker_is_an_infrastructure_failure_and_the_step_is_queued_again(
    store: ForemanStore,
) -> None:
    project, task = _project_and_task(store)
    worker, _ = _enrolled(store)
    clock = {"now": datetime.now(timezone.utc)}
    runner = WorkerStepRunner(
        store,
        project_id=project.id,
        task_id=task.id,
        now=lambda: clock["now"],
        poll_seconds=0.01,
        tick_seconds=0.0,
        raise_when_lost=True,
    )
    following = run_with_retry(runner, _config(), max_retries=1, sleep=lambda _: None)

    def lose_the_step() -> str:
        """Take the queued step as the worker, then go silent past its lease."""

        while (offered := workers.offered_step(store, worker)) is None:
            next(following)
        acquired = workers.acquire_step(store, worker, offered.id, now=lambda: clock["now"])
        clock["now"] += timedelta(seconds=STEP_LEASE_SECONDS + 1)
        return acquired.step.id

    first = lose_the_step()
    retried = next(event for event in following if event.event_type == "agent.infra_error")
    assert "stopped answering" in retried.payload["error"]
    assert (retried.payload["attempt"], retried.payload.get("retries_exhausted")) == (1, None)
    assert store.get_worker_step(first).state == "lost"

    # The step is queued a second time; a worker lost again ends the retries.
    second = lose_the_step()
    assert second != first
    ended = [event for event in following if event.event_type == "agent.error"]
    assert ended[-1].payload["retries_exhausted"] is True


def test_a_project_says_how_long_its_workers_may_be_silent(store: ForemanStore) -> None:
    project, task = _project_and_task(store)
    worker, _ = _enrolled(store)
    assert workers.step_lease_seconds(store, project.id) == STEP_LEASE_SECONDS

    project.settings["worker_step_lease_seconds"] = 30
    with pytest.raises(SettingsError, match="worker_step_lease_seconds"):
        settings_of(project)
    project.settings["worker_step_lease_seconds"] = 900
    store.save_project(project)
    assert workers.step_lease_seconds(store, project.id) == 900

    clock = {"now": datetime.now(timezone.utc)}
    runner = WorkerStepRunner(
        store, project_id=project.id, task_id=task.id, now=lambda: clock["now"], poll_seconds=0.01, tick_seconds=0.0
    )
    following = runner.run(_config())
    next(following)
    acquired = workers.acquire_step(
        store, worker, workers.offered_step(store, worker).id, now=lambda: clock["now"]
    )
    # Silent for longer than the usual lease and shorter than the project's: still its step.
    clock["now"] += timedelta(seconds=STEP_LEASE_SECONDS + 60)
    assert next(following).event_type != "agent.error"
    assert workers.renew_step(store, acquired.step, acquired.step.fencing, now=lambda: clock["now"]) is False
    clock["now"] += timedelta(seconds=901)
    ends = [event for event in following if event.event_type == "agent.error"]
    assert ends[0].payload["lease_expired"] is True
    assert store.get_worker_step(acquired.step.id).state == "lost"


def test_a_step_the_engine_stops_reading_is_cancelled_at_the_next_renewal(
    store: ForemanStore,
) -> None:
    project, task = _project_and_task(store)
    worker, _ = _enrolled(store)
    following = _queue(store, project, task)
    acquired = workers.acquire_step(store, worker, workers.offered_step(store, worker).id)

    following.close()

    assert workers.renew_step(store, acquired.step, acquired.step.fencing) is True
    # The worker's last word after a cancel is accepted and changes nothing.
    workers.finish_step(store, acquired.step, acquired.step.fencing, wire.cancelled())
    assert store.get_worker_step(acquired.step.id).state == "cancelled"


# --- What goes over the wire ----------------------------------------------------------


def test_a_steps_configuration_and_its_failures_survive_the_wire() -> None:
    from foreman.domain.sandbox import SandboxPolicy

    config = _config(
        disallowed_tools=("Write",),
        env={"A": "1"},
        timeout_seconds=30,
        sandbox=SandboxPolicy(
            allowed_hosts=("example.org",), read_paths=(Path("/srv/x"),), temp_dir=Path("/tmp/t")
        ),
        fallback_prompt="Whole prompt.",
    )

    assert wire.config_from_wire(wire.config_to_wire(config)) == config
    with pytest.raises(QuotaExhaustedError) as quota:
        wire.raise_failure(
            wire.failure_to_wire(
                QuotaExhaustedError("Out of quota.", retry_after="2030-01-01T00:00:00Z", payload={"cost_usd": 1.5})
            )
        )
    assert quota.value.retry_after == "2030-01-01T00:00:00Z" and quota.value.payload == {"cost_usd": 1.5}
    with pytest.raises(PreflightError):
        wire.raise_failure(wire.failure_to_wire(PreflightError("No harness.")))
    with pytest.raises(InfrastructureError, match="boom"):
        wire.raise_failure(wire.failure_to_wire(ValueError("boom")))
    wire.raise_failure(wire.completed())


# --- A worker program against the server ----------------------------------------------


def test_a_worker_runs_a_step_and_the_engine_reads_its_events(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, task = _project_and_task(store)
        _, credential = _enrolled(store)

    def behave(config):
        yield AgentEvent("agent.message", {"text": f"Working in {config.working_dir}"})
        yield AgentEvent("agent.tick")
        yield AgentEvent("agent.completed", {"cost_usd": 0.1})

    harness = _Runner(behave)
    stop, thread = _start_worker(database, credential, harness)
    try:
        with ForemanStore(database) as store:
            runner = WorkerStepRunner(
                store, project_id=project.id, task_id=task.id, poll_seconds=0.02
            )
            events = list(runner.run(_config(prompt="Build it.")))
    finally:
        stop.set()
        thread.join(timeout=10)

    kinds = [event.event_type for event in events if event.event_type != "agent.tick"]
    assert kinds == ["agent.worker_acquired", "agent.message", "agent.completed"]
    assert events[0].payload == {"worker": "box"} or kinds[0] == "agent.worker_acquired"
    assert harness.configs[0].prompt == "Build it."


def test_a_failure_on_the_worker_is_retried_by_the_server(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, task = _project_and_task(store)
        _, credential = _enrolled(store)
    attempts: list[int] = []

    def behave(config):
        attempts.append(1)
        if len(attempts) == 1:
            raise InfrastructureError("The harness fell over.")
        yield AgentEvent("agent.completed", {})

    stop, thread = _start_worker(database, credential, _Runner(behave))
    try:
        with ForemanStore(database) as store:
            runner = WorkerStepRunner(
                store, project_id=project.id, task_id=task.id, poll_seconds=0.02
            )
            events = list(run_with_retry(runner, _config(), sleep=lambda _: None))
    finally:
        stop.set()
        thread.join(timeout=10)

    kinds = [e.event_type for e in events if e.event_type not in ("agent.tick", "agent.worker_acquired")]
    assert kinds == ["agent.infra_error", "agent.completed"]
    assert len(attempts) == 2


def test_stopping_the_step_on_the_server_stops_the_harness_on_the_worker(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, task = _project_and_task(store)
        _, credential = _enrolled(store)

    def behave(config):
        yield AgentEvent("agent.message", {"text": "started"})
        while True:
            time.sleep(0.02)
            yield AgentEvent("agent.message", {"text": "still going"})

    harness = _Runner(behave)
    stop, thread = _start_worker(database, credential, harness)
    try:
        with ForemanStore(database) as store:
            runner = WorkerStepRunner(
                store, project_id=project.id, task_id=task.id, poll_seconds=0.02
            )
            following = runner.run(_config())
            for event in following:
                if event.event_type == "agent.message":
                    break
            # A person's Stop: the engine stops reading.
            following.close()
        assert harness.closed.wait(timeout=10)
    finally:
        stop.set()
        thread.join(timeout=10)


# --- The API's doors --------------------------------------------------------------------


def test_a_workers_secret_opens_the_worker_routes_and_nothing_else(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        added = workers.add_worker(store, name="box", actor="tests")
    person = TestClient(signed_in_dashboard_app(database), base_url="https://testserver")
    anyone = TestClient(create_dashboard_app(database), base_url="https://testserver")

    enrolled = anyone.post(f"{BASE}/worker/enrol", json={"token": added.enrol_token})
    assert enrolled.status_code == 200, enrolled.text
    credential = {"Authorization": f"Bearer {enrolled.json()['credential']}"}

    assert anyone.post(f"{BASE}/worker/enrol", json={"token": added.enrol_token}).status_code == 409
    assert anyone.post(f"{BASE}/worker/poll", json={"wait_seconds": 0}).status_code == 401
    assert person.post(f"{BASE}/worker/poll", json={"wait_seconds": 0}).status_code == 401
    unknown = {"Authorization": "Bearer fmw_nothing"}
    assert anyone.post(f"{BASE}/worker/poll", json={}, headers=unknown).status_code == 401
    polled = anyone.post(f"{BASE}/worker/poll", json={"wait_seconds": 0}, headers=credential)
    assert polled.status_code == 200 and polled.json()["step"] is None
    # A worker's credential is no way into the dashboard.
    assert anyone.get(f"{BASE}/projects", headers=credential).status_code == 403
    assert anyone.get(f"{BASE}/workers", headers=credential).status_code == 403
    listed = person.get(f"{BASE}/workers")
    assert listed.status_code == 200
    assert [worker["name"] for worker in listed.json()["workers"]] == ["box"]
    assert "credential" not in str(listed.json()) and "hash" not in str(listed.json())


def test_the_list_says_which_step_a_worker_runs(store: ForemanStore) -> None:
    project, other = _project_and_task(store)
    task = Task(
        id="t-review", sprint_id=other.sprint_id, project_id=project.id, title="Reviewed", task_key="REV-1",
        status="in_progress", workflow_current_step="review",
    )  # fmt: skip
    store.save_task(task)
    box, _ = _enrolled(store, "box")
    following = _queue(store, project, task)
    workers.acquire_step(store, box, workers.offered_step(store, box).id)

    step = worker_reads.list_workers(store)["workers"][0]["step"]
    assert (step["task_id"], step["step"], step["sprint_title"]) == (task.id, "review", None)
    following.close()


def test_only_an_administrator_lists_the_workers(database: str) -> None:
    signed_in_dashboard_app(database)
    app = create_dashboard_app(database)
    with ForemanStore(database) as store:
        issued = people.add_person(store, login="mia", name="Mia", actor="tests")
        people.set_password_with_link(store, issued.secret, "correct horse battery")
        secret = people.sign_in(store, "mia", "correct horse battery").secret
    from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE

    mia = TestClient(app, base_url="https://testserver")
    mia.cookies.set(SESSION_COOKIE, secret)
    mia.headers[CSRF_HEADER] = "1"

    assert mia.get(f"{BASE}/workers").status_code == 403


# --- Settings and the terminal -----------------------------------------------------------


def test_a_project_says_where_its_steps_run(store: ForemanStore) -> None:
    project, _ = _project_and_task(store)

    assert settings_of(project).steps_run_on == "engine"
    project.settings.update({"steps_run_on": "worker", "worker_labels": "Windows, cad"})
    assert settings_of(project).steps_run_on == "worker"
    assert settings_of(project).worker_labels == ("cad", "windows")
    project.settings["steps_run_on"] = "elsewhere"
    with pytest.raises(SettingsError, match="steps_run_on"):
        settings_of(project)


def test_the_terminal_adds_lists_and_revokes_a_worker(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()

    assert main(["worker", "add", "box", "--label", "windows", "--db", database]) == 0
    out = capsys.readouterr().out
    token = next(line.strip() for line in out.splitlines() if line.strip().startswith("fme_"))
    assert "shown once" in out
    assert main(["worker", "list", "--db", database]) == 0
    assert "box | labels: windows | projects: every project | resources: none | not enrolled yet" in capsys.readouterr().out
    assert main(["worker", "list", "--db", database, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["workers"][0]["name"] == "box"
    with ForemanStore(database) as store:
        workers.enrol_worker(store, token)
    assert main(["worker", "revoke", "box", "--db", database]) == 0
    assert main(["worker", "list", "--db", database]) == 0
    assert "revoked" in capsys.readouterr().out
    assert main(["worker", "revoke", "nobody", "--db", database]) == 1


def test_a_machine_enrols_and_keeps_its_credential_for_itself(
    database: str, tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with ForemanStore(database) as store:
        store.initialize()
        added = workers.add_worker(store, name="box", actor="tests")
    app = create_dashboard_app(database)
    monkeypatch.setattr("foreman.cli.workers.call_server", _call_through(app))

    assert main(["worker", "run", "--once"]) == 1
    assert "not enrolled" in capsys.readouterr().err
    assert main(["worker", "enrol", "--server", "https://testserver", "--token", added.enrol_token]) == 0

    state = read_worker_state()
    assert state is not None and state.name == "box" and state.credential.startswith("fmw_")
    kept = tmp_path / "foreman" / "worker.toml"
    assert kept.stat().st_mode & 0o777 == 0o600
    assert state.credential not in capsys.readouterr().out
    assert main(["worker", "enrol", "--server", "https://testserver", "--token", added.enrol_token]) == 1
    write_worker_state(WorkerState(server="s", credential="fmw_x"), path=kept)
    assert main(["worker", "forget"]) == 0
    assert read_worker_state() is None


# --- The engine, with its steps on a worker ------------------------------------------------


class EngineOnAWorkerTests(OrchestratorTestCase):
    def test_a_task_runs_through_its_workflow_with_its_agent_steps_on_a_worker(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            store.save_project(project)
            _, credential = _enrolled(store)
            harness = ScriptedNativeRunner(
                {
                    1: InfrastructureError("transient backend failure"),
                    2: lambda config: self._native_developer_success(config),
                    3: lambda config: self._native_reviewer_approve(config),
                }
            )
            stop, thread = _start_worker(str(db_path), credential, harness)
            try:
                orchestrator = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    # The engine's own harness is never started.
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                )
                result = orchestrator.run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            self.assertEqual(result.stop_reason, "sprint_resolved")
            self.assertEqual(store.get_task(task.id).status, "done")
            self.assertEqual(harness.call_count, 3)
            develop = next(
                run for run in store.list_runs(task_id=task.id) if run.workflow_step == "develop"
            )
            self.assertEqual(develop.retry_count, 1)
            self.assertEqual(develop.session_id, "dev-session")
            kinds = [event.event_type for event in store.list_events(task_id=task.id)]
            self.assertIn("agent.worker_acquired", kinds)
            self.assertEqual(
                store._connection.execute("SELECT count(*) FROM worker_step_events").fetchone()[0], 0
            )


# --- Last seen and the step a worker runs ------------------------------------------------


def test_a_worker_running_a_step_is_seen_at_each_call_of_the_step(store: ForemanStore) -> None:
    project, task = _project_and_task(store)
    worker, credential = _enrolled(store)
    start = datetime.now(timezone.utc).replace(microsecond=0)
    clock = {"now": start}
    following = _queue(store, project, task)
    workers.worker_of_credential(store, credential, now=lambda: clock["now"])
    acquired = workers.acquire_step(
        store, worker, workers.offered_step(store, worker).id, now=lambda: clock["now"]
    )

    def last_seen() -> datetime:
        return datetime.fromisoformat(str(store.get_worker(worker.id).last_seen_at).replace("Z", "+00:00"))

    assert last_seen() == start
    # An hour of renewals and events on the step's own credential, and no poll.
    clock["now"] = start + timedelta(hours=1)
    step = workers.step_of_token(store, acquired.step_token, now=lambda: clock["now"])
    assert step is not None and step.id == acquired.step.id
    assert last_seen() == start + timedelta(hours=1)
    # A call within a few seconds of the last one written writes nothing.
    clock["now"] = start + timedelta(hours=1, seconds=3)
    workers.step_of_token(store, acquired.step_token, now=lambda: clock["now"])
    assert last_seen() == start + timedelta(hours=1)
    clock["now"] = start + timedelta(hours=1, seconds=11)
    workers.worker_of_credential(store, credential, now=lambda: clock["now"])
    assert last_seen() == start + timedelta(hours=1, seconds=11)
    following.close()


def test_the_worker_list_shows_the_step_a_worker_runs(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, task = _project_and_task(store)
        busy, _ = _enrolled(store, "busy")
        _enrolled(store, "idle")
        following = _queue(store, project, task)
        acquired = workers.acquire_step(store, busy, workers.offered_step(store, busy).id)
        later = datetime.now(timezone.utc) + timedelta(minutes=5)
        workers.step_of_token(store, acquired.step_token, now=lambda: later)

        assert main(["worker", "list", "--db", database]) == 0
        lines = capsys.readouterr().out.splitlines()
        busy_line = next(line for line in lines if line.startswith("- busy"))
        idle_line = next(line for line in lines if line.startswith("- idle"))
        assert f"running a step of {task.task_key} {task.title} ({project.id})" in busy_line
        assert later.strftime("%Y-%m-%d") in busy_line and "last seen" in busy_line
        assert idle_line.endswith("| idle")

        assert main(["worker", "list", "--db", database, "--json"]) == 0
        listed = {w["name"]: w for w in json.loads(capsys.readouterr().out)["workers"]}
        assert listed["busy"]["step"]["id"] == acquired.step.id
        assert listed["busy"]["step"]["task_key"] == task.task_key
        assert listed["idle"]["step"] is None

        workers.finish_step(store, acquired.step, acquired.step.fencing, wire.completed())
        list(following)
        assert main(["worker", "list", "--db", database, "--json"]) == 0
        listed = {w["name"]: w for w in json.loads(capsys.readouterr().out)["workers"]}
        assert listed["busy"]["step"] is None


def test_a_poll_names_the_servers_commit_and_a_worker_reports_its_self_update(
    database: str, capsys
) -> None:
    from foreman.program_code import running_code

    with ForemanStore(database) as store:
        store.initialize()
        added = workers.add_worker(store, name="box", actor="tests")
        credential = {
            "Authorization": f"Bearer {workers.enrol_worker(store, added.enrol_token).credential}"
        }
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")

    polled = client.post(f"{BASE}/worker/poll", json={"wait_seconds": 0}, headers=credential)
    assert polled.json()["server_code"] == running_code().to_dict()
    assert polled.json()["server_code"]["commit"]  # the tests run from a checkout

    report = {
        "outcome": "updated",
        "message": "Updated from abc to def; starting again.",
        "server_commit": "d" * 40,
        "from_commit": "a" * 40,
        "to_commit": "d" * 40,
    }
    assert client.post(f"{BASE}/worker/self-update", json=report).status_code == 401
    told = client.post(f"{BASE}/worker/self-update", json=report, headers=credential)
    assert told.status_code == 200, told.text
    refused = client.post(
        f"{BASE}/worker/self-update", json={**report, "outcome": "whatever"}, headers=credential
    )
    assert refused.status_code == 400

    with ForemanStore(database) as store:
        kept = store.get_worker_by_name("box").self_update
    assert kept["outcome"] == "updated" and kept["to_commit"] == "d" * 40 and kept["at"]
    assert main(["worker", "list", "--db", database]) == 0
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("- box"))
    assert "self-update updated at" in line and "starting again" in line
    assert main(["worker", "list", "--db", database, "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["workers"][0]
    assert listed["self_update"]["message"] == report["message"]

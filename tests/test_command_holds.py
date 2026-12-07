"""An agent holds a resource for one command: ``foreman resource hold`` (ADR-0051 decision 9, R3)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from foreman.cli.resource_hold import (
    EXIT_LIMIT,
    EXIT_NOT_IN_TURN,
    EXIT_REFUSED,
    broker_call,
    run_held,
)
from foreman.domain.models import Run
from foreman.domain.resources import HOLD_KIND_COMMAND
from foreman.domain.workers import WorkerStep
from foreman.engine.command_holds import (
    HOLD_ENDED_EVENT,
    HOLD_REFUSED_EVENT,
    HOLD_TAKEN_EVENT,
    HOLD_WAIT_EVENT,
    CommandHolds,
    EngineHoldBackend,
    HoldPlace,
)
from foreman.mutations import resources
from foreman.runner.hold_broker import HOLD_TOKEN_ENV, HOLD_URL_ENV, HoldBroker
from foreman.runner.worker_steps import _for_a_worker
from foreman.store import ForemanStore
from foreman.worker import Worker

from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from foreman.engine.orchestrator import ForemanOrchestrator
from test_workers import _call_through, _config, _enrolled, _project_and_task


# --- Setting up ------------------------------------------------------------------


def _running(store: ForemanStore, project, task, step: str = "develop") -> Run:
    """The task's step is running: an agent's run, as the engine starts one."""

    return store.save_run(
        Run(
            id=f"run-{task.id}-{step}",
            task_id=task.id,
            project_id=project.id,
            role_id="developer",
            workflow_step=step,
            agent_backend="claude_code",
            status="running",
        )
    )


def _two_tasks(store: ForemanStore):
    project, first = _project_and_task(store, "Alpha")
    other, second = _project_and_task(store, "Beta")
    resources.add_resource(store, "staging", holders=1, host_level=True)
    resources.use_server_resource(store, "staging", project.id)
    resources.use_server_resource(store, "staging", other.id)
    _running(store, project, first)
    _running(store, other, second)
    return (project, first), (other, second)


def _place(project, task, worker_id: str | None = None) -> HoldPlace:
    return HoldPlace(project_id=project.id, task_id=task.id, worker_id=worker_id, holder_id="tests")


def _broker(database: str, project, task) -> tuple[HoldBroker, EngineHoldBackend]:
    backend = EngineHoldBackend(lambda: ForemanStore(database), _place(project, task))
    return HoldBroker(backend).start(), backend


def _events(store: ForemanStore, task_id: str, event_type: str):
    return [e for e in store.list_events(task_id=task_id) if e.event_type == event_type]


def _holds(store: ForemanStore, name: str = "staging"):
    resource = store.find_resource(name)
    return store.resource_holders([resource.id]).get(resource.id, [])


def _hold_cli(broker: HoldBroker, *args: str, cwd: Path) -> subprocess.Popen:
    """``foreman resource hold`` as an agent's shell runs it: with the step's broker in its environment."""

    env = {**os.environ, **broker.env()}
    env.pop("FOREMAN_DB", None)
    return subprocess.Popen(
        [sys.executable, "-m", "foreman", "resource", "hold", *args],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# --- One after the other -----------------------------------------------------------


def test_two_commands_asking_for_a_resource_of_one_holder_run_one_after_the_other(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), (beta, second) = _two_tasks(store)
    log = tmp_path / "log.txt"
    # Each command writes when it starts and when it ends, and runs a while.
    code = (
        "import sys, time; f = open(sys.argv[1], 'a'); f.write(f'start {sys.argv[2]} {time.time()}\\n'); "
        "f.flush(); time.sleep(1.5); f.write(f'end {sys.argv[2]} {time.time()}\\n'); f.close()"
    )
    brokers = [_broker(database, alpha, first), _broker(database, beta, second)]
    try:
        processes = [
            _hold_cli(broker, "staging", "--", *_python(code), str(log), tag, cwd=tmp_path)
            for (broker, _), tag in zip(brokers, ("a", "b"))
        ]
        outputs = [process.communicate(timeout=60) for process in processes]
    finally:
        for broker, backend in brokers:
            broker.close()
            backend.close()

    assert [process.returncode for process in processes] == [0, 0], outputs
    lines = [line.split() for line in log.read_text().splitlines()]
    assert [(kind, tag) for kind, tag, _ in lines] in (
        [("start", "a"), ("end", "a"), ("start", "b"), ("end", "b")],
        [("start", "b"), ("end", "b"), ("start", "a"), ("end", "a")],
    )
    # The second started after the first ended.
    assert float(lines[2][2]) >= float(lines[1][2])
    waiter = "b" if lines[0][1] == "a" else "a"
    said = outputs[0 if waiter == "a" else 1][1]
    assert "waiting for staging" in said

    with ForemanStore(database) as store:
        assert _holds(store) == []
        waited_task = second if waiter == "b" else first
        assert len(_events(store, waited_task.id, HOLD_WAIT_EVENT)) == 1
        for task in (first, second):
            [taken] = _events(store, task.id, HOLD_TAKEN_EVENT)
            assert taken.payload["name"] == "staging"
            assert taken.run_id == f"run-{task.id}-develop"
            [ended] = _events(store, task.id, HOLD_ENDED_EVENT)
            assert ended.payload["ended"] == "done"
            assert ended.payload["exit_code"] == 0


def test_a_command_takes_its_turn_after_the_steps_and_commands_that_asked_before(
    database: str,
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), (beta, second) = _two_tasks(store)
        third_project, third = _project_and_task(store, "Gamma")
        resources.use_server_resource(store, "staging", third_project.id)
        _running(store, third_project, third)
        holds = CommandHolds(store)

        held = holds.ask(_place(alpha, first), "staging")
        assert held["state"] == "held"
        assert holds.ask(_place(beta, second), "staging")["state"] == "waiting"
        waiting = holds.ask(_place(third_project, third), "staging")
        assert waiting["state"] == "waiting"
        assert "asked for first by 1" in waiting["reason"]

        holds.give_back(_place(alpha, first), held["hold_id"])
        # Free now, but the one that asked first goes first.
        assert holds.ask(_place(third_project, third), "staging")["state"] == "waiting"
        assert holds.ask(_place(beta, second), "staging")["state"] == "held"


# --- A time limit ------------------------------------------------------------------


def test_a_command_that_outlives_its_limit_is_ended_and_the_resource_is_free(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), _ = _two_tasks(store)
    pid_file = tmp_path / "pid"
    code = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)"
    broker, backend = _broker(database, alpha, first)
    started = time.monotonic()
    try:
        process = _hold_cli(
            broker, "staging", "--limit-seconds", "2", "--", *_python(code), str(pid_file), cwd=tmp_path
        )
        _, err = process.communicate(timeout=60)
    finally:
        broker.close()
        backend.close()

    assert process.returncode == EXIT_LIMIT, err
    assert time.monotonic() - started < 30
    assert "outlived its limit" in err
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    with ForemanStore(database) as store:
        assert _holds(store) == []
        [ended] = _events(store, first.id, HOLD_ENDED_EVENT)
        assert ended.payload["ended"] == "limit"


def test_the_hold_is_given_back_at_its_limit_whatever_its_command_does(database: str) -> None:
    """The limit is the database's too: a command that renews past it holds nothing."""

    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), (beta, second) = _two_tasks(store)
        holds = CommandHolds(store)
        held = holds.ask(_place(alpha, first), "staging", limit_seconds=1)
        assert held["state"] == "held"
        [lease] = _holds(store)
        assert lease.hold_kind == HOLD_KIND_COMMAND and lease.limit_at is not None
        assert holds.renew(_place(alpha, first), held["hold_id"])["held"] is True
        time.sleep(1.3)
        assert holds.renew(_place(alpha, first), held["hold_id"])["held"] is False
        assert _holds(store) == []
        assert holds.ask(_place(beta, second), "staging")["state"] == "held"


def test_a_limit_past_the_longest_is_refused(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), _ = _two_tasks(store)
        answer = CommandHolds(store).ask(_place(alpha, first), "staging", limit_seconds=10**7)
        assert answer["state"] == "refused"
        assert "at most" in answer["reason"]


# --- Refused -----------------------------------------------------------------------


def test_a_step_that_holds_a_resource_and_would_wait_for_another_is_refused_with_the_reason(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), (beta, second) = _two_tasks(store)
        resources.add_resource(store, "screen", holders=1, host_level=True)
        resources.use_server_resource(store, "screen", alpha.id)
        resources.use_server_resource(store, "screen", beta.id)
        holds = CommandHolds(store)
        # Alpha's step holds the screen; Beta's holds staging.
        assert holds.ask(_place(alpha, first), "screen")["state"] == "held"
        assert holds.ask(_place(beta, second), "staging")["state"] == "held"

    broker, backend = _broker(database, alpha, first)
    try:
        process = _hold_cli(broker, "staging", "--", *_python("print('ran')"), cwd=tmp_path)
        out, err = process.communicate(timeout=60)
    finally:
        broker.close()
        backend.close()

    assert process.returncode == EXIT_REFUSED, err
    assert "ran" not in out
    assert "this step holds screen" in err
    assert "staging is held by" in err
    assert "wait for each other" in err
    with ForemanStore(database) as store:
        [refused] = _events(store, first.id, HOLD_REFUSED_EVENT)
        assert refused.payload["name"] == "staging"
        # It waits for nothing: Beta's next ask is not behind it.
        assert store.open_resource_waits(kind=None) == []
        holds = CommandHolds(store)
        # A step holding a resource may still take one that is free.
        resources.add_resource(store, "licence", holders=1, host_level=True)
        resources.use_server_resource(store, "licence", alpha.id)
        assert holds.ask(_place(alpha, first), "licence")["state"] == "held"


def test_what_a_command_cannot_hold_is_said(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), _ = _two_tasks(store)
        holds = CommandHolds(store)
        assert "merge step only" in holds.ask(_place(alpha, first), "merge")["reason"]
        assert "neither" in holds.ask(_place(alpha, first), "nothing-here")["reason"]
        resources.add_resource(store, "bucket", host_level=True)
        resources.use_server_resource(store, "bucket", alpha.id)
        assert holds.ask(_place(alpha, first), "bucket")["state"] == "unheld"
        # A step's own hold covers its commands.
        store.take_resources(
            project_id=alpha.id, task_id=first.id, step="develop", holder_id="tests",
            lease_token="step-token", needs=("staging",),
            plans=((store.find_resource("staging").id,),),
        )
        answer = holds.ask(_place(alpha, first), "staging")
        assert answer["state"] == "unheld" and "holds staging already" in answer["reason"]


# --- Waiting no longer than asked -----------------------------------------------------


def test_a_command_whose_turn_does_not_come_in_time_is_not_run(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), (beta, second) = _two_tasks(store)
        CommandHolds(store).ask(_place(beta, second), "staging")

    broker, backend = _broker(database, alpha, first)
    out = io.StringIO()
    try:
        code = run_held(
            "staging",
            _python("raise SystemExit(9)"),
            call=broker_call(broker.url, broker.token),
            wait_seconds=0.5,
            out=out,
            ask_again_seconds=0.1,
        )
    finally:
        broker.close()
        backend.close()
    assert code == EXIT_NOT_IN_TURN
    assert "did not come free within" in out.getvalue()
    with ForemanStore(database) as store:
        assert store.open_resource_waits(kind=None) == []


# --- The broker ------------------------------------------------------------------------


def test_the_broker_answers_only_with_its_secret_and_gives_back_what_its_step_left(
    database: str,
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        (alpha, first), _ = _two_tasks(store)
    broker, backend = _broker(database, alpha, first)
    request = urllib.request.Request(
        f"{broker.url}/ask",
        data=json.dumps({"name": "staging"}).encode(),
        headers={"Authorization": "Bearer not-the-secret"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=10)
    assert refused.value.code == 401
    held = broker_call(broker.url, broker.token)("ask", {"name": "staging"})
    assert held["state"] == "held"
    broker.close()
    backend.close()
    with ForemanStore(database) as store:
        assert _holds(store) == []
        [ended] = _events(store, first.id, HOLD_ENDED_EVENT)
        assert ended.payload["ended"] == "step_ended"


def test_outside_a_step_there_is_nobody_to_ask(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in (HOLD_URL_ENV, HOLD_TOKEN_ENV)}
    done = subprocess.run(
        [sys.executable, "-m", "foreman", "resource", "hold", "staging", "--", "true"],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 2
    assert "inside a step Foreman runs" in done.stderr


# --- A worker's step ----------------------------------------------------------------------


def test_a_workers_step_holds_a_server_resource_through_the_workers_connection(
    database: str, tmp_path: Path
) -> None:
    from foreman.api.app import create_dashboard_app

    with ForemanStore(database) as store:
        store.initialize()
        project, task = _project_and_task(store)
        resources.add_resource(store, "staging", holders=1, host_level=True)
        resources.use_server_resource(store, "staging", project.id)
        _running(store, project, task)
        _enrolled_worker, credential = _enrolled(store)
        step = store.queue_worker_step(
            WorkerStep(
                id=f"wstep-{task.id}",
                project_id=project.id,
                task_id=task.id,
                backend="claude_code",
                config=_for_a_worker(_config(working_dir=tmp_path)),
            )
        )

    started = tmp_path / "started"
    go = tmp_path / "go"
    seen: dict[str, object] = {}

    class _Agent:
        """A harness whose agent runs one command holding staging."""

        def run(self, config):
            env = {**os.environ, **config.env}
            seen["env"] = dict(config.env)
            code = (
                "import pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text('x'); "
                "deadline = time.time() + 60\n"
                "while not pathlib.Path(sys.argv[2]).exists() and time.time() < deadline: time.sleep(0.05)"
            )
            done = subprocess.run(
                [sys.executable, "-m", "foreman", "resource", "hold", "staging", "--",
                 *_python(code), str(started), str(go)],
                env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120,
            )
            seen["returncode"] = done.returncode
            seen["stderr"] = done.stderr
            yield from ()

    app = create_dashboard_app(database)
    worker = Worker(
        "https://testserver",
        credential,
        runners={"claude_code": _Agent()},
        call=_call_through(app),
        flush_seconds=0.05,
    )
    thread = threading.Thread(target=worker.run_step, args=(step.id,), daemon=True)
    thread.start()
    deadline = time.monotonic() + 60
    while not started.exists():
        assert time.monotonic() < deadline, seen
        time.sleep(0.05)
    with ForemanStore(database) as store:
        [lease] = _holds(store)
        assert lease.task_id == task.id
        assert lease.hold_kind == HOLD_KIND_COMMAND
        assert lease.holder_id == f"worker-step:{step.id}"
    go.write_text("go")
    thread.join(60)
    assert not thread.is_alive()

    assert seen["returncode"] == 0, seen.get("stderr")
    # The agent was given the worker's broker, never the step's credential.
    env = seen["env"]
    assert env[HOLD_URL_ENV].startswith("http://127.0.0.1:")
    assert not any("fms_" in str(value) for value in env.values())
    with ForemanStore(database) as store:
        assert _holds(store) == []
        assert len(_events(store, task.id, HOLD_TAKEN_EVENT)) == 1
        [ended] = _events(store, task.id, HOLD_ENDED_EVENT)
        assert ended.payload["ended"] == "done"


# --- A step the engine runs ------------------------------------------------------------------


class EngineStepHoldsTests(OrchestratorTestCase):
    def test_an_agent_in_a_step_the_engine_runs_holds_a_resource_for_one_command(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        seen: dict[str, object] = {}

        def developer(config):
            env = {**os.environ, **config.env}
            assert "FOREMAN_DB" not in config.env
            done = subprocess.run(
                [sys.executable, "-m", "foreman", "resource", "hold", "staging", "--",
                 *_python("print('used staging')")],
                env=env, cwd=config.working_dir, capture_output=True, text=True, timeout=120,
            )
            seen.update(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)
            return self._native_developer_success(config)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            resources.add_resource(store, "staging", holders=1, host_level=True)
            resources.use_server_resource(store, "staging", project.id)
            runner = ScriptedNativeRunner(
                {1: developer, 2: lambda config: self._native_reviewer_approve(config)}
            )
            orchestrator = ForemanOrchestrator(
                store, roles=self.roles, workflows=self.workflows,
                agent_runners={"claude_code": runner},
            )
            orchestrator.run_project(project.id)

            self.assertEqual(seen.get("returncode"), 0, seen.get("stderr"))
            self.assertIn("used staging", str(seen["stdout"]))
            self.assertIn(HOLD_URL_ENV, runner.capture(1).env)
            [taken] = _events(store, task.id, HOLD_TAKEN_EVENT)
            develop_run = store.get_run(taken.run_id)
            self.assertEqual(develop_run.workflow_step, "develop")
            [ended] = _events(store, task.id, HOLD_ENDED_EVENT)
            self.assertEqual(ended.payload["ended"], "done")
            self.assertEqual(_holds(store), [])
            self.assertEqual(store.get_task(task.id).status, "done")

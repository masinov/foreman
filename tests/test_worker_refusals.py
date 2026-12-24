"""A worker's step is not left hanging when the server fails or refuses its events (FOR-375).

Two moments of a step on a worker, each through the HTTP routes: the claim
(``acquire``), where nothing may fail once the step is the worker's
(FOR-F227), and a batch of events the server refuses, which ends the step
with the reason on the run's record (FOR-F180).
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from unittest import mock

import pytest
from starlette.testclient import TestClient

import test_workers as worker_tests
from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from foreman.api.app import create_dashboard_app
from foreman.domain.gateway import GatewayError
from foreman.domain.given import STEP_GIVEN
from foreman.domain.workers import WorkerStep
from foreman.engine.commands import CommandEnd, CommandRequest, WorkerCommands
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.step_notes import NOTES_HANDOVER_KEY
from foreman.mutations import Mutations
from foreman.runner.base import AgentEvent, run_with_retry
from foreman.runner.command import FINISHED
from foreman.runner.worker_steps import WorkerStepRunner
from foreman.store import ForemanStore
from foreman.worker import ServerRefused, Worker
from foreman.worker.program import RETRY_SECONDS

BASE = "/api/v1"
NOTES_FAILED = "engine.step_notes_failed"


def _client(database: str) -> TestClient:
    return TestClient(
        create_dashboard_app(database), base_url="https://testserver", raise_server_exceptions=False
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- The claim ------------------------------------------------------------------------------


def _queued(database: str, *, config: dict | None = None):
    with ForemanStore(database) as store:
        store.initialize()
        project, task = worker_tests._project_and_task(store)
        project.settings = {**project.settings, "notes": True}
        store.save_project(project)
        _, credential = worker_tests._enrolled(store)
        step = store.queue_worker_step(
            WorkerStep(
                id="wstep-claim",
                project_id=project.id,
                task_id=task.id,
                backend="claude_code",
                config=config or {"backend": "claude_code", "prompt": "Do the work."},
            )
        )
    return project, task, step, credential


def test_a_claim_whose_notes_fail_still_hands_the_step_over(database: str) -> None:
    # Metadata nobody can read: `base_parts` is not a list.
    config = {
        "backend": "claude_code",
        "prompt": "Do the work.",
        NOTES_HANDOVER_KEY: {"base_prompt": "Do the work.", "base_parts": 7},
    }
    project, task, step, credential = _queued(database, config=config)

    answer = _client(database).post(
        f"{BASE}/worker/steps/{step.id}/acquire", headers=_bearer(credential)
    )

    assert answer.status_code == 200, answer.text
    assert answer.json()["config"] == {"backend": "claude_code", "prompt": "Do the work."}
    with ForemanStore(database) as store:
        assert store.get_worker_step(step.id).state == "running"
        # The step has no run here: the failure is the project's, and names the task.
        [event] = [e for e in store.list_recent_events(project_id=project.id) if e.event_type == NOTES_FAILED]
    assert event.payload["task_id"] == task.id
    assert event.payload["worker"] == "box"
    assert "TypeError" in event.payload["error"]


def test_a_claim_is_answered_even_when_the_notes_failure_cannot_be_recorded(
    database: str, caplog
) -> None:
    _, _, step, credential = _queued(database)
    client = _client(database)
    with (
        mock.patch(
            "foreman.engine.step_notes.notes_for_step", side_effect=RuntimeError("the database went away")
        ),
        mock.patch.object(ForemanStore, "save_event", side_effect=RuntimeError("still away")),
    ):
        answer = client.post(f"{BASE}/worker/steps/{step.id}/acquire", headers=_bearer(credential))

    assert answer.status_code == 200, answer.text
    assert answer.json()["config"]["prompt"] == "Do the work."
    assert "the database went away" in caplog.text and "still away" in caplog.text


@pytest.mark.parametrize("fails", ["configured_providers", "workers.step_lease_seconds"])
def test_a_claim_that_answers_with_an_error_leaves_the_step_waiting(database: str, fails: str) -> None:
    _, _, step, credential = _queued(database)
    client = _client(database)
    path = f"{BASE}/worker/steps/{step.id}/acquire"
    with mock.patch(f"foreman.api.routers.workers.{fails}", side_effect=GatewayError("not valid TOML")):
        assert client.post(path, headers=_bearer(credential)).status_code == 500
    with ForemanStore(database) as store:
        assert store.get_worker_step(step.id).state == "queued"
    # Once what failed is right again, the same step is taken.
    assert client.post(path, headers=_bearer(credential)).status_code == 200


def test_a_worker_waits_before_it_asks_again_for_a_step_the_server_failed_to_give() -> None:
    slept: list[float] = []

    def worker_told(status: int) -> Worker:
        def call(*_args, **_kwargs):
            raise ServerRefused("no", status=status)

        return Worker("https://testserver", "c", runners={}, call=call, sleep=slept.append)

    assert worker_told(409).run_step("wstep-1") is False
    assert slept == []  # another worker took it: ask for the next at once
    assert worker_told(500).run_step("wstep-1") is False
    assert slept == [RETRY_SECONDS]


# --- A refused batch ----------------------------------------------------------------------------


def _acquired(database: str):
    """A step followed as the engine follows an agent's, and taken through the route."""

    store = ForemanStore(database)
    store.initialize()
    project, task = worker_tests._project_and_task(store)
    worker, credential = worker_tests._enrolled(store)
    looks = iter(range(1000))

    def look_again(seconds: float) -> None:
        """A step nothing ends would be followed until its lease runs out: fail instead."""

        assert next(looks, None) is not None, "the step was left hanging"
        time.sleep(seconds)

    runner = WorkerStepRunner(
        store,
        project_id=project.id,
        task_id=task.id,
        tick_seconds=0.0,
        poll_seconds=0.01,
        raise_when_lost=True,
        sleep=look_again,
    )
    following = run_with_retry(runner, worker_tests._config(), sleep=lambda _: None)
    next(following)
    [step] = store.queued_worker_steps(worker.id)
    client = _client(database)
    taken = client.post(f"{BASE}/worker/steps/{step.id}/acquire", headers=_bearer(credential)).json()
    return store, client, step.id, taken, following


@pytest.mark.parametrize(
    "body, said",
    [
        ({"events": [{"seq": 2, "event_type": "engine.merge", "payload": {}}]}, "engine.merge"),
        ({"events": [{"seq": 0, "event_type": "agent.message"}]}, "An event carries"),
        # Refused before the route reads an event: not a list, not objects.
        ({"events": "all of them"}, "events"),
        ({"events": ["agent.message"]}, "events"),
    ],
)
def test_a_refused_batch_ends_the_step_with_its_reason_and_is_not_sent_again(
    database: str, body: dict, said: str
) -> None:
    store, client, step_id, taken, following = _acquired(database)
    with store:
        path = f"{BASE}/worker/steps/{step_id}/events"
        headers = _bearer(taken["step_token"])
        kept = {"seq": 1, "event_type": "agent.message", "payload": {"text": "before it"}}
        assert client.post(
            path, json={"fencing": taken["fencing"], "events": [kept]}, headers=headers
        ).status_code == 200

        answer = client.post(path, json={"fencing": taken["fencing"], **body}, headers=headers)
        assert answer.status_code == 400, answer.text
        assert said in answer.json()["error"]

        events = [e for e in following if e.event_type != "agent.tick"]
        # What it sent before is read, then the refusal, and no attempt after it.
        assert [e.event_type for e in events] == ["agent.worker_acquired", "agent.message", "agent.error"]
        assert events[-1].payload["events_refused"] is True
        assert "refused the events" in events[-1].payload["error"]
        assert answer.json()["error"] in events[-1].payload["error"]
        assert store.queued_worker_steps("any") == []
        assert store.get_worker_step(step_id).state == "lost"

        # The worker has nothing left to say of it.
        for call in ("events", "renew", "finish"):
            late = client.post(
                f"{BASE}/worker/steps/{step_id}/{call}", json={"fencing": taken["fencing"]}, headers=headers
            )
            assert late.status_code == 409, late.text


def test_a_refused_batch_with_an_older_number_does_not_end_the_step(database: str) -> None:
    store, client, step_id, taken, following = _acquired(database)
    with store:
        answer = client.post(
            f"{BASE}/worker/steps/{step_id}/events",
            json={"fencing": taken["fencing"] - 1, "events": [{"seq": 1, "event_type": "engine.merge"}]},
            headers=_bearer(taken["step_token"]),
        )
        assert answer.status_code == 409, answer.text
        assert store.get_worker_step(step_id).state == "running"
        following.close()


def test_a_long_refusal_is_kept_short_and_on_one_line(database: str) -> None:
    store, client, step_id, taken, following = _acquired(database)
    with store:
        client.post(
            f"{BASE}/worker/steps/{step_id}/events",
            json={"fencing": taken["fencing"], "events": [{"seq": 1, "event_type": "x" * 100_000}]},
            headers=_bearer(taken["step_token"]),
        )
        error = [e for e in following if e.event_type == "agent.error"][-1].payload["error"]
        assert len(error) < 3000 and "\n" not in error


def test_a_command_whose_events_are_refused_could_not_be_run_and_is_not_lost(
    database: str, tmp_path: Path
) -> None:
    """Also when its end was read before the refused batch: no result is taken from that stream."""

    repo = tmp_path / "repo"
    repo.mkdir()

    for args in (
        ["init", "-q"],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "one"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    with ForemanStore(database) as store:
        store.initialize()
        project, task = worker_tests._project_and_task(store)
        worker, credential = worker_tests._enrolled(store)
        commands = WorkerCommands(store, project_id=project.id, task_id=task.id, tick_seconds=0.0)
        following = commands.follow(
            commands.start(CommandRequest("true", repo, timeout_seconds=60))
        )
        next(following)
        [step] = store.queued_worker_steps(worker.id)
        client = _client(database)
        taken = client.post(f"{BASE}/worker/steps/{step.id}/acquire", headers=_bearer(credential)).json()
        for seq, kind in ((1, FINISHED), (2, "engine.test_run")):
            client.post(
                f"{BASE}/worker/steps/{step.id}/events",
                json={
                    "fencing": taken["fencing"],
                    "events": [{"seq": seq, "event_type": kind, "payload": {"exit_code": 0}}],
                },
                headers=_bearer(taken["step_token"]),
            )
        [end] = [said for said in following if isinstance(said, CommandEnd)]
    assert not end.ran
    assert not end.lost  # a lost one is sent to a worker again
    assert "refused the events" in end.problem and "engine.test_run" in end.problem


class ThroughTheEngine(OrchestratorTestCase):
    """The same two, for a task run by the engine with a real worker program."""

    def _run(self, harness, prepare=lambda store, project, worker: None):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, _, task = self.seed_project(store, repo_path=repo_path)
        project.settings["default_model"] = "claude-sonnet-4-6"
        project.settings["steps_run_on"] = "worker"
        # Were the step left to its lease, the test would end sooner; it has a retry to use.
        project.settings["worker_step_lease_seconds"] = 60
        project.settings["max_infra_retries"] = 1
        store.save_project(project)
        worker, credential = worker_tests._enrolled(store)
        prepare(store, project, worker)
        stop, thread = worker_tests._start_worker(str(db_path), credential, harness)
        try:
            ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_runners={"claude_code": ScriptedNativeRunner({})},
                runner_sleep=lambda _seconds: None,
            ).run_project(project.id)
        finally:
            stop.set()
            thread.join(timeout=15)
        return store, store.get_task(task.id)

    def test_the_run_says_the_refusal_and_the_task_waits_at_its_step_after_one_attempt(self) -> None:
        def newer_worker(config):
            # Its end first: a stream that is then refused has no result.
            yield from self._native_developer_success(config)
            yield AgentEvent("engine.something_new", {})

        harness = ScriptedNativeRunner({1: newer_worker})
        store, task = self._run(harness)

        self.assertEqual(harness.call_count, 1)
        [run] = [r for r in store.list_runs(task_id=task.id) if r.workflow_step == "develop"]
        self.assertEqual((run.status, run.outcome, run.failure_type), ("failed", "error", "infrastructure"))
        self.assertIn("refused the events", run.outcome_detail)
        self.assertIn("engine.something_new", run.outcome_detail)
        [error] = [e for e in store.list_events(run_id=run.id) if e.event_type == "agent.error"]
        self.assertIn("engine.something_new", error.payload["error"])
        self.assertEqual(task.status, "blocked")
        self.assertEqual((task.block.kind, task.block.resume_at), ("step_lost", "develop"))
        self.assertIn("engine.something_new", task.blocked_reason)

    def test_a_notes_failure_is_on_the_run_and_the_step_runs_with_the_text_on_record(self) -> None:
        def with_a_machine_note(store, project, worker) -> None:
            project.settings["notes"] = True
            store.save_project(project)
            Mutations(store, via="cli", actor="mario").add_note(
                project, text="Use the RAM disk.", about_kind="worker", about_id=worker.id
            )

        harness = ScriptedNativeRunner(
            {1: self._native_developer_success, 2: self._native_reviewer_approve}
        )
        with mock.patch(
            "foreman.engine.step_notes.record_claimed_step_given",
            side_effect=RuntimeError("no such column"),
        ):
            store, task = self._run(harness, with_a_machine_note)

        self.assertEqual(task.status, "done")
        [run] = [r for r in store.list_runs(task_id=task.id) if r.workflow_step == "develop"]
        [failed] = [e for e in store.list_events(run_id=run.id) if e.event_type == NOTES_FAILED]
        self.assertEqual(failed.payload["worker"], "box")
        self.assertEqual(failed.payload["step"], "develop")
        self.assertIn("no such column", failed.payload["error"])
        # The worker got what the record says it was given, without the machine's note.
        self.assertNotIn("RAM disk", harness.captures[0].prompt)
        self.assertEqual(harness.captures[0].prompt, run.prompt_text)
        given = [f for f in store.facts(task.id) if f.name == STEP_GIVEN and f.run_id == run.id]
        self.assertEqual(len(given), 1)

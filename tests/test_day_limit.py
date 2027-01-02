"""At the day's limit of a project the manager is in charge of, no step starts (ADR manager-in-charge)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from foreman.domain.actors import person_actor
from foreman.domain.mandates import Mandate
from foreman.domain.models import Event, Run
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import DAY_LIMIT
from foreman.mutations import people
from foreman.notifications.notice import notice_for
from foreman.services import Services
from foreman.services.work_status import sprint_work_status
from foreman.store import ForemanStore
from test_parallel_tasks import _engine, _HeldRunner, _in_background, _seed, _until


def _in_charge(store: ForemanStore, project_id: str, sprint_id: str, limit: float) -> Mandate:
    people.add_person(store, login="olga", name="Olga", administrator=True, actor="tests")
    olga = store.get_person_by_login("olga")
    return store.save_mandate(
        Mandate(
            id="m1", project_id=project_id, goal="Ship it.", sprint_ids=(sprint_id,),
            until_at=(datetime.now(timezone.utc) + timedelta(days=30)).isoformat(), daily_limit_usd=limit,
            given_by=person_actor(olga.id), given_at=datetime.now(timezone.utc).isoformat(),
        )
    )


def _told(store: ForemanStore, project_id: str) -> list[Event]:
    return [
        event
        for event in store.list_events(project_id=project_id)
        if event.event_type == "engine.attention_needed" and event.payload.get("trigger") == "day_limit"
    ]


class OneTaskAtATime(OrchestratorTestCase):
    def setUp(self) -> None:
        repo_path, self.location = self.create_workspace()
        self.initialize_repo(repo_path)
        self.store = ForemanStore(self.location)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project, self.sprint, self.task = self.seed_project(self.store, repo_path=repo_path)

    def engine(self, **kwargs) -> ForemanOrchestrator:
        # Its develop step costs $1.20.
        runner = ScriptedNativeRunner({1: self._native_developer_success})
        return ForemanOrchestrator(
            self.store, roles=self.roles_with_backend("claude_code"), workflows=self.workflows,
            agent_runners={"claude_code": runner, "codex": runner}, **kwargs,
        )

    def test_the_step_under_way_finishes_and_the_next_waits_until_a_person_raises_it(self) -> None:
        mandate = _in_charge(self.store, self.project.id, self.sprint.id, 1.0)
        result = self.engine().run_project(self.project.id)

        self.assertEqual(result.stop_reason, DAY_LIMIT)
        self.assertIn("spent $1.20 today, and its limit is $1.00 a day: no new step starts", result.detail)
        runs = [(run.workflow_step, run.status) for run in self.store.list_runs(task_id=self.task.id)]
        self.assertEqual(runs, [("develop", "completed")])
        task = self.store.get_task(self.task.id)
        self.assertEqual((task.status, task.workflow_current_step), ("in_progress", "test"))

        # The project says so on its pages, on the command line, and once to a person.
        spent = sprint_work_status(self.store, self.sprint)
        self.assertEqual(spent["state"], "day_limit")
        self.assertIn("limit is $1.00 a day", spent["day_limit"]["message"])
        self.assertIn("limit is", Services(self.store).reports.engine(self.project.id, command_limit=1)["day_limit"]["message"])
        self.assertEqual(self.engine().run_project(self.project.id).stop_reason, DAY_LIMIT)
        self.assertEqual(self.engine().run_project(self.project.id, task_id=self.task.id).stop_reason, DAY_LIMIT)
        self.assertEqual(len(_told(self.store, self.project.id)), 1)
        self.assertEqual(
            len([e for e in self.store.list_events(project_id=self.project.id) if e.event_type == "gate.day_limit_reached"]), 1
        )
        self.assertEqual(len(self.store.list_runs(task_id=self.task.id)), 1)

        # Raised, it goes on from the step it waited at, and is told again when that is reached too.
        mandate.daily_limit_usd = 1.1
        self.store.save_mandate(mandate)
        self.engine().run_project(self.project.id)
        self.assertEqual(len(_told(self.store, self.project.id)), 2)
        mandate.daily_limit_usd = 50
        self.store.save_mandate(mandate)
        self.engine().run_project(self.project.id)
        steps = [run.workflow_step for run in self.store.list_runs(task_id=self.task.id)]
        self.assertEqual(steps[:2], ["develop", "test"])
        self.assertIsNone(sprint_work_status(self.store, self.sprint)["day_limit"])

    def test_it_goes_on_by_itself_the_next_day(self) -> None:
        _in_charge(self.store, self.project.id, self.sprint.id, 1.0)
        self.engine().run_project(self.project.id)
        tomorrow = self.engine(utc_now=lambda: datetime.now(timezone.utc) + timedelta(days=1))
        self.assertNotEqual(tomorrow.run_project(self.project.id).stop_reason, DAY_LIMIT)
        self.assertIn("test", [run.workflow_step for run in self.store.list_runs(task_id=self.task.id)])

    def test_the_managers_own_turns_count_and_yesterday_does_not(self) -> None:
        _in_charge(self.store, self.project.id, self.sprint.id, 2.0)
        now = datetime.now(timezone.utc)
        self.store.save_run(
            Run(id="old", task_id=self.task.id, project_id=self.project.id, role_id="developer", workflow_step="develop",
                agent_backend="codex", status="completed", cost_usd=90.0, completed_at=(now - timedelta(days=2)).isoformat())
        )
        cost = lambda total, resumed: self.store.record_manager_cost(  # noqa: E731
            self.project.id, turn_id=None, session_id="c1", resumed=resumed, total_usd=total, at=datetime.now(timezone.utc).isoformat()
        )
        # The program counts a conversation from its start: a turn costs what the total grew by.
        self.assertEqual(cost(1.5, None), 1.5)
        self.assertIsNone(self.engine().day_limit.reached(self.project))
        self.assertAlmostEqual(cost(2.25, "c1"), 0.75)
        spent = self.engine().day_limit.reached(self.project)
        self.assertEqual((spent.runs_usd, round(spent.manager_usd, 2)), (0.0, 2.25))
        self.assertAlmostEqual(cost(0.1, "c1"), 0.1)  # its count began again
        self.assertEqual(cost(40.0, "older"), 0.0)  # begun before costs were recorded
        self.assertEqual(cost(41.0, "c1"), 1.0)

    def test_without_a_mandate_nothing_is_held(self) -> None:
        mandate = _in_charge(self.store, self.project.id, self.sprint.id, 0.01)
        mandate.ended_at, mandate.ended_kind = datetime.now(timezone.utc).isoformat(), "person"
        self.store.save_mandate(mandate)
        self.assertNotEqual(self.engine().run_project(self.project.id).stop_reason, DAY_LIMIT)
        self.assertEqual(_told(self.store, self.project.id), [])

    def test_the_notice_says_what_was_spent_and_how_to_raise_it(self) -> None:
        event = Event(
            id="e1", run_id=None, task_id=None, project_id=self.project.id, event_type="engine.attention_needed",
            payload={"trigger": "day_limit", "reason": "The project spent $5.00 today, and its limit is $5.00 a day."},
        )
        text = repr(notice_for(event=event, project=self.project, task=None))
        self.assertIn("reached its spending limit for today", text)
        self.assertIn(f"foreman manager change {self.project.id} --daily-limit", text)


def test_with_several_places_the_running_steps_finish_and_nothing_new_starts(database: str, tmp_path: Path) -> None:
    runner = _HeldRunner()
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, ["Task A", "Task B", "Task C"])
        _in_charge(store, project.id, "s", 5.0)
    store, orchestrator = _engine(database, runner)
    with store:
        thread, outcome = _in_background(orchestrator.run_project, project.id)
        runner.started("Task A")
        runner.started("Task B")
        # The manager's own turn reaches the limit while both steps run.
        with ForemanStore(database) as other:
            other.record_manager_cost(
                project.id, turn_id=None, session_id="c", resumed=None, total_usd=6.0,
                at=datetime.now(timezone.utc).isoformat(),
            )
            _until(lambda: _told(other, project.id))
            assert thread.is_alive()
            runner.release("Task A")
            runner.release("Task B")
            thread.join(60)
            assert "error" not in outcome, outcome
            assert outcome["result"].stop_reason == DAY_LIMIT
            assert not runner.has_started("Task C")
            assert {task.title: (task.status, task.workflow_current_step) for task in other.list_tasks(sprint_id="s")} == {
                "Task A": ("in_progress", "test"), "Task B": ("in_progress", "test"), "Task C": ("todo", None),
            }
            assert len(_told(other, project.id)) == 1


if __name__ == "__main__":
    pytest.main([__file__])

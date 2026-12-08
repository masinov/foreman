"""A backend quota running out pauses the task; it does not fail it."""

from __future__ import annotations

from dataclasses import replace
import logging
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from engine_support import SEEDED_CRITERIA, DEV_REPORT, ran_tests, reviewed
from foreman.domain.transitions import move_task
from foreman.domain.models import Project, Sprint, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.runner.base import AgentEvent, AgentRunConfig
from foreman.store import ForemanStore


class _ScriptedRunner:
    def __init__(self, behaviours) -> None:
        self._behaviours = list(behaviours)
        self.prompts: list[str] = []

    def run(self, config: AgentRunConfig):
        self.prompts.append(config.prompt)
        behaviour = self._behaviours.pop(0)
        yield from behaviour(config)


def _quota_hit(config: AgentRunConfig):
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent("agent.rate_limit", payload={"status": "rejected", "resets_at": 1788528000})
    yield AgentEvent(
        "agent.message",
        payload={"text": "You've hit your session limit · resets 3:20pm", "phase": "result"},
    )
    yield AgentEvent(
        "agent.error",
        payload={
            "error": "You've hit your session limit · resets 3:20pm (Europe/Madrid)",
            "quota_exhausted": True,
            "retry_after": "2026-09-04T13:20:00Z",
            "session_id": "s-quota",
            "cost_usd": 1.46,
            "duration_ms": 56049,
            "token_count": 3707,
        },
    )


def _finishes(text: str, *, ran: tuple[AgentEvent, ...] = ()):
    def behaviour(config: AgentRunConfig):
        yield AgentEvent("agent.started", payload={"command": "fake"})
        yield from ran
        yield AgentEvent("agent.message", payload={"text": text, "phase": "result"})
        yield AgentEvent(
            "agent.completed",
            payload={"session_id": "s-ok", "cost_usd": 0.0, "duration_ms": 1, "token_count": 1},
        )

    return behaviour


class _QuotaWorkspace(unittest.TestCase):
    """A repository and a project with one task, for the tests below."""

    def _workspace(self) -> tuple[Path, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        repo = root / "repo"
        repo.mkdir()
        for args in (
            ("init",),
            ("checkout", "-b", "main"),
            ("config", "user.email", "t@example.com"),
            ("config", "user.name", "T"),
        ):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        (repo / "README.md").write_text("# r\n", encoding="utf-8")
        (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
        return repo, root / "foreman.db"

    def _seed(self, store: ForemanStore, repo: Path) -> tuple[Project, Task]:
        project = Project(
            id="p1",
            name="Quota",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={"task_selection_mode": "directed", "test_command": "true", "default_model": "m"},
        )
        store.save_project(project)
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        task = Task(
            id="t1",
            sprint_id="s1",
            project_id="p1",
            title="Implement",
            status="todo",
            acceptance_criteria=SEEDED_CRITERIA,
        )
        store.save_task(task)
        return project, task


class QuotaPauseTests(_QuotaWorkspace):
    def test_quota_exhaustion_pauses_the_task_at_its_step_and_reports_the_reset(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _ScriptedRunner([_quota_hit])
            orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})

            result = orchestrator.run_project(project.id)

            self.assertEqual(result.stop_reason, "quota_exhausted")
            self.assertEqual(result.retry_after, "2026-09-04T13:20:00Z")
            self.assertIn("session limit", result.detail or "")
            self.assertEqual(result.executed_task_ids, ("t1",))
            self.assertEqual(result.blocked_task_ids, ())

            paused = store.get_task("t1")
            self.assertEqual(paused.status, "in_progress", "a quota is not a task failure")
            self.assertIsNone(paused.blocked_reason)
            self.assertEqual(paused.workflow_current_step, "develop")
            self.assertEqual(
                paused.step_visit_counts.get("develop", 0),
                0,
                "the visit that hit the quota did no work and must not spend loop budget",
            )

            runs = store.list_runs(task_id="t1")
            developer_runs = [run for run in runs if run.role_id == "developer"]
            self.assertEqual(len(developer_runs), 1)
            failed = developer_runs[0]
            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.failure_type, "quota")
            self.assertEqual(failed.session_id, "s-quota")
            self.assertAlmostEqual(failed.cost_usd, 1.46)
            self.assertEqual(failed.token_count, 3707)

            event_types = [event.event_type for event in store.list_events(task_id="t1")]
            self.assertIn("engine.quota_exhausted", event_types)
            self.assertNotIn("engine.output_contract_retry", event_types)
            self.assertNotIn("workflow.no_transition", event_types)
            self.assertNotIn("engine.attention_needed", event_types)

            self.assertIsNone(
                store.get_active_lease(project_id="p1", resource_type="task", resource_id="t1"),
                "the paused task must be resumable by the next pass",
            )
            head = subprocess.run(
                ["git", "branch", "--show-current"], cwd=repo, capture_output=True, text=True, check=True
            ).stdout.strip()
            self.assertEqual(head, "main", "the checkout is restored while the task waits")

    def test_next_pass_resumes_the_paused_task_at_the_same_step(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _ScriptedRunner(
                [
                    _quota_hit,
                    _finishes("Implemented the feature.\n" + DEV_REPORT + "\nTASK_COMPLETE"),
                    _finishes(reviewed("APPROVE"), ran=(ran_tests(),)),
                ]
            )
            orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})

            first = orchestrator.run_project(project.id)
            self.assertEqual(first.stop_reason, "quota_exhausted")

            second = orchestrator.run_project(project.id)

            self.assertNotEqual(second.stop_reason, "quota_exhausted")
            self.assertEqual(second.executed_task_ids, ("t1",))
            steps = [(run.role_id, run.workflow_step, run.outcome) for run in store.list_runs(task_id="t1")]
            self.assertIn(("developer", "develop", "error"), steps)
            self.assertIn(("developer", "develop", "done"), steps)
            self.assertIn(("_builtin:run_tests", "test", "success"), steps)
            self.assertEqual(
                [role for role, _, _ in steps].count("developer"),
                2,
                "the resumed pass runs the developer once more, at the same step",
            )
            self.assertEqual(len(runner.prompts), 3)


    def test_killed_run_keeps_its_session_and_the_resumed_step_continues_it(self) -> None:
        from foreman.runner.process import EngineShutdown

        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)

            class _Runner:
                def __init__(self) -> None:
                    self.session_ids: list[str | None] = []
                    self.calls = 0

                def run(self, config: AgentRunConfig):
                    self.calls += 1
                    self.session_ids.append(config.session_id)
                    yield AgentEvent("agent.started", payload={"command": "fake"})
                    if self.calls == 1:
                        yield AgentEvent(
                            "agent.session",
                            payload={"session_id": "sess-live", "model": "m", "tool_count": 3},
                        )
                        raise EngineShutdown("SIGTERM")
                    yield AgentEvent(
                        "agent.message",
                        payload={"text": "Implemented.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "result"},
                    )
                    yield AgentEvent(
                        "agent.completed",
                        payload={"session_id": "sess-live", "cost_usd": 0.0, "duration_ms": 1, "token_count": 1},
                    )

            runner = _Runner()
            orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})

            with self.assertRaises(EngineShutdown):
                orchestrator.run_project(project.id)

            killed = [run for run in store.list_runs(task_id="t1") if run.role_id == "developer"]
            self.assertEqual(len(killed), 1)
            self.assertEqual(killed[0].status, "killed")
            self.assertEqual(
                killed[0].session_id,
                "sess-live",
                "the session announced at start must survive the kill",
            )
            self.assertEqual(
                store.get_latest_session_id(
                    task_id="t1", role_id="developer", agent_backend="claude_code"
                ),
                "sess-live",
            )

            # The next pass resumes that session rather than starting fresh
            # (later entries belong to the reviewer step, which shares the fake).
            orchestrator.run_project(project.id)
            self.assertEqual(runner.session_ids[:2], [None, "sess-live"])



class SpentWindowHoldsOnlyAgentStepsTests(_QuotaWorkspace):
    """FOR-F4: a spent usage window holds the steps that need a model, not the project."""

    def _seed_waiting_tasks(self, store: ForemanStore, repo: Path) -> Project:
        project, _ = self._seed(store, repo)
        # The guard on a finished task's changes is not what is tested here.
        project.settings = {**project.settings, "completion_guard_enabled": False}
        store.save_project(project)
        first = store.get_task("t1")
        first.status = "in_progress"
        move_task(first, "develop", made_by="step", outcome="test", again=True)
        first.order_index = 0
        store.save_task(first)
        # Approved and waiting only for its last built-in step.
        store.save_task(
            Task(
                id="t2",
                sprint_id="s1",
                project_id="p1",
                title="Approved",
                status="in_progress",
                workflow_current_step="done",
                acceptance_criteria=SEEDED_CRITERIA,
                order_index=1,
            )
        )
        store.save_task(
            Task(
                id="t3",
                sprint_id="s1",
                project_id="p1",
                title="Not started",
                status="todo",
                acceptance_criteria=SEEDED_CRITERIA,
                order_index=2,
            )
        )
        return project

    def test_a_pass_without_models_runs_built_in_steps_and_starts_nothing(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project = self._seed_waiting_tasks(store, repo)
            runner = _ScriptedRunner([_quota_hit, _quota_hit, _quota_hit])
            orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})
            orchestrator.backend_available = lambda backend: False

            result = orchestrator.run_project(project.id)

            self.assertEqual(runner.prompts, [], "no agent may be started while the window is spent")
            self.assertEqual(store.get_task("t2").status, "done")
            waiting = store.get_task("t1")
            self.assertEqual((waiting.status, waiting.workflow_current_step), ("in_progress", "develop"))
            self.assertEqual(waiting.step_visit_counts.get("develop", 0), 0)
            self.assertEqual(store.get_task("t3").status, "todo", "no task starts in the meantime")
            self.assertEqual(result.stop_reason, "waiting")
            self.assertEqual(result.executed_task_ids, ("t2",))

    def test_a_to_do_task_parked_at_a_built_in_step_runs_while_the_window_is_spent(self) -> None:
        # A task a person unblocked at its merge goes back to To do at that
        # step: it needs no model, so the spent window does not hold it.
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project = self._seed_waiting_tasks(store, repo)
            parked = store.get_task("t2")
            parked.status = "todo"
            store.save_task(parked)
            runner = _ScriptedRunner([_quota_hit, _quota_hit, _quota_hit])
            orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})
            orchestrator.backend_available = lambda backend: False

            result = orchestrator.run_project(project.id)

            self.assertEqual(runner.prompts, [])
            self.assertEqual(store.get_task("t2").status, "done")
            self.assertEqual(store.get_task("t3").status, "todo", "no task starts in the meantime")
            self.assertEqual(result.executed_task_ids, ("t2",))

    def test_the_resident_engine_finishes_built_in_work_while_it_waits_for_the_reset(self) -> None:
        from datetime import datetime, timezone

        from foreman.engine.resident import ResidentEngine

        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store, ForemanStore(db_path) as writer:
            store.initialize()
            project = self._seed_waiting_tasks(store, repo)
            runner = _ScriptedRunner([_quota_hit])
            orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})
            clock = {"now": 0.0, "ticks": 0}

            def sleep(seconds: float) -> None:
                clock["now"] += seconds
                clock["ticks"] += 1
                if clock["ticks"] == 2:
                    writer.enqueue_engine_command(
                        project_id=project.id, command="shutdown", requested_by="ops"
                    )
                if clock["ticks"] >= 2:
                    # The command reaches the engine through Postgres's notice, which a
                    # listener thread delivers in real time: a sleep that returns at once
                    # would count fake seconds for as long as a loaded machine takes.
                    time.sleep(0.02)

            engine = ResidentEngine(
                store=store,
                project_id=project.id,
                orchestrator=orchestrator,
                sleep=sleep,
                monotonic=lambda: clock["now"],
                tick_seconds=1.0,
                # 2026-09-04T13:20:00Z is the reset the backend reports: four hours on.
                utc_now=lambda: datetime(2026, 9, 4, 9, 20, 0, tzinfo=timezone.utc),
            )

            result = engine.run()

            self.assertEqual(result.stop_reason, "stopped")
            self.assertEqual(len(runner.prompts), 1, "the agent was tried once, and not again")
            self.assertEqual(
                store.get_task("t2").status,
                "done",
                "a task waiting only for built-in steps does not wait for the reset",
            )
            self.assertEqual(store.get_task("t1").workflow_current_step, "develop")
            self.assertEqual(store.get_task("t3").status, "todo")
            # Stopped by the command, hours before the reset (14400 fake seconds on).
            self.assertLess(clock["now"], 3600.0)


class _Records(logging.Handler):
    """The engine log's records, as they were emitted."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def of(self, event: str) -> list[logging.LogRecord]:
        return [record for record in self.records if record.getMessage() == event]


class SpentWindowHoldsOnlyItsBackendTests(_QuotaWorkspace):
    """ADR-0051: a backend's spent usage window holds only that backend's steps."""

    def _codex_reviews(self) -> dict:
        roles = ForemanOrchestrator(self._scratch_store()).roles
        reviewer = roles["code_reviewer"]
        return {
            **roles,
            "code_reviewer": replace(reviewer, agent=replace(reviewer.agent, backend="codex")),
        }

    def _scratch_store(self) -> ForemanStore:
        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        return store

    def _seed_two(self, store: ForemanStore, repo: Path) -> Project:
        project, _ = self._seed(store, repo)
        project.settings = {**project.settings, "completion_guard_enabled": False}
        store.save_project(project)
        first = store.get_task("t1")
        first.order_index = 0
        store.save_task(first)
        store.save_task(
            Task(
                id="t2",
                sprint_id="s1",
                project_id="p1",
                title="Other",
                status="todo",
                acceptance_criteria=SEEDED_CRITERIA,
                order_index=1,
            )
        )
        return project

    def test_a_pass_runs_the_other_backends_steps_and_holds_the_spent_ones(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project = self._seed_two(store, repo)
            claude = _ScriptedRunner(
                [_finishes("Implemented.\n" + DEV_REPORT + "\nTASK_COMPLETE")] * 2
            )
            codex = _ScriptedRunner([])
            orchestrator = ForemanOrchestrator(
                store,
                roles=self._codex_reviews(),
                workflows=ForemanOrchestrator(store).workflows,
                agent_runners={"claude_code": claude, "codex": codex},
            )
            orchestrator.backend_available = lambda backend: backend != "codex"

            result = orchestrator.run_project(project.id)

            self.assertEqual(codex.prompts, [], "no Codex step starts while its window is spent")
            # Each task's develop is Claude Code's, and runs; each then waits
            # at its review, Codex's, resumable there with no visit counted.
            # A task waiting for a spent window is passed over and the next
            # one starts.
            self.assertEqual(len(claude.prompts), 2)
            for task_id in ("t1", "t2"):
                waiting = store.get_task(task_id)
                self.assertEqual(
                    (waiting.status, waiting.workflow_current_step), ("in_progress", "review")
                )
                self.assertEqual(waiting.step_visit_counts.get("review", 0), 0)
            self.assertEqual(result.executed_task_ids, ("t1", "t2"))
            self.assertEqual(result.stop_reason, "waiting")
            self.assertIn("(codex)", result.detail or "")

    def test_the_resident_engine_runs_the_other_backend_and_the_spent_one_at_its_reset(self) -> None:
        from datetime import datetime, timezone

        from foreman.engine.resident import ResidentEngine

        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store, ForemanStore(db_path) as writer:
            store.initialize()
            project = self._seed_two(store, repo)
            first = store.get_task("t1")
            # The first task has been developed and waits for its review, a
            # Codex step; the second has not started, and its first step,
            # develop, is Claude Code's.
            first.status = "in_progress"
            move_task(first, "review", made_by="step", outcome="test", again=True)
            store.save_task(first)
            claude = _ScriptedRunner(
                [_finishes("Implemented.\n" + DEV_REPORT + "\nTASK_COMPLETE")]
            )
            codex = _ScriptedRunner(
                [_quota_hit] + [_finishes(reviewed("APPROVE"), ran=(ran_tests(),))] * 2
            )
            orchestrator = ForemanOrchestrator(
                store,
                roles=self._codex_reviews(),
                workflows=ForemanOrchestrator(store).workflows,
                agent_runners={"claude_code": claude, "codex": codex},
            )
            clock = {"now": 0.0, "stopping": False}
            seen: dict[str, object] = {}

            def sleep(seconds: float) -> None:
                clock["now"] += seconds
                if "waits" not in seen:
                    # The first wait, for the Codex reset: what had run by
                    # then, and the waits `foreman engine status` reads.
                    seen["waits"] = [wait.backend for wait in writer.list_backend_waits("p1")]
                    seen["claude"] = len(claude.prompts)
                    seen["codex"] = len(codex.prompts)
                    seen["t2"] = writer.get_task("t2").workflow_current_step
                if len(codex.prompts) >= 3 and not clock["stopping"]:
                    clock["stopping"] = True
                    writer.enqueue_engine_command(
                        project_id=project.id, command="shutdown", requested_by="ops"
                    )
                if clock["stopping"]:
                    time.sleep(0.02)

            records = _Records()
            logger = logging.getLogger("test.quota.backend")
            logger.setLevel(logging.DEBUG)
            logger.addHandler(records)
            self.addCleanup(logger.removeHandler, records)
            engine = ResidentEngine(
                store=store,
                project_id=project.id,
                orchestrator=orchestrator,
                sleep=sleep,
                monotonic=lambda: clock["now"],
                tick_seconds=60.0,
                logger=logger,
                # 2026-09-04T13:20:00Z is the reset Codex reports: four hours on.
                utc_now=lambda: datetime(2026, 9, 4, 9, 20, 0, tzinfo=timezone.utc),
            )

            result = engine.run()

            self.assertEqual(result.stop_reason, "stopped")
            # Before the reset: the second task, whose next step is Claude
            # Code's, ran (developed, tested) and parked at its own Codex
            # review; Codex was tried once, for the first task, and refused.
            self.assertEqual(seen["claude"], 1)
            self.assertEqual(seen["codex"], 1)
            self.assertEqual(seen["t2"], "review")
            self.assertEqual(seen["waits"], ["codex"])
            # At the reset, four hours on, the Codex reviews ran: the first
            # task's again, approved, then the second task's.
            self.assertGreaterEqual(clock["now"], 4 * 3600.0, "the reviews ran at the reset, not before")
            self.assertEqual(len(codex.prompts), 3)
            self.assertEqual(len(claude.prompts), 1)
            reviews = [
                run
                for run in store.list_runs(task_id="t1")
                if run.workflow_step == "review"
            ]
            self.assertEqual([run.agent_backend for run in reviews], ["codex", "codex"])
            self.assertEqual(reviews[-1].outcome, "approve")
            self.assertEqual(
                [run.agent_backend for run in store.list_runs(task_id="t2") if run.role_id != "_builtin:run_tests"][:2],
                ["claude_code", "codex"],
            )
            # The engine log names the backend.
            spent = records.of("serve.quota_exhausted")
            self.assertEqual([record.backend for record in spent], ["codex"])
            self.assertEqual(
                spent[0].retry_now, "foreman engine retry --backend codex"
            )
            self.assertEqual(
                [record.backend for record in records.of("serve.quota_wait_over")], ["codex"]
            )
            # An engine that stops keeps no wait.
            self.assertEqual(store.list_backend_waits("p1"), [])


if __name__ == "__main__":
    unittest.main()

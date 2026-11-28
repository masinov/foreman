"""A stored step start is never dropped unchecked (ADR-0041 section 5, FOR-122).

Every place that would clear the start of a step that was cut off first runs
the step's checks on that range: a person's Block, a cap, limit or
models-exhausted block, a Block that waited for the step, an unblock, a cancel,
a mark done, a reopen and the block for an error.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
from foreman.mutations.base import MutationError
from foreman.runner.process import EngineShutdown

from test_frozen_files import _Engine, workflow
from test_write_scope import WriteScopeEngineTests

APPROVE = lambda **_: AgentExecutionResult(outcome="approved", detail="ok")  # noqa: E731
EVIL = {"src/evil.py": "x\n"}
CLEAN = {"ready.txt": "x\n"}


class CutOffScopedStepTests(WriteScopeEngineTests):
    for _name in [n for n in dir(WriteScopeEngineTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self) -> None:
        super().setUp()
        # A person's change loads the project's definitions; the test's roles carry the scope.
        patcher = mock.patch(
            "foreman.history.step_start.project_definitions",
            lambda store, project_id: SimpleNamespace(
                roles=self.orchestrator.roles, workflows=self.workflows
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def cut_off_developer(self, files):
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, files)
                raise EngineShutdown("quota pause / engine stop")
            return run
        return developer

    def cut(self, files):
        store, task, executor = self.run_task(
            ("*.txt",), self.cut_off_developer(files), interrupts=(EngineShutdown,)
        )
        self.assertEqual(store.get_task(task.id).step_start_step, "develop")
        self.store, self.task_id, self.executor = store, task.id, executor
        return store, task

    def current(self):
        return self.store.get_task(self.task_id)

    def mutations(self):
        return Mutations(self.store, via="cli")

    def force(self, status, **fields):
        """A task in a state that kept its start (a store that was written before this rule)."""
        task = self.current()
        task.status = status
        for key, value in fields.items():
            setattr(task, key, value)
        self.store.save_task(task)
        return self.current()

    def assert_found(self, reason, task=None):
        task = task or self.current()
        self.assertEqual(task.status, "blocked")
        self.assertIn("src/evil.py", reason or "")
        self.assertIsNone(task.step_start_step)
        self.assertEqual(len(self.violations(self.store, task)), 1)

    def assert_clean(self, task=None):
        task = task or self.current()
        self.assertEqual(self.violations(self.store, task), [])
        self.assertIsNone(task.step_start_step)

    # A person's Block
    def test_a_persons_block_checks_the_cut_off_range(self) -> None:
        self.cut(EVIL)
        blocked = self.mutations().block_task(self.current(), "let me look")
        self.assertTrue(blocked.blocked_reason.startswith("let me look "))
        self.assert_found(blocked.blocked_reason)

    def test_a_persons_block_of_a_clean_range_keeps_its_reason(self) -> None:
        self.cut(CLEAN)
        blocked = self.mutations().block_task(self.current(), "let me look")
        self.assertEqual(blocked.blocked_reason, "let me look")
        self.assert_clean()

    # A Block that waited for the step, applied by the engine
    def test_a_block_that_waited_for_the_step_checks_the_range_before_it_is_applied(self) -> None:
        self.cut(EVIL)
        self.store.request_task_block(self.task_id, reason="hold on")
        self.again()
        task = self.current()
        self.assertIn("hold on", task.blocked_reason)
        self.assert_found(task.blocked_reason)

    # A cap
    def _capped(self):
        self.workflows = dict(self.workflows)
        base = self.workflows["development"]
        self.workflows["development"] = replace(
            base, steps=tuple(replace(s, max_visits=1) if s.id == "develop" else s for s in base.steps)
        )

    def test_a_cap_block_checks_the_cut_off_range(self) -> None:
        self._capped()
        self.cut(EVIL)
        self.again()
        task = self.current()
        self.assertIn("its cap", task.blocked_reason)
        self.assert_found(task.blocked_reason)

    def test_a_cap_block_of_a_clean_range_passes(self) -> None:
        self._capped()
        self.cut(CLEAN)
        self.again()
        self.assertEqual(self.current().status, "blocked")
        self.assert_clean()

    # A limit
    def _limited(self):
        project = self.store.get_project(self.project_id)
        project.settings["max_step_visits"] = 1
        self.store.save_project(project)

    def test_a_limit_block_checks_the_cut_off_range(self) -> None:
        self.cut(EVIL)
        self._limited()
        self.again()
        task = self.current()
        self.assertIn("Stuck in a loop", task.blocked_reason)
        self.assert_found(task.blocked_reason)

    def test_a_limit_block_of_a_clean_range_passes(self) -> None:
        self.cut(CLEAN)
        self._limited()
        self.again()
        self.assertIn("Stuck in a loop", self.current().blocked_reason)
        self.assert_clean()

    # Unblock
    def test_an_unblock_checks_a_start_it_finds_and_keeps_the_task_blocked(self) -> None:
        self.cut(EVIL)
        self.force("blocked", blocked_reason="engine stopped", workflow_current_step=None)
        kept = self.mutations().unblock_task(self.current())
        self.assertIn("engine stopped", kept.blocked_reason)
        self.assert_found(kept.blocked_reason)
        # The finding consumed the start: unblocking again accepts it.
        again = self.mutations().unblock_task(self.current())
        self.assertEqual(again.status, "todo")

    def test_an_unblock_of_a_clean_range_passes(self) -> None:
        self.cut(CLEAN)
        self.force("blocked", blocked_reason="engine stopped", workflow_current_step=None)
        self.assertEqual(self.mutations().unblock_task(self.current()).status, "todo")
        self.assert_clean()

    # Cancel, complete, reopen
    def test_a_cancel_checks_the_range_records_what_it_found_and_cancels(self) -> None:
        """A cancelled task merges nothing: a finding is recorded, never a reason to refuse."""

        self.cut(EVIL)
        self.mutations().cancel_task(self.current())
        task = self.current()
        self.assertEqual(task.status, "cancelled")
        self.assertIsNone(task.step_start_step)
        self.assertEqual(len(self.violations(self.store, task)), 1)

    def test_a_cancel_of_a_clean_range_passes(self) -> None:
        self.cut(CLEAN)
        self.mutations().cancel_task(self.current())
        self.assertEqual(self.current().status, "cancelled")
        self.assert_clean()

    def test_a_mark_done_checks_the_range_and_blocks_instead(self) -> None:
        self.cut(EVIL)
        with self.assertRaisesRegex(MutationError, "was blocked, not marked done"):
            self.mutations().complete_task(self.current(), "merged by hand")
        self.assert_found(self.current().blocked_reason)

    def test_a_mark_done_of_a_clean_range_passes_and_a_reopen_has_no_start(self) -> None:
        self.cut(CLEAN)
        done = self.mutations().complete_task(self.current(), "merged by hand")
        self.assertEqual(done.status, "done")
        reopened = self.mutations().reopen_task(done)
        self.assertIsNone(self.store.get_task(reopened.id).step_start_head)

    def test_a_reopen_checks_a_start_it_finds_and_blocks_instead(self) -> None:
        self.cut(EVIL)
        self.force("done", completed_at="2026-01-01T00:00:00Z", workflow_current_step=None)
        with self.assertRaisesRegex(MutationError, "was blocked, not reopened"):
            self.mutations().reopen_task(self.current())
        self.assert_found(self.current().blocked_reason)

    # The block for an error
    def test_an_error_block_checks_the_range(self) -> None:
        self.cut(EVIL)
        self.orchestrator.block_task_for_error(self.task_id, "The engine failed.")
        task = self.current()
        self.assertTrue(task.blocked_reason.startswith("The engine failed. "))
        self.assert_found(task.blocked_reason)

    def test_an_error_block_of_a_clean_range_keeps_its_reason(self) -> None:
        self.cut(CLEAN)
        self.orchestrator.block_task_for_error(self.task_id, "The engine failed.")
        self.assertEqual(self.current().blocked_reason, "The engine failed.")
        self.assert_clean()

    # A check that cannot run
    def test_a_check_that_cannot_run_blocks_and_keeps_the_start(self) -> None:
        self.cut(EVIL)
        project = self.store.get_project(self.project_id)
        project.repo_path = str(self.repo_path / "missing")
        self.store.save_project(project)
        blocked = self.mutations().block_task(self.current(), "let me look")
        self.assertIn("could not be checked", blocked.blocked_reason)
        self.assertEqual(blocked.step_start_step, "develop")
        events = [e for e in self.store.list_events(task_id=self.task_id) if e.event_type == "engine.step_start_unchecked"]
        self.assertEqual(len(events), 1)
        # The error block does not swallow it either.
        self.orchestrator.block_task_for_error(self.task_id, "The engine failed.")
        self.assertIn("could not be checked", self.current().blocked_reason)
        self.assertEqual(self.current().step_start_step, "develop")

    # A range that cannot be checked never traps a task (sprint 70 review)
    def _uncheckable(self) -> None:
        project = self.store.get_project(self.project_id)
        project.repo_path = str(self.repo_path / "missing")
        self.store.save_project(project)

    def _person_event(self, event_type):
        (event,) = [e for e in self.store.list_events(task_id=self.task_id) if e.event_type == event_type]
        return event

    def test_an_unblock_tries_the_check_again_then_accepts_the_range_unchecked(self) -> None:
        self.cut(EVIL)
        self._uncheckable()
        self.mutations().block_task(self.current(), "let me look")
        unblocked = self.mutations().unblock_task(self.current())
        self.assertNotEqual(unblocked.status, "blocked", unblocked.blocked_reason)
        self.assertIsNone(self.current().step_start_step)
        accepted = self._person_event("human.task_unblocked").payload["accepted_unchecked"]
        self.assertEqual(accepted["step"], "develop")
        self.assertIn("could not be checked", accepted["detail"])

    def test_an_unblock_whose_check_runs_again_does_not_accept_unchecked(self) -> None:
        self.cut(EVIL)
        repo_path = self.store.get_project(self.project_id).repo_path
        self._uncheckable()
        self.mutations().block_task(self.current(), "let me look")
        project = self.store.get_project(self.project_id)
        project.repo_path = repo_path
        self.store.save_project(project)
        # The check runs now and finds the out-of-scope commit: the task stays blocked.
        still = self.mutations().unblock_task(self.current())
        self.assertEqual(still.status, "blocked")
        self.assertIn("src/evil.py", still.blocked_reason)

    def test_a_cancel_accepts_a_range_that_cannot_be_checked(self) -> None:
        self.cut(CLEAN)
        self._uncheckable()
        self.mutations().cancel_task(self.current())
        self.assertEqual(self.current().status, "cancelled")
        self.assertIn("accepted_unchecked", self._person_event("human.task_cancelled").payload)

    def test_a_mark_done_accepts_a_range_that_cannot_be_checked(self) -> None:
        self.cut(CLEAN)
        self._uncheckable()
        done = self.mutations().complete_task(self.current(), "merged by hand")
        self.assertEqual(done.status, "done")
        self.assertIn("accepted_unchecked", self._person_event("human.task_completed").payload)

    def test_a_task_whose_worktree_is_gone_has_its_commits_checked_alone(self) -> None:
        import shutil
        from pathlib import Path

        self.cut(EVIL)
        shutil.rmtree(Path(self.current().worktree_path))
        blocked = self.mutations().block_task(self.current(), "let me look")
        self.assertIn("src/evil.py", blocked.blocked_reason)
        self.assertNotIn("could not be checked", blocked.blocked_reason)
        self.assertIsNone(blocked.step_start_step)
        # And then it can be unblocked and cancelled.
        self.mutations().unblock_task(self.current())
        self.mutations().cancel_task(self.current())
        self.assertEqual(self.current().status, "cancelled")


class CutOffFreezingStepTests(_Engine):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch(
            "foreman.history.step_start.project_definitions",
            lambda store, project_id: SimpleNamespace(
                roles=self.roles, workflows={**self.workflows, "frozen": workflow()}
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def cut_off(self, develop_files, *, role_scope="all"):
        self.roles["developer"] = replace(self.roles["developer"], write_scope=role_scope)

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, develop_files)
            raise EngineShutdown("stop")

        try:
            self.run_with({("planner", 1): plan, ("developer", 1): develop})
        except EngineShutdown:
            pass

    def test_a_block_of_a_cut_off_freezing_step_freezes_what_it_committed(self) -> None:
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            raise EngineShutdown("stop")

        try:
            self.run_with({("planner", 1): plan})
        except EngineShutdown:
            pass
        self.assertEqual(self.stored().step_start_step, "plan")
        self.assertFalse(self.stored().frozen)
        blocked = Mutations(self.store, via="cli").block_task(self.stored(), "let me look")
        self.assertEqual(blocked.blocked_reason, "let me look")
        self.assertIn("plan.md", self.stored().frozen.files)
        self.assertIsNone(self.stored().step_start_step)

    def test_a_block_of_a_cut_off_step_that_touched_a_frozen_file_says_so(self) -> None:
        self.cut_off({"src/app.py": "x\n", "plan.md": "changed\n"})
        self.assertEqual(self.stored().step_start_step, "develop")
        blocked = Mutations(self.store, via="cli").block_task(self.stored(), "let me look")
        self.assertIn("let me look", blocked.blocked_reason)
        self.assertIn("plan.md", blocked.blocked_reason)
        self.assertEqual([t.path for t in self.stored().frozen.touched], ["plan.md"])
        self.assertIsNone(self.stored().step_start_step)
        self.assertEqual(len(self.events("engine.frozen_touched")), 1)

    def test_a_block_of_a_cut_off_step_that_touched_nothing_frozen_passes(self) -> None:
        self.cut_off({"src/app.py": "x\n"})
        blocked = Mutations(self.store, via="cli").block_task(self.stored(), "let me look")
        self.assertEqual(blocked.blocked_reason, "let me look")
        self.assertEqual(self.stored().frozen.touched, ())

    def test_a_mark_done_checks_the_frozen_files_and_a_cancel_records_them(self) -> None:
        self.cut_off({"plan.md": "changed\n"})
        with self.assertRaisesRegex(MutationError, "was blocked, not marked done"):
            Mutations(self.store, via="cli").complete_task(self.stored(), "merged by hand")
        self.assertEqual(self.stored().status, "blocked")
        self.assertIn("plan.md", self.stored().blocked_reason)

    def test_a_cancel_of_a_step_that_touched_a_frozen_file_records_it_and_cancels(self) -> None:
        self.cut_off({"plan.md": "changed\n"})
        Mutations(self.store, via="cli").cancel_task(self.stored())
        self.assertEqual(self.stored().status, "cancelled")
        touched = [e for e in self.store.list_events(task_id=self.stored().id) if e.event_type == "engine.frozen_touched"]
        self.assertEqual(len(touched), 1)

"""The order a sprint's tasks run in, and what they wait for (FOR-224).

On 2026-12-06 a sprint chained with ``foreman task edit --depends-on`` ran
tasks before ones a person believed they waited for. Selection itself keeps
the rule: a todo task is passed over until every task it waits for is done,
and the rest go higher priority number first, then sprint order. What did not
keep it was a run on request (the dashboard's Run next, ``foreman engine
run-task``, ``foreman run --task``): it started a task whatever it waited for.
"""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from foreman.cli import main
from foreman.domain.models import Project, Sprint, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.resident import ResidentEngine
from foreman.store import ForemanStore

from engine_support import RepoTestCase


def _seed(store: ForemanStore, repo_path: str) -> Project:
    """A directed project whose sprint is planned A, B, C, D in that order.

    B waits for A and C waits for B (a chain built with ``--depends-on``);
    B has the highest priority number, so by priority alone it would go first.
    D waits for nothing and has the lowest priority number.
    """

    project = Project(
        id="proj",
        name="Order",
        repo_path=repo_path,
        workflow_id="development",
        settings={"task_selection_mode": "directed"},
    )
    store.save_project(project)
    store.save_sprint(Sprint(id="sprint", project_id="proj", title="Chain", status="active"))
    rows = [
        ("a", "ORD-1", 0, []),
        ("b", "ORD-2", 1, ["a"]),
        ("c", "ORD-3", 0, ["b"]),
        ("d", "ORD-4", -1, []),
    ]
    for index, (task_id, key, priority, waits) in enumerate(rows):
        store.save_task(
            Task(
                id=task_id,
                task_key=key,
                sprint_id="sprint",
                project_id="proj",
                title=f"Task {task_id}",
                status="todo",
                priority=priority,
                order_index=index,
                depends_on_task_ids=waits,
            )
        )
    return project


def _finish(store: ForemanStore, task_id: str) -> None:
    task = store.get_task(task_id)
    assert task is not None
    task.status = "done"
    store.save_task(task)


class SelectionOrderTests(RepoTestCase):
    def setUp(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.store = ForemanStore(str(db_path))
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project = _seed(self.store, str(repo_path))

    def _orchestrator(self) -> ForemanOrchestrator:
        return ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows)

    def test_the_order_rule_dependencies_first_then_priority_then_sprint_order(self) -> None:
        """Each pick is the first todo task, by priority then sprint order,
        whose dependencies are all done; B never starts before A."""

        picked: list[str] = []
        for _ in range(4):
            task = self._orchestrator().select_next_task(self.project)
            assert task is not None
            picked.append(task.id)
            _finish(self.store, task.id)

        # By priority alone B (1) would be first; it waits for A, so A goes
        # first, then B (as soon as A is done, ahead of D on priority), then
        # C (priority 0, before D's -1), then D.
        self.assertEqual(picked, ["a", "b", "c", "d"])

    def test_a_task_whose_dependency_is_not_done_is_passed_over_not_waited_on(self) -> None:
        a = self.store.get_task("a")
        assert a is not None
        a.status = "blocked"
        a.blocked_reason = "needs a person"
        self.store.save_task(a)

        task = self._orchestrator().select_next_task(self.project)

        # B and C wait (B for A, C for B); D does not, so it runs meanwhile.
        assert task is not None
        self.assertEqual(task.id, "d")

    def test_a_run_on_request_does_not_start_a_task_before_what_it_waits_for(self) -> None:
        result = self._orchestrator().run_project(self.project.id, task_id="b")

        self.assertEqual(result.stop_reason, "waiting")
        self.assertEqual(result.executed_task_ids, ())
        self.assertIn("ORD-2 waits for ORD-1 (todo)", result.detail or "")
        b = self.store.get_task("b")
        assert b is not None
        self.assertEqual(b.status, "todo")
        self.assertIsNone(
            self.store.get_active_lease(project_id="proj", resource_type="task", resource_id="b")
        )


class RunRequestTests(unittest.TestCase):
    """A `run_task` for a task that waits is refused when it is sent."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ForemanStore(str(Path(temp.name) / "foreman.db"))
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project = _seed(self.store, temp.name)

    def test_run_next_on_a_waiting_task_is_rejected_with_what_it_waits_for(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id="proj", command="run_task", requested_by="ana", task_id="c"
        )

        class _Orchestrator:
            holder_id = "holder"
            command_poll = None

        engine = ResidentEngine(
            store=self.store,
            project_id="proj",
            orchestrator=_Orchestrator(),  # type: ignore[arg-type]
        )
        engine._apply_run_task(command)

        settled = self.store.get_engine_command(command.id)
        assert settled is not None
        self.assertEqual(settled.status, "rejected")
        self.assertIn("ORD-3 waits for ORD-2 (todo)", settled.result_detail)
        self.assertEqual(engine._run_requests, [])


class ShownDependencyTests(unittest.TestCase):
    """`foreman task show` and `foreman board` say what a task waits for."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "foreman.db"
        store = ForemanStore(str(self.db_path))
        store.initialize()
        _seed(store, temp.name)
        _finish(store, "a")
        store.close()

    def run_cli(self, *argv: str) -> str:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", str(self.db_path)])
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue()

    def test_task_show_lists_each_dependency_with_its_status(self) -> None:
        self.assertIn("Waits for: ORD-1 (done)", self.run_cli("task", "show", "b"))
        self.assertIn("Waits for: ORD-2 (todo)", self.run_cli("task", "show", "c"))
        self.assertIn("Waits for: nothing", self.run_cli("task", "show", "d"))

    def test_deleting_a_task_releases_the_tasks_that_waited_for_it(self) -> None:
        store = ForemanStore(str(self.db_path))
        self.addCleanup(store.close)
        waiting = store.get_task("c")
        waiting.depends_on_task_ids = ["b", "d"]
        store.save_task(waiting)
        self.assertEqual([task.id for task in store.tasks_waiting_for("b")], ["c"])

        store.delete_task("b")

        # Left waiting for a task that is gone, it could never start (FOR-F24).
        self.assertEqual(store.get_task("c").depends_on_task_ids, ["d"])
        self.assertEqual(store.tasks_waiting_for("b"), [])
        self.assertIn("Waits for: ORD-4 (todo)", self.run_cli("task", "show", "c"))

    def test_deleting_says_which_tasks_no_longer_wait(self) -> None:
        from foreman.mutations import Mutations

        store = ForemanStore(str(self.db_path))
        self.addCleanup(store.close)
        removal = Mutations(store, via="cli", actor="ada").delete_task(store.get_task("b"))

        self.assertEqual(
            removal.warning, "No longer waited for: ORD-3 waited for this task and does not now."
        )

    def test_task_show_names_a_dependency_that_no_longer_exists(self) -> None:
        store = ForemanStore(str(self.db_path))
        self.addCleanup(store.close)
        waiting = store.get_task("d")
        waiting.depends_on_task_ids = ["gone"]  # as a database written before FOR-F24 may hold
        store.save_task(waiting)

        self.assertIn("Waits for: gone (deleted)", self.run_cli("task", "show", "d"))

    def test_a_dependency_is_named_by_its_key_as_a_person_types_it(self) -> None:
        self.run_cli("task", "edit", "d", "--depends-on", "ORD-3", "--depends-on", "c")

        store = ForemanStore(str(self.db_path))
        self.addCleanup(store.close)
        self.assertEqual(store.get_task("d").depends_on_task_ids, ["c"])

    def test_a_dependency_that_names_no_task_is_refused(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["task", "edit", "d", "--depends-on", "ORD-99", "--db", str(self.db_path)])
        self.assertNotEqual(code, 0)
        self.assertIn("Dependency task not found in this project: ORD-99", out.getvalue() + err.getvalue())

    def test_the_board_states_the_order_rule_and_what_each_task_waits_for(self) -> None:
        out = self.run_cli("board", "proj")

        self.assertIn("Order: the engine starts To do tasks top to bottom", out)
        lines = out.splitlines()
        c_line = next(line for line in lines if "Task c" in line)
        self.assertIn("waits_for=ORD-2", c_line)
        b_line = next(line for line in lines if "Task b" in line)
        self.assertNotIn("waits_for", b_line, "a done dependency is not waited for")
        # The To do list is in the order the engine considers it.
        todo = [line for line in lines if "Task " in line and "| Task a" not in line]
        self.assertEqual(
            [next(t for t in "bcd" if f"Task {t}" in line) for line in todo], ["b", "c", "d"]
        )


if __name__ == "__main__":
    unittest.main()

"""Final review B reproductions (main 509a111: FOR-124, FOR-113, FOR-112).

Each test asserts the correct behaviour: a failure is a defect. Run from a
worktree of 509a111:

    cd <worktree> && env -u FOREMAN_DB PYTHONPATH=.:tests \
        <venv>/bin/python -m pytest <this file> -q -p no:cacheprovider
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "tests"))

from foreman.engine.orchestrator import ForemanOrchestrator  # noqa: E402
from foreman.engine.results import AgentExecutionResult  # noqa: E402
from foreman.mutations import Mutations  # noqa: E402
from foreman.store import ForemanStore  # noqa: E402

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor  # noqa: E402

TEST_FILE = "tests/test_titles.py"
QUESTION = {
    "question": "Which store holds it?",
    "options": ["A table", "A file"],
    "recommendation": {"option": 1, "why": "simpler"},
}


def plan(criteria, files=(), how=f"{TEST_FILE}::test_blank", **extra):
    return {
        "summary": "s",
        "criteria": [dict(criterion=c, added=a, check="test", how=how) for c, a in criteria],
        "expected_files": [dict(path=p, why="w") for p in files],
        **extra,
    }


class AsksBoundRepro(OrchestratorTestCase):
    """FOR-112: the bound on asks in a row."""

    def setUp(self):
        super().setUp()
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, self.task = self.seed_project(self.store, repo_path=repo_path)
        self.project.settings["completion_guard_enabled"] = False
        self.store.save_project(self.project)
        developer = self.roles["developer"]
        self.roles = {**self.roles, "developer": replace(
            developer, agent=replace(developer.agent, session_persistence=False))}

    @staticmethod
    def asks(**_):
        return AgentExecutionResult(outcome="ask", detail=QUESTION["question"],
                                    record={"kind": "question", "fields": dict(QUESTION)})

    def run_engine(self, handlers):
        ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows,
                            agent_executor=ScriptedAgentExecutor(handlers)).run_project(self.project.id)

    def test_after_a_person_unblocks_an_asks_block_the_agent_may_ask_again(self):
        from foreman.definitions.question import MAX_ASKS_IN_A_ROW, QUESTION_BLOCKED_REASON

        handlers = {("developer", 1): self.asks}
        self.run_engine(handlers)
        m = Mutations(self.store, via="cli", actor="op")
        for call in range(2, MAX_ASKS_IN_A_ROW + 2):
            m.answer_question(self.store.get_task(self.task.id), option=1)
            handlers[("developer", call)] = self.asks
            self.run_engine(handlers)
        blocked = self.store.get_task(self.task.id)
        self.assertIn("questions in a row", blocked.blocked_reason)
        # The person does what the block says: guidance, then unblock.
        m.unblock_task(blocked)
        # The agent, given the guidance, has one new question.
        handlers[("developer", MAX_ASKS_IN_A_ROW + 2)] = self.asks
        self.run_engine(handlers)
        after = self.store.get_task(self.task.id)
        self.assertEqual(after.blocked_reason, QUESTION_BLOCKED_REASON,
                         f"a person's unblock does not start a new row: {after.blocked_reason!r}")


class PlannerCapRepro(OrchestratorTestCase):
    """FOR-124: the frozen loop's cap, and what a person does at it."""

    FIRST = "def test_blank():\n    assert False\n"

    def setUp(self):
        super().setUp()
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, self.task = self.seed_project(
            self.store, repo_path=self.repo_path, workflow_id="development_planned",
            test_command="true", acceptance_criteria=None,
        )
        self.project.settings["completion_guard_enabled"] = False
        self.project.settings["labels"] = {"unclear": "needs planning"}
        self.store.save_project(self.project)

    def commit(self, task, files):
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, "c")

    def run_engine(self, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows,
                            agent_executor=executor).run_project(self.project.id)
        return executor

    def test_a_person_who_accepts_at_the_cap_is_not_sent_round_the_planner_again(self):
        def planned(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        def restores(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Restored.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], ["src/titles.py"],
                                               decision="Restored.")})

        n = iter(range(2, 50))

        def touches(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: f"def test_blank():\n    assert {next(n)}\n", "src/titles.py": f"x = {next(n)}\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        handlers = {("planner", 1): planned, ("planner", 2): restores, ("planner", 3): restores,
                    ("developer", 1): touches, ("developer", 2): touches, ("developer", 3): touches}
        self.run_engine(handlers)
        capped = self.store.get_task(self.task.id)
        self.assertEqual(capped.status, "blocked")
        self.assertTrue(capped.frozen.touched)
        # "the third change is a person's": the person accepts it and unblocks.
        m = Mutations(self.store, via="cli", actor="op")
        from foreman.history.write_scope import branch_head
        m.accept_frozen(capped, expected_head=branch_head(str(self.repo_path), capped.branch_name))
        m.unblock_task(self.store.get_task(self.task.id))
        handlers[("planner", 4)] = restores  # a fourth planner round would undo the person's acceptance
        handlers[("developer", 4)] = lambda **_: AgentExecutionResult(outcome="done", detail="Developed.")
        handlers[("code_reviewer", 1)] = lambda **_: AgentExecutionResult(outcome="approve", detail="ok")
        executor = self.run_engine(handlers)
        self.assertEqual(executor.call_counts.get("planner"), None,
                         "after a person accepted at the cap, the planner ran again")


if __name__ == "__main__":
    unittest.main()


import test_routes_on_facts as _routes_tests  # noqa: E402


class RouteChosenTwiceRepro(_routes_tests.GitErrorWhileChoosingARouteTests):
    """FOR-113: the route is chosen in a guarded call, then chosen again unguarded."""

    def test_a_git_failure_on_the_second_reading_still_blocks_without_rerunning_the_step(self):
        from unittest import mock

        import foreman.history.routes as routes
        from foreman.repo.git import GitError

        real = routes.branch_changes
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:  # git fails once, transiently (an index.lock, a busy disk)
                raise GitError("transient")
            return real(*args, **kwargs)

        store, project, task = self._start()
        with mock.patch("foreman.history.routes.branch_changes", side_effect=flaky):
            try:
                self._run(store, project)
                raised = None
            except Exception as exc:  # noqa: BLE001
                raised = f"{type(exc).__name__}: {exc}"
        left = store.get_task(task.id)
        # Crash recovery resumes an in_progress task at its persisted step
        # (engine/recovery.py): a task left in_progress at 'develop' reruns develop.
        self.assertFalse(
            left.status == "in_progress" and left.workflow_current_step == "develop",
            f"the engine raised {raised}; the finished develop step is the resume point "
            f"({left.workflow_current_step!r}, {left.status}), so recovery runs it again",
        )

    # unittest would otherwise also collect the base class's own test here
    test_the_task_blocks_and_unblocking_chooses_the_route_without_rerunning_the_step = None

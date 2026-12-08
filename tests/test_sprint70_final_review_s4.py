"""Sprint 70's final review (FOR-128): the S3 words and the S4 findings.

The S3 reproductions are in ``test_sprint70_final_review_b.py`` and
``frontend/src/pages/task/PlanCriterionMatch.test.jsx``; these cover what they
do not: the words a block gives, and each S4 finding.
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from foreman.domain.transitions import move_task
from foreman.definitions.question import (  # noqa: E402
    MAX_EARLIER_SECTION_CHARS,
    asks_exceeded_reason,
    earlier_answers_section,
)
from foreman.definitions.roles import ladder_room_of  # noqa: E402
from foreman.definitions.workflows import WorkflowLoadError, load_workflow_text  # noqa: E402
from foreman.engine.orchestrator import ForemanOrchestrator  # noqa: E402
from foreman.engine.plan import plan_problems  # noqa: E402
from foreman.engine.prompts import builds_on_branch  # noqa: E402
from foreman.engine.results import AgentExecutionResult  # noqa: E402
from foreman.mutations import Mutations  # noqa: E402
from foreman.store import ForemanStore  # noqa: E402

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor  # noqa: E402
import test_routes_on_facts as routes_tests  # noqa: E402
from test_sprint70_final_review_b import PlannerCapRepro, plan  # noqa: E402

QUESTION = {
    "question": "Which store holds it?",
    "options": ["A table", "A file"],
    "recommendation": {"option": 1, "why": "simpler"},
}


class AsksExceededWordsTests(unittest.TestCase):
    """S3-4: the question that tripped the bound is in the reason."""

    def test_the_reason_names_the_last_question_its_options_and_what_unblock_does(self) -> None:
        reason = asks_exceeded_reason("develop", 4, QUESTION)
        self.assertIn("'develop' asked 4 questions in a row", reason)
        self.assertIn("Which store holds it?", reason)
        self.assertIn("1. A table", reason)
        self.assertIn("2. A file", reason)
        self.assertIn("Recommended: 1 (simpler)", reason)
        self.assertIn("unblocking starts a new row", reason)

    def test_a_missing_question_leaves_the_reason_whole(self) -> None:
        self.assertNotIn("Its last question", asks_exceeded_reason("develop", 4, {}))


class PlanCapWordsTests(PlannerCapRepro):
    """S3-2: the cap's reason says what Unblock does at a freezing step."""

    def test_the_cap_reason_says_what_unblock_will_do(self) -> None:
        def planned(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_titles.py": self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        def restores(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_titles.py": self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Restored.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], ["src/titles.py"],
                                               decision="Restored.")})

        n = iter(range(2, 50))

        def touches(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_titles.py": f"def test_blank():\n    assert {next(n)}\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_engine({("planner", 1): planned, ("planner", 2): restores, ("planner", 3): restores,
                         ("developer", 1): touches, ("developer", 2): touches, ("developer", 3): touches})
        capped = self.store.get_task(self.task.id)
        self.assertEqual(capped.status, "blocked")
        # Sprint 71 (FOR-140): the touched files are named, and accepting is
        # offered for every one of them.
        self.assertIn("Frozen files changed since they were frozen: tests/test_titles.py.", capped.blocked_reason)
        self.assertIn("Accept the change to every one of them, then unblock, to go on to step 'develop'",
                      capped.blocked_reason)
        self.assertIn("unblock without accepting them all (or after restoring them) to run the step once more",
                      capped.blocked_reason)

        # Unblocking without accepting runs the planner once more, as it says.
        Mutations(self.store, via="cli", actor="op").unblock_task(capped)
        resumed = self.store.get_task(self.task.id)
        self.assertEqual(resumed.workflow_current_step, "plan")

    # The base class's test runs in its own module.
    test_a_person_who_accepts_at_the_cap_is_not_sent_round_the_planner_again = None


class ReviewerPromptTests(unittest.TestCase):
    """S4: a reviewer on the branch is not told it may not edit the checks it judges."""

    def setUp(self) -> None:
        from foreman.definitions.roles import load_roles

        self.roles = load_roles()

    def test_a_reviewer_that_runs_on_the_branch_judges(self) -> None:
        reviewer = self.roles["code_reviewer"]
        on_branch = replace(reviewer, run_scope="branch", write_scope=None)
        self.assertFalse(builds_on_branch(on_branch))

    def test_a_role_that_writes_nothing_judges(self) -> None:
        developer = self.roles["developer"]
        self.assertTrue(builds_on_branch(developer))
        self.assertFalse(builds_on_branch(replace(developer, write_scope="none")))
        self.assertFalse(builds_on_branch(replace(developer, run_scope="sandbox", write_scope="none")))


class VisitsRouteWithALadderTests(unittest.TestCase):
    """S4: a ``visits:`` route past a cap is reachable within the role's model ladder."""

    def _text(self, fact: str) -> str:
        t = routes_tests
        return (t.HEAD + t.ROUTE_PLAN.replace("no_criteria", fact) + t.ROUTE_DEFAULT + t.DEVELOP + t.TAIL).replace(
            'id = "develop"\nrole = "developer"', 'id = "develop"\nrole = "developer"\nmax_visits = 2'
        )

    def test_the_ladder_makes_room(self) -> None:
        t = routes_tests
        text = self._text("visits:develop>=3")
        with self.assertRaises(WorkflowLoadError):
            load_workflow_text(text, "routed.toml", role_outcomes=t.OUTCOMES, branch_roles=t.BRANCH_ROLES)
        load_workflow_text(
            text, "routed.toml", role_outcomes=t.OUTCOMES, branch_roles=t.BRANCH_ROLES,
            ladder_room={"developer": 2},
        )
        with self.assertRaises(WorkflowLoadError) as caught:
            load_workflow_text(
                self._text("visits:develop>=5"), "routed.toml", role_outcomes=t.OUTCOMES,
                branch_roles=t.BRANCH_ROLES, ladder_room={"developer": 2},
            )
        self.assertIn("and 2 more for its role's models", str(caught.exception))

    def test_the_room_is_the_engines(self) -> None:
        from foreman.definitions.roles import load_roles

        developer = load_roles()["developer"]
        one = replace(developer, agent=replace(developer.agent, model_ladder=("a",)))
        two = replace(developer, agent=replace(developer.agent, model_ladder=("a", "b"), escalate_after=2))
        self.assertEqual(ladder_room_of({"developer": one}), {})
        self.assertEqual(ladder_room_of({"developer": two}), {"developer": 4})


class EarlierAnswersBoundTests(unittest.TestCase):
    """S4: earlier answers in a prompt are bounded."""

    def test_the_section_is_bounded_and_the_latest_answer_is_whole(self) -> None:
        # Sprint 71 (FOR-140): bounded as a section, not answer by answer; the
        # latest answer is never cut.
        answers = [
            {"question": f"Q{n} " + "x" * 5000, "text": f"A{n} " + "y" * 5000, "answered_by": "op", "step": "develop"}
            for n in range(17)
        ]
        section = earlier_answers_section(answers)
        self.assertIn("older left out", section)
        self.assertNotIn("Q0 ", section)
        self.assertIn("A16 " + "y" * 5000, section)
        self.assertLess(len(section), MAX_EARLIER_SECTION_CHARS + 2 * 5100 + 500)


class CarriedWhileWaitingTests(OrchestratorTestCase):
    """S4: what the session was given when it asked is not "carried while you waited"."""

    def setUp(self) -> None:
        super().setUp()
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.repo_path = repo_path
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, self.task = self.seed_project(self.store, repo_path=repo_path)
        self.project.settings["completion_guard_enabled"] = False
        self.store.save_project(self.project)
        developer = self.roles["developer"]
        self.roles = {**self.roles, "developer": replace(
            developer, agent=replace(developer.agent, session_persistence=True))}

    def _run(self, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows,
                            agent_executor=executor).run_project(self.project.id)
        return executor

    @staticmethod
    def _asks(**_):
        return AgentExecutionResult(outcome="ask", detail=QUESTION["question"], session_id="s-1",
                                    record={"kind": "question", "fields": dict(QUESTION)})

    def _finishes(self, *, task, prompt, carried_output):
        tree = self.work_dir(task, self.repo_path)
        self.write_text(tree / "ready.txt", "x\n")
        self.commit_all(tree, "feat: work")
        return AgentExecutionResult(outcome="done", detail="Done.", session_id="s-1")

    def test_the_feedback_the_asking_session_was_given_is_not_carried_again(self) -> None:
        task = self.store.get_task(self.task.id)
        move_task(task, "develop", made_by="step", outcome="test", again=True)
        task.workflow_carried_output = "The review said: name the table."
        self.store.save_task(task)
        first = self._run({("developer", 1): self._asks})
        self.assertIn("The review said: name the table.", first.capture("developer", 1).prompt)
        Mutations(self.store, via="cli", actor="op").answer_question(self.store.get_task(self.task.id), option=1)
        approve = lambda **_: AgentExecutionResult(outcome="approve", detail="ok")  # noqa: E731
        resumed = self._run({("developer", 1): self._finishes, ("code_reviewer", 1): approve})
        prompt = resumed.capture("developer", 1).prompt
        self.assertIn("### Your question, and the answer", prompt)
        self.assertNotIn("Carried while you waited", prompt)


class RouteLineOnUnblockTests(routes_tests.GitErrorWhileChoosingARouteTests):
    """S4: a route a person's unblock chooses is a line in the Activity."""

    def test_unblocking_records_the_route_taken(self) -> None:
        from types import SimpleNamespace
        from unittest import mock

        from foreman.history.routes import ROUTE_TAKEN_EVENT
        from foreman.mutations.tasks import TaskMutations
        from foreman.repo.git import GitError

        store, project, task = self._start()
        with mock.patch("foreman.history.routes.branch_changes", side_effect=GitError("boom")):
            self._run(store, project)
        fake = SimpleNamespace(workflows={**self.workflows, "routed": self.wf}, roles=self.roles)
        with mock.patch("foreman.definitions.layers.project_definitions", return_value=fake), mock.patch(
            "foreman.mutations.tasks.project_definitions", return_value=fake
        ):
            TaskMutations(store, via="cli").unblock_task(store.get_task(task.id))
        taken = [
            e for e in store.list_events(task_id=task.id)
            if e.event_type == ROUTE_TAKEN_EVENT and e.payload["from_step"] == "develop"
        ]
        self.assertEqual(len(taken), 1)
        self.assertEqual(taken[0].payload["to_step"], "docs_test")

    test_the_task_blocks_and_unblocking_chooses_the_route_without_rerunning_the_step = None


class PlannerFilesJudgedAgainstTheTasksStartTests(OrchestratorTestCase):
    """S4: the planner's files are judged against the default branch before the task."""

    def test_a_file_the_default_branch_gained_since_is_still_the_planners_own(self) -> None:
        from foreman.repo.git import run_git

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        _, _, task = self.seed_project(store, repo_path=repo_path, acceptance_criteria=None)
        before = run_git(repo_path, "rev-parse", "HEAD").stdout.strip()
        task.branch_name = "feat/plan"
        run_git(repo_path, "checkout", "-q", "-b", "feat/plan")
        self.write_text(repo_path / "tests" / "test_titles.py", "def test_blank():\n    assert False\n")
        self.commit_all(repo_path, "test: the plan's check")
        after = run_git(repo_path, "rev-parse", "HEAD").stdout.strip()
        # Meanwhile the default branch gains a file at the same path.
        run_git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "tests" / "test_titles.py", "def test_other():\n    pass\n")
        self.commit_all(repo_path, "test: another")
        run_git(repo_path, "checkout", "-q", "feat/plan")
        fields = plan([("A blank title is refused", True)], ["src/titles.py"],
                      how="tests/test_titles.py::test_blank")
        problems = plan_problems(str(repo_path), task, fields, before=before, after=after, default_branch="main")
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()

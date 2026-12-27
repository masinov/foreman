"""An approval holds only for the acceptance criteria it judged (ADR approval-of-criteria, FOR-395)."""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path

import pytest

from engine_support import SEEDED_CRITERIA, OrchestratorTestCase, ScriptedAgentExecutor
from foreman.data import WORKFLOWS_DIR
from foreman.domain.facts import AGENT_SAID, make_fact
from foreman.domain.judged_criteria import changes_text, criteria_changed, judged_criteria
from foreman.domain.models import Task
from foreman.engine.builtins.completion import CompletionGuard, merge_refusals
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
from foreman.mutations.base import MutationError
from foreman.store import ForemanStore
from test_merge_rests_on_tests import _branch, _keep, _merge, _pin, _record
from test_task_responsible import _as

EDITED = "Task reaches done after review, test, and merge.\nThe old name still works."
CHANGE_HEADING = "## The acceptance criteria changed after the last approval"
UPDATED_ROUTE = '[[transitions]]\nfrom = "merge"\ntrigger = "completion:updated"\nto = "test"\n'


def _older(workflow_id: str = "development", *, routes_updated: bool = True) -> str:
    """A shipped workflow's text as a project saved it before merge steps declared `requires`."""

    text = (WORKFLOWS_DIR / f"{workflow_id}.toml").read_text(encoding="utf-8")
    text = "\n".join(line for line in text.splitlines() if not line.startswith("requires = ")) + "\n"
    if not routes_updated:
        assert UPDATED_ROUTE in text
        text = text.replace(UPDATED_ROUTE, "")
    return text


class JudgedCriteriaTests(unittest.TestCase):
    def test_white_space_alone_is_no_change_and_a_verdict_without_criteria_never_differs(self) -> None:
        verdict = {"criteria": judged_criteria("- one\n- two")}
        for same in ("- one\n- two\n", "- one  \r\n\r\n- two", "\n- one\n- two"):
            self.assertFalse(criteria_changed(verdict, same))
        for other in ("- one", "- one\n- two!", "- two\n- one", "", None):
            self.assertTrue(criteria_changed(verdict, other))
        for before_this in ({}, {"criteria": None}, None):
            self.assertFalse(criteria_changed(before_this, "- other"))

    def test_the_changes_are_shown_line_by_line(self) -> None:
        verdict = {"criteria": judged_criteria("- one\n- two\n- three")}
        self.assertEqual(changes_text(verdict, "- one\n- 2\n- three\n- four"), "  - one\n- - two\n+ - 2\n  - three\n+ - four")


class ThroughTheEngine(OrchestratorTestCase):
    """The engine runs the task; a person edits its criteria at some moment of it."""

    def _start(self, *, workflow_id: str = "development", kept: str | None = None, merge_approval: str = "auto"):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(store, repo_path=repo_path, workflow_id=workflow_id)
        project.settings["merge_approval"] = merge_approval
        store.save_project(project)
        if kept is not None:
            _keep(store, project, workflow_id, kept)
        self.repo_path = repo_path
        self.executor = ScriptedAgentExecutor({("developer", 1): self._develop})
        return store, project, task

    def _develop(self, *, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
        work = self.work_dir(task, self.repo_path)
        self.write_text(work / "ready.txt", "ready\n")
        self.write_text(work / "feature.py", "x = 1\n")
        self.commit_all(work, "feat: work")
        return AgentExecutionResult(outcome="done", detail="Done.")

    @staticmethod
    def _approve(**_) -> AgentExecutionResult:
        return AgentExecutionResult(outcome="approve", detail="Approved.")

    @staticmethod
    def _edit(store: ForemanStore, criteria: str = EDITED) -> None:
        Mutations(store, via="cli", actor="mario").edit_task(
            store.get_task("task-1"), {"acceptance_criteria": criteria}
        )

    def _editing(self, store: ForemanStore):
        def approve(**_) -> AgentExecutionResult:
            self._edit(store)
            return self._approve()

        return approve

    def _run(self, store: ForemanStore) -> Task:
        # The project's own definitions, read from the database as `foreman run` reads them.
        ForemanOrchestrator(store, agent_executor=self.executor).run_project("project-1")
        return store.get_task("task-1")

    def _steps(self, store: ForemanStore) -> list[str]:
        return [
            run.workflow_step for run in store.list_runs(task_id="task-1") if run.role_id != "_builtin:orchestrator"
        ]

    @staticmethod
    def _verdicts(store: ForemanStore) -> list[str]:
        return [fact.value["criteria"]["text"] for fact in store.facts("task-1", names=("review.verdict",))]

    def _guards(self, store: ForemanStore) -> list[dict]:
        return [fact.value for fact in store.facts("task-1", names=("merge.guard",))]

    def test_criteria_edited_while_the_review_runs_are_not_approved_by_it(self) -> None:
        store, _, _ = self._start()
        self.executor.handlers.update(
            {("code_reviewer", 1): self._editing(store), ("code_reviewer", 2): self._approve}
        )
        task = self._run(store)

        self.assertEqual(task.status, "done", task.blocked_reason)
        # Reviewed again, and never developed again.
        self.assertEqual(
            self._steps(store),
            ["develop", "test", "review", "merge_approval", "merge", "test", "review", "merge_approval", "merge", "done"],
        )
        # Each verdict is of the criteria its review was given when it started.
        self.assertEqual(self._verdicts(store), [SEEDED_CRITERIA, EDITED])
        refused, passed = self._guards(store)
        self.assertEqual((refused["passed"], passed["passed"]), (False, True))
        unmet = next(item for item in refused["requirements"] if item["name"] == "code_review")
        self.assertEqual((unmet["status"], unmet["checks"]), ("unmet", ["criteria_changed"]))
        self.assertIn("acceptance criteria changed", unmet["reason"])
        # The second review is shown what changed; the first had nothing to be shown.
        self.assertNotIn(CHANGE_HEADING, self.executor.capture("code_reviewer", 1).prompt)
        again = self.executor.capture("code_reviewer", 2).prompt
        shown = again[again.index(CHANGE_HEADING):]
        self.assertIn(f"  {SEEDED_CRITERIA}\n+ The old name still works.", shown)
        self.assertIn("Code review: approve", again)
        self.assertIn("of acceptance criteria that have changed since", again)

    def test_criteria_edited_while_the_task_waits_for_its_merge_approval_are_reviewed(self) -> None:
        store, _, _ = self._start(merge_approval="human")
        self.executor.handlers.update({("code_reviewer", 1): self._approve, ("code_reviewer", 2): self._approve})
        waiting = self._run(store)
        self.assertEqual(waiting.workflow_current_step, "merge_approval")
        self._edit(store)
        Mutations(store, via="cli", actor="mario").decide_gate(store.get_task("task-1"), "approve")

        # The approval of the merge does not stand in for the review: the person is asked again after it.
        waiting = self._run(store)
        self.assertEqual((waiting.status, waiting.workflow_current_step), ("blocked", "merge_approval"))
        self.assertEqual(self.executor.call_counts, {"developer": 1, "code_reviewer": 2})
        Mutations(store, via="cli", actor="mario").decide_gate(store.get_task("task-1"), "approve")
        done = self._run(store)
        self.assertEqual(done.status, "done", done.blocked_reason)

    def test_a_security_approval_is_of_the_criteria_it_judged(self) -> None:
        store, _, _ = self._start(workflow_id="development_secure")
        self.executor.handlers.update(
            {
                ("code_reviewer", 1): self._approve,
                ("security_reviewer", 1): self._editing(store),
                ("code_reviewer", 2): self._approve,
                ("security_reviewer", 2): self._approve,
            }
        )
        task = self._run(store)
        self.assertEqual(task.status, "done", task.blocked_reason)
        self.assertEqual(self.executor.call_counts["developer"], 1)
        refused = {item["name"]: item for item in self._guards(store)[0]["requirements"]}
        self.assertEqual(refused["security_review"]["checks"], ["criteria_changed"])
        self.assertIn("the security review that approved it", refused["security_review"]["reason"])
        shown = self.executor.capture("security_reviewer", 2).prompt
        self.assertIn("A security review approved this task", shown[shown.index(CHANGE_HEADING):])

    def test_a_projects_older_copy_of_the_workflow_reviews_again(self) -> None:
        store, _, _ = self._start(kept=_older())
        self.executor.handlers.update(
            {("code_reviewer", 1): self._editing(store), ("code_reviewer", 2): self._approve}
        )
        task = self._run(store)
        self.assertEqual(task.status, "done", task.blocked_reason)
        self.assertEqual(self.executor.call_counts, {"developer": 1, "code_reviewer": 2})

    def test_a_copy_without_the_route_says_what_to_do_and_the_move_it_names_works(self) -> None:
        store, _, _ = self._start(kept=_older(routes_updated=False))
        self.executor.handlers.update(
            {("code_reviewer", 1): self._editing(store), ("code_reviewer", 2): self._approve}
        )
        blocked = self._run(store)
        self.assertEqual((blocked.status, blocked.workflow_current_step), ("blocked", "merge"))
        self.assertIn("acceptance criteria changed", blocked.blocked_reason)
        self.assertIn("--to review --reason", blocked.blocked_reason)
        self.assertIn("'completion:updated'", blocked.blocked_reason)
        # An Unblock does not send it to be developed again.
        mutations = Mutations(store, via="cli", actor="mario")
        self.assertEqual(mutations.unblock_task(blocked).workflow_current_step, "merge")

        mutations.move_task_to_step(store.get_task("task-1"), "review", reason="The criteria changed")
        done = self._run(store)
        self.assertEqual(done.status, "done", done.blocked_reason)
        self.assertEqual(self.executor.call_counts, {"developer": 1, "code_reviewer": 2})

    def test_a_review_resumed_with_an_answer_is_told_the_criteria_it_is_recorded_as_judging(self) -> None:
        filed = "- Files are kept.\n- Files over 1 MB are refused, unless the user is an admin"
        cases = {
            "added to": f"{filed}\n- The old name still works.",
            "cut at its end": "- Files are kept.\n- Files over 1 MB are refused",
            "its last line removed": "- Files are kept.",
            "its first line removed": "- Files over 1 MB are refused, unless the user is an admin",
            "removed altogether": "",
            "unchanged": filed,
        }
        for name, now in cases.items():
            with self.subTest(name):
                self._answer_after_an_edit(filed, now)

    def _answer_after_an_edit(self, filed: str, now: str) -> None:
        """A review asks, the criteria become ``now`` while it waits, and its session is resumed with the answer."""

        store, project, _ = self._start()
        self._edit(store, filed)

        def ask(**_) -> AgentExecutionResult:
            fields = {"question": "Which?", "options": ["A", "B"], "recommendation": {"option": 1, "why": "A."}}
            return AgentExecutionResult(
                outcome="ask", detail="Which?", session_id="s1", record={"kind": "question", "fields": fields}
            )

        self.executor.handlers.update({("code_reviewer", 1): ask, ("code_reviewer", 2): self._approve})
        role = self.roles["code_reviewer"]
        roles = {**self.roles, "code_reviewer": replace(role, agent=replace(role.agent, session_persistence=True))}

        def run() -> None:
            ForemanOrchestrator(
                store, roles=roles, workflows=self.workflows, agent_executor=self.executor
            ).run_project(project.id)

        run()
        if now != filed:
            self._edit(store, now)
        Mutations(store, via="cli", actor="mario").answer_question(store.get_task("task-1"), option=1)
        run()
        resumed = self.executor.capture("code_reviewer", 2).prompt
        self.assertIn("You asked: Which?", resumed)
        # The session's next message, not the whole prompt again.
        self.assertNotIn("### Acceptance Criteria", resumed)
        told = resumed.split("not against those you were given before:\n\n", 1)[1].strip()
        self.assertEqual(told, now or "(none: the task has no acceptance criteria now)")
        self.assertEqual(self._verdicts(store), [now])


# --- The guard alone ---------------------------------------------------------------------


def _verdict(store: ForemanStore, task: Task, head: str, criteria: str | None) -> None:
    value = {"outcome": "approve", "decision": "approve", "review_kind": "code"}
    store.record_facts(
        [
            make_fact(
                project_id=task.project_id, owner_id=task.id, name="review.verdict", level=AGENT_SAID,
                actor="code_reviewer", step="review", visit=2, subject=head,
                value={**value, "criteria": judged_criteria(criteria)},
            )
        ]
    )


def _set(store: ForemanStore, olga, task: Task, criteria: str) -> Task:
    _as(store, olga).edit_task(store.get_task(task.id), {"acceptance_criteria": criteria})
    return store.get_task(task.id)


def test_a_verdict_recorded_before_this_counts_as_it_did(store: ForemanStore, tmp_path: Path) -> None:
    _, project, olga, task, head = _branch(store, tmp_path)
    _record(store, task, head)  # names no criteria
    merged = _merge(store, project, _set(store, olga, task, "- another"))
    assert merged.outcome == "success", merged.detail


def test_the_merge_reads_the_criteria_as_they_are_not_as_its_step_read_them(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo, project, olga, task, head = _branch(store, tmp_path)
    _record(store, task, head)
    _verdict(store, task, head, "- works")
    read_before = store.get_task(task.id)
    _set(store, olga, task, "- another")
    result = _merge(store, project, read_before)
    assert result.outcome == "updated"
    assert "acceptance criteria changed" in result.detail
    # Put back, the approval is of them again.
    _set(store, olga, task, "- works")
    assert _merge(store, project, store.get_task(task.id)).outcome == "success"


def test_a_pass_over_is_of_the_criteria_it_was_given_for_and_the_proof_does_not_stand_in(
    store: ForemanStore, tmp_path: Path
) -> None:
    _, project, olga, task, head = _branch(store, tmp_path)
    _record(store, task, head)
    _verdict(store, task, head, "- works")
    task = _set(store, olga, task, "- another")
    task.workflow_current_step = "review"
    store.save_task(task)

    def refusals(p, t):
        return merge_refusals(store, p, t)

    people = _as(store, olga)
    assert [name for name, _ in refusals(project, task)] == ["criteria_changed"]
    with pytest.raises(MutationError, match="criteria_changed: The task's acceptance criteria changed"):
        people.move_task_to_step(task, "merge", reason="A typo.", merge_refusals=refusals)
    people.move_task_to_step(
        task, "merge", reason="A typo.", pass_over=["criteria_changed"], merge_refusals=refusals
    )
    assert refusals(project, store.get_task(task.id)) == []
    # Changed once more, they are criteria nobody reviewed or let through.
    task = _set(store, olga, task, "- a third")
    assert [name for name, _ in refusals(project, task)] == ["criteria_changed"]
    _set(store, olga, task, "- another")
    guard = CompletionGuard()
    task = store.get_task(task.id)
    evidence = guard._build_completion_evidence(project=project, task=task, store=store)
    outcome = guard.evaluate_guard(task, evidence, project, store).requirements[1]
    assert (outcome.status, outcome.check) == ("passed_over", "criteria_changed")


@pytest.mark.parametrize("workflow_id", ["development", "development_planned", "development_tiered", "development_secure"])
def test_every_shipped_workflow_and_its_older_copy_has_a_way_back_to_review(
    store: ForemanStore, tmp_path: Path, workflow_id: str
) -> None:
    _, project, _, task, _ = _branch(store, tmp_path)
    _pin(store, task, _older(workflow_id))
    assert CompletionGuard()._steps_to_review_again(project, task, store, "merge") == ()

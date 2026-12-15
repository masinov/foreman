"""The engine knows a workflow's steps by their roles, never by their ids (FOR-262).

A project's own workflow names its steps as it likes: the merge step is the
one whose role is ``_builtin:merge``, a security review is a step whose role
declares ``review_kind = "security"``, and the step a merge conflict goes back
to is the one the workflow's edges name. Here the shipped secure workflow is
saved under another id with every step renamed, and it behaves as the shipped
one does.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from foreman.data import WORKFLOWS_DIR
from foreman.definitions.layers import project_definitions, save_workflow
from foreman.definitions.workflows import review_kinds
from foreman.domain.merge_requirements import MergeRequirement
from foreman.domain.models import CompletionEvidence, Task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

#: The shipped secure workflow's step ids, and what the project calls them.
RENAMED = {
    "develop": "build",
    "test": "check",
    "code_review": "peer_check",
    "security_review": "threat_check",
    "merge_approval": "sign_off",
    "merge": "land",
    "done": "finish",
}
WORKFLOW_ID = "acme_review"


def renamed_secure_workflow() -> str:
    """The shipped ``development_secure`` text, under another id and with every step renamed."""

    text = (WORKFLOWS_DIR / "development_secure.toml").read_text(encoding="utf-8")
    text = text.replace('id = "development_secure"', f'id = "{WORKFLOW_ID}"', 1)
    return re.sub(
        r'^(id|from|to) = "([a-z_]+)"$',
        lambda m: f'{m.group(1)} = "{RENAMED.get(m.group(2), m.group(2))}"',
        text,
        flags=re.MULTILINE,
    )


class StepsKnownByRoleTests(OrchestratorTestCase):
    def _seed(self, store: ForemanStore, repo_path: Path):
        project, sprint, task = self.seed_project(
            store, repo_path=repo_path, task_title="Ship the renamed workflow slice"
        )
        save_workflow(store, project.id, renamed_secure_workflow(), changed_by="tests")
        project.workflow_id = WORKFLOW_ID
        store.save_project(project)
        return project, sprint, task

    def test_the_renamed_workflow_declares_its_merge_conflict_step_and_its_security_review(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, _ = self._seed(store, repo_path)
            definitions = project_definitions(store, project.id)
            workflow = definitions.workflows[WORKFLOW_ID]

            self.assertEqual([step.id for step in workflow.steps], list(RENAMED.values()))
            self.assertEqual(workflow.merge_conflict_steps(), frozenset({"build"}))
            self.assertEqual(review_kinds(workflow, definitions.roles), frozenset({"code", "security"}))
            development = definitions.workflows["development"]
            self.assertEqual(review_kinds(development, definitions.roles), frozenset({"code"}))

    def test_the_merge_guard_asks_for_a_security_approval_the_workflow_declares(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self._seed(store, repo_path)
            task.branch_name = "feat/task-1"
            evidence = CompletionEvidence(
                task_id=task.id,
                task_title=task.title,
                acceptance_criteria=task.acceptance_criteria or "",
                changed_files=("feature.py",),
                proof_status="passed",
                review_outcome="approve",
            )
            guard = BuiltinExecutor()

            refused = guard._completion_guard_block_reason(task, evidence, project, store)
            self.assertIsNotNone(refused)
            assert refused is not None
            self.assertIn("Security review not approved", refused)

            approved = replace(evidence, security_review_outcome="approve")
            self.assertIsNone(guard._completion_guard_block_reason(task, approved, project, store))

            # The engine hands the guard the declared requirements of the workflow it runs.
            self.assertIsNone(
                guard._completion_guard_block_reason(
                    task,
                    evidence,
                    project,
                    store,
                    requires=(MergeRequirement("tests_passed"), MergeRequirement("code_review")),
                )
            )

            # A workflow with no security review asks for none, whatever its id.
            project.workflow_id = "development"
            store.save_project(project)
            self.assertIsNone(guard._completion_guard_block_reason(task, evidence, project, store))

    def test_a_task_goes_through_the_renamed_workflow_as_through_the_shipped_one(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self._seed(store, repo_path)

            def move_main(name: str) -> None:
                self.write_text(repo_path / name, f"{name} landed on main\n")
                self.commit_all(repo_path, f"docs: {name} on main")

            def developer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                work = self.work_dir(task, repo_path)
                self.write_text(work / "feature.txt", "implementation\n")
                self.write_text(work / "ready.txt", "ready\n")
                self.commit_all(work, "feat: implement the slice")
                return AgentExecutionResult(outcome="done", detail="Implemented the slice.")

            def approve(detail: str, then=None):
                def handler(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                    if then is not None:
                        then()
                    return AgentExecutionResult(outcome="approve", detail=detail)

                return handler

            def peer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                # The default branch moves while the task goes back to its
                # build step: the branch is brought up to date before it.
                move_main("second.txt")
                return AgentExecutionResult(outcome="steer", detail="Name the helper more plainly.")

            def developer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                work = self.work_dir(task, repo_path)
                self.assertTrue((work / "second.txt").is_file(), "the branch was not refreshed before build")
                self.write_text(work / "feature.txt", "implementation, plainly named\n")
                self.commit_all(work, "refactor: name the helper plainly")
                return AgentExecutionResult(outcome="done", detail="Renamed the helper.")

            executor = ScriptedAgentExecutor(
                {
                    ("developer", 1): developer_one,
                    # Main moves before the merge: the merge step brings the
                    # branch up to date and sends it back to be tested.
                    ("code_reviewer", 1): approve("Approved.", then=lambda: move_main("first.txt")),
                    ("security_reviewer", 1): approve("No security issues."),
                    ("code_reviewer", 2): peer_two,
                    ("developer", 2): developer_two,
                    ("code_reviewer", 3): approve("Approved after the rename."),
                    ("security_reviewer", 2): approve("Still no security issues."),
                }
            )
            result = ForemanOrchestrator(store, agent_executor=executor).run_project(project.id)

            self.assertEqual(result.blocked_task_ids, (), result)
            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)

            runs = [r for r in store.list_runs(task_id=task.id) if r.role_id != "_builtin:orchestrator"]
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in runs],
                [
                    ("build", "done"),
                    ("check", "success"),
                    ("peer_check", "approve"),
                    ("threat_check", "approve"),
                    ("sign_off", "approve"),
                    ("land", "updated"),
                    ("check", "success"),
                    ("peer_check", "steer"),
                    ("build", "done"),
                    ("check", "success"),
                    ("peer_check", "approve"),
                    ("threat_check", "approve"),
                    ("sign_off", "approve"),
                    ("land", "success"),
                    ("finish", "success"),
                ],
            )
            syncs = [
                (event.payload.get("step"), event.payload.get("mode"))
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.branch_sync"
            ]
            self.assertIn(("land", "merge_update"), syncs)
            self.assertIn(("build", "refresh"), syncs)

        merged = self.git(repo_path, "ls-tree", "-r", "--name-only", "main").stdout
        self.assertIn("feature.txt", merged)

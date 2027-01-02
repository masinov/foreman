"""The manager in charge never passes over a check that failed (ADR manager-in-charge).

Unblocking some blocks accepts what a check refused. The owner's table says
that skipping a failed check asks a person, so those blocks wait for one,
whether the manager unblocks the task or sends it back.
"""

from __future__ import annotations

from engine_support import OrchestratorTestCase
from foreman.definitions.question import QUESTION_BLOCKED_REASON
from foreman.domain.actors import person_actor
from foreman.domain.blocks import BLOCK_KINDS, FAILED_CHECK_KINDS, Block
from foreman.domain.mandates import MANAGER_ACTOR
from foreman.domain.models import Task
from foreman.engine.results import AgentExecutionResult
from foreman.manager.alone import RETRIED_KINDS
from foreman.manager.proposals import MANAGER, Proposals
from foreman.mutations import Mutations, people
from foreman.store import ForemanStore
from test_mandates import MandateCase

#: What a write-scope violation keeps on the block.
VIOLATION = {
    "step": "code_review", "role": "code_reviewer", "kind": "committed",
    "from_sha": "a" * 40, "to_sha": "b" * 40, "paths": ["app.py"], "path_count": 1,
}


def lifting(task_id: str) -> tuple[dict, dict]:
    """The two operations that lift a block."""

    return (
        {"kind": "unblock_task", "task_id": task_id},
        {"kind": "send_back", "task_id": task_id, "guidance": "Once more."},
    )


class FailedCheckTests(MandateCase):
    def setUp(self) -> None:
        super().setUp()
        self.give()

    def blocked(self, task_id: str, block: Block | None) -> Task:
        return self.task(task_id, "blocked", blocked_reason="Stuck.", block=block)

    def test_lifting_a_block_that_stands_for_a_failed_check_waits(self) -> None:
        cases = {
            "leaked": (Block(kind="branch", step="develop"), "commits reached the default branch before the merge"),
            "scope": (Block(kind="write_scope", step="code_review", write_scope=VIOLATION), "outside what its role may"),
            "unchecked": (Block(kind="engine_error", step="develop", range_unchecked=True), "could not check"),
            "cut": (Block(kind="step_start", step="develop"), "a check of a step that was cut off found"),
            # What the checks of a cut-off step found is added to any block.
            "held": (Block(kind="person", write_scope=VIOLATION), "outside what its role may"),
            "old": (Block(kind="unrecorded"), "no record of why"),
            # A task blocked before blocks were recorded is given its record as it is read.
            "older": (None, "no record of why"),
        }
        for task_id, (block, why) in cases.items():
            self.blocked(task_id, block)
            for operation in lifting(task_id):
                with self.subTest(task_id, kind=operation["kind"]):
                    self.assert_waits(why, operation)
                    self.assertEqual(self.store.get_task(task_id).status, "blocked")

    def test_a_person_lifts_it_by_confirming(self) -> None:
        self.blocked("leaked", Block(kind="branch", step="develop"))
        proposal = self.assert_waits("before the merge", lifting("leaked")[0])
        olga = person_actor(self.olga.id)
        decided = Proposals(self.store, via="cli", actor=olga, person=self.olga).confirm(proposal.id)
        self.assertEqual((decided.state, decided.decided_by), ("confirmed", olga))
        self.assertEqual(self.store.get_task("leaked").status, "todo")

    def test_every_kind_of_block_is_decided(self) -> None:
        """A kind added later asks until somebody says that lifting it only tries again."""

        self.assertEqual(RETRIED_KINDS & (FAILED_CHECK_KINDS | {"unrecorded"}), set())
        self.assertEqual(
            RETRIED_KINDS | FAILED_CHECK_KINDS | {"unrecorded"}, set(BLOCK_KINDS),
            "say in foreman/manager/alone.py whether the manager may lift this kind of block alone",
        )

    def test_lifting_any_other_block_tries_again_and_is_the_managers(self) -> None:
        # A gate is sent back, and a question answered: neither is unblocked.
        for kind in sorted(RETRIED_KINDS - {"gate", "question", "route_unreadable"}):
            for operation in lifting(f"{kind}-{len(kind)}"):
                with self.subTest(kind, operation=operation["kind"]):
                    self.blocked(operation["task_id"], Block(kind=kind, step="develop", resume_at="develop"))
                    self.assert_applied(operation)
                    self.assertEqual(self.store.get_task(operation["task_id"]).status, "todo")

    def test_an_answer_does_not_accept_what_a_check_refused_either(self) -> None:
        self.asking("q1")
        task = self.store.get_task("q1")
        self.assertEqual(task.blocked_reason, QUESTION_BLOCKED_REASON)
        task.block = task.block.with_account(unchecked=True, violation=None)
        self.store.save_task(task)
        self.assert_waits("could not check", {"kind": "answer_question", "task_id": "q1", "option": 1, "about": "work"})


class LeakedCommitsTests(OrchestratorTestCase):
    """A developer's commit on the default branch before the merge, through the engine."""

    def leaking(self, store: ForemanStore, *, block_meanwhile: bool = False):
        """Run a task whose developer moves ``main`` to its own commit, with the manager in charge."""

        repo_path = self.repo_path
        store.initialize()
        project, sprint, _ = self.seed_project(store, repo_path=repo_path)
        people.add_person(store, login="olga", name="Olga", administrator=True, actor="tests")
        self.olga = store.get_person_by_login("olga")
        by_olga = Mutations(store, via="cli", actor=person_actor(self.olga.id), person=self.olga)
        by_olga.give_mandate(
            project, goal="Ship it.", sprint_ids=[sprint.id], until="finished", daily_limit_usd=20
        )

        def developer(*, task: Task, prompt: str, carried_output: str | None):
            tree = self.work_dir(task, repo_path)
            (tree / "ready.txt").write_text("ok\n")
            self.commit_all(tree, "feat: unreviewed work")
            self.git(tree, "update-ref", "refs/heads/main", "HEAD")
            if block_meanwhile:
                # The manager may block a task that runs: the Block waits for the step to end.
                held = self.settled(store, {"kind": "block_task", "task_id": task.id, "reason": "Hold on."})
                self.assertEqual(held.state, "confirmed", (held.waits, held.outcome))
                self.assertEqual(store.get_task(task.id).block_requested, "Hold on.")
            return AgentExecutionResult(outcome="done", detail="Implemented.")

        orchestrator, _, _ = self._run_with_developer(store, project, developer)
        return project, orchestrator

    def settled(self, store: ForemanStore, *operations):
        proposals = Proposals(store, via="cli")
        project = store.get_project("project-1")
        proposal = proposals.create(project, reason="Go on.", operations=list(operations), proposed_by=MANAGER)
        return proposals.settle(proposal.id)

    def assert_nobody_passes_it_over(self, store: ForemanStore) -> None:
        before = store.get_task("task-1")
        self.assertEqual(before.status, "blocked")
        self.assertIn("before the merge step", before.blocked_reason)
        for operation in lifting("task-1"):
            with self.subTest(operation["kind"]):
                proposal = self.settled(store, operation)
                self.assertEqual(proposal.state, "proposed", proposal.outcome)
                self.assertEqual(proposal.waits["kind"], operation["kind"])
                self.assertRegex(proposal.waits["why"], "commits reached the default branch before the merge")
                after = store.get_task("task-1")
                self.assertEqual((after.status, after.block), ("blocked", before.block))

    def setUp(self) -> None:
        super().setUp()
        self.repo_path, self.db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)

    def test_the_manager_alone_does_not_lift_the_block_of_leaked_commits(self) -> None:
        with ForemanStore(self.db_path) as store:
            self.leaking(store)
            self.assertEqual(store.get_task("task-1").block.kind, "branch")
            self.assert_nobody_passes_it_over(store)

    def test_a_block_that_waited_for_the_step_does_not_hide_what_the_check_found(self) -> None:
        """The manager's own Block, or a person's, is no way around it."""

        with ForemanStore(self.db_path) as store:
            project, orchestrator = self.leaking(store, block_meanwhile=True)
            # The next choice of a task applies a Block that is still waiting.
            orchestrator.run_project(project.id)
            task = store.get_task("task-1")
            self.assertIsNone(task.block_requested)
            self.assertIn("Hold on.", task.blocked_reason)
            self.assertEqual(task.block.kind, "branch")
            self.assertEqual(store.transitions(task.id)[-1].actor, MANAGER_ACTOR)
            self.assert_nobody_passes_it_over(store)

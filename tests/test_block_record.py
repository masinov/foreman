"""A block is on record with its kind, and unblocking reads the record (ADR-0053 decision 6).

For each kind a task is blocked through the path that blocks it, its events
are deleted (they are pruned with old runs), and Unblock still does what it
did. A task blocked before blocks were recorded is classified once, by the
old rules. And nothing outside that one-time classification reads a reason's
words or a task's events to learn a block's kind.
"""

from __future__ import annotations

import ast
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from foreman.domain.transitions import move_task
from foreman.history.blocks import block_of, blocked_kind, blocked_kind_counts
from foreman.domain.blocks import BLOCK_KINDS, Block, BlockError, write_scope_of
from foreman.domain.models import Event, Run, Task, utc_now_text
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord, AgentExecutionResult
from foreman.history.step_start import VIOLATION_EVENT, StartAccount
from foreman.mutations import Mutations, MutationError
from foreman.mutations.tasks import TaskMutations
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

REPO = Path(__file__).resolve().parents[1]

TIMED_OUT = AgentExecutionResult(
    outcome="error", status="timeout", detail="Run exceeded time limit.", failure_type="gate"
)
LOST = AgentExecutionResult(
    outcome="error",
    status="failed",
    detail="The worker box stopped answering while it ran this step.",
    failure_type="infrastructure",
)
WRONG = AgentExecutionResult(outcome="error", status="failed", detail="The agent gave no result.")
ASKS = AgentExecutionResult(
    outcome="ask",
    detail="Which one?",
    session_id="session-1",
    record={
        "kind": "question",
        "fields": {
            "question": "Which one?",
            "options": ["This", "That"],
            "recommendation": {"option": 1, "why": "Simpler."},
        },
    },
)
VIOLATION = {
    "step": "develop",
    "role": "developer",
    "kind": "commits",
    "from_sha": "a" * 40,
    "to_sha": "b" * 40,
    "paths": ["secret.txt"],
    "path_count": 1,
    "detail": "Step 'develop' wrote outside its scope: secret.txt",
}


class BlockRecordTests(OrchestratorTestCase):
    def _start(self, **settings):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, sprint, task = self.seed_project(store, repo_path=repo_path, test_command="test -f ready.txt")
        project.settings["completion_guard_enabled"] = False
        project.settings.update(settings)
        store.save_project(project)
        self.repo_path = repo_path
        self.sprint = sprint
        return store, project, task

    def _develop(self, *, task, prompt, carried_output):
        tree = self.work_dir(task, self.repo_path)
        self.write_text(tree / "ready.txt", "x\n")
        self.commit_all(tree, "feat: work")
        return AgentExecutionResult(outcome="done", detail="Done.")

    def _orchestrator(self, store, handlers=None, workflows=None):
        return ForemanOrchestrator(
            store,
            roles=self.roles,
            workflows=workflows or self.workflows,
            agent_executor=ScriptedAgentExecutor(handlers or {}),
        )

    def _run(self, store, project, handlers, workflows=None):
        self._orchestrator(store, handlers, workflows).run_project(project.id)

    @staticmethod
    def _forget_events(store: ForemanStore, task_id: str) -> None:
        with store._connection:
            store._connection.execute("DELETE FROM events WHERE task_id = %s", (task_id,))
        assert store.list_events(task_id=task_id) == []

    def _blocked(self, store, task_id: str, kind: str) -> Task:
        blocked = store.get_task(task_id)
        self.assertEqual(blocked.status, "blocked")
        self.assertIsNotNone(blocked.block, "the block is on record")
        self.assertEqual(blocked.block.kind, kind)
        self._forget_events(store, task_id)
        return store.get_task(task_id)

    def _at_step(self, store, project, task, step: str, **fields) -> Task:
        """The task in progress at ``step``, under the engine's lease, as when it is about to run it."""

        task.status = "in_progress"
        move_task(task, step, made_by="step", outcome="test", again=True)
        task.workflow_carried_output = "What the step was given."
        task.step_visit_counts = {"develop": 1, step: 1}
        for name, value in fields.items():
            setattr(task, name, value)
        store.save_task(task)
        return store.get_task(task.id)

    def _block_at_step(self, store, project, task, step, **arguments) -> Task:
        orchestrator = self._orchestrator(store)
        task = self._at_step(store, project, task, step)
        orchestrator.runner._block_at_step(task, step, **arguments)
        return store.get_task(task.id)

    def _unblocked_event(self, store, task_id):
        return store.latest_task_event(task_id, "human.task_unblocked")

    # ── Kinds the engine's run blocks with ─────────────────────────────────

    def test_a_timed_out_step_resumes_at_it_without_its_events(self) -> None:
        store, project, task = self._start()
        self._run(store, project, {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: TIMED_OUT})
        blocked = self._blocked(store, task.id, "step_timed_out")
        self.assertEqual((blocked.block.step, blocked.block.resume_at), ("review", "review"))
        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "review"))
        self.assertIsNone(resumed.block)

    def test_a_lost_step_resumes_at_it_without_its_events(self) -> None:
        store, project, task = self._start()
        self._run(store, project, {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: LOST})
        blocked = self._blocked(store, task.id, "step_lost")
        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "review"))

    def test_an_end_with_no_route_starts_over(self) -> None:
        store, project, task = self._start()
        self._run(store, project, {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: WRONG})
        blocked = self._blocked(store, task.id, "no_route")
        self.assertEqual(blocked.block.step, "review")
        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", None))
        self.assertEqual(resumed.step_visit_counts, {})

    def test_a_question_is_not_unblocked_without_its_events(self) -> None:
        store, project, task = self._start()
        self._run(store, project, {("developer", 1): lambda **_: ASKS})
        blocked = self._blocked(store, task.id, "question")
        self.assertEqual(blocked_kind(blocked, store), "question")
        with self.assertRaisesRegex(MutationError, "answer"):
            TaskMutations(store, via="cli").unblock_task(blocked)
        # The answer is taken by the record, too.
        Mutations(store, via="cli", actor="alice").answer_question(blocked, option=1)
        self.assertEqual(store.get_task(task.id).status, "in_progress")

    def test_a_gate_is_not_unblocked_without_its_events(self) -> None:
        store, project, task = self._start(merge_approval="human")
        approve = lambda **_: AgentExecutionResult(outcome="approve", detail="ok")  # noqa: E731
        self._run(store, project, {("developer", 1): self._develop, ("code_reviewer", 1): approve})
        blocked = self._blocked(store, task.id, "gate")
        self.assertEqual(blocked.block.step, "merge_approval")
        self.assertEqual(blocked_kind(blocked, store), "gate")
        with self.assertRaisesRegex(MutationError, "gate"):
            TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(blocked_kind_counts([blocked], store), {"gate": 1, "question": 0, "engine": 0})

    def test_an_agents_blocker_starts_over(self) -> None:
        store, project, task = self._start()
        blocker = AgentExecutionResult(
            outcome="done",
            detail="Stopped.",
            events=[AgentEventRecord(event_type="signal.blocker", payload={"message": "The spec is missing."})],
        )
        self._run(store, project, {("developer", 1): lambda **_: blocker})
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual((blocked.block.kind, blocked.block.step), ("agent_blocker", "develop"))
        self._forget_events(store, task.id)
        TaskMutations(store, via="cli").unblock_task(store.get_task(task.id))
        self.assertEqual(store.get_task(task.id).workflow_current_step, None)

    # ── Kinds the engine blocks with before or after a step ────────────────

    def test_a_project_limit_keeps_its_resume_point_without_its_events(self) -> None:
        store, project, task = self._start()
        blocked = self._block_at_step(
            store, project, task, "review", kind="project_limit", detail="Task cost $2.00 exceeds limit $1.00",
            event_type="gate.cost_exceeded", payload={"limit_usd": 1.0, "actual_usd": 2.0, "scope": "task"},
        )
        blocked = self._blocked(store, blocked.id, "project_limit")
        self.assertEqual(blocked.block.resume_at, "review")
        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "review"))
        self.assertEqual(resumed.workflow_carried_output, "What the step was given.")
        self.assertEqual(resumed.step_visit_counts, {})

    def test_no_model_left_keeps_its_resume_point_without_its_events(self) -> None:
        store, project, task = self._start()
        blocked = self._block_at_step(
            store, project, task, "review", detail="Review failed on its last model.",
            event_type="workflow.models_exhausted", payload={"step": "review"},
        )
        blocked = self._blocked(store, blocked.id, "models_exhausted")
        TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(store.get_task(task.id).workflow_current_step, "review")

    def test_a_limit_at_a_gate_step_is_the_engines(self) -> None:
        store, project, task = self._start(merge_approval="human")
        blocked = self._block_at_step(
            store, project, task, "merge_approval", detail="Step 'merge_approval' visited 6 times (limit: 5).",
            event_type="workflow.loop_limit", payload={"step": "merge_approval"},
        )
        blocked = self._blocked(store, blocked.id, "project_limit")
        self.assertEqual(blocked_kind(blocked, store), "engine")
        TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(store.get_task(task.id).workflow_current_step, "merge_approval")

    def test_another_block_at_a_gate_step_is_the_gates(self) -> None:
        store, project, task = self._start(merge_approval="human")
        blocked = self._block_at_step(
            store, project, task, "merge_approval", kind="resource_refused",
            detail="The resource 'db' is not there.", event_type="resource.refused", payload={"step": "merge_approval"},
        )
        self._blocked(store, blocked.id, "gate")

    def test_a_steps_cap_runs_it_once_more_without_its_events(self) -> None:
        store, project, task = self._start()
        workflow = self.workflows["development"]
        capped = dataclasses.replace(
            workflow,
            steps=[dataclasses.replace(s, max_visits=1) if s.id == "review" else s for s in workflow.steps],
        )
        fake = SimpleNamespace(workflows={"development": capped}, roles=self.roles)
        task = self._at_step(store, project, task, "review", step_visit_counts={"develop": 1, "review": 1})
        orchestrator = self._orchestrator(store, workflows={"development": capped})
        orchestrator.runner._block_at_step(
            task, "review", kind="step_cap", detail="Step 'review' reached its cap.",
            event_type="workflow.step_cap", payload={"step": "review", "reason": "Step 'review' reached its cap."},
        )
        blocked = self._blocked(store, task.id, "step_cap")
        with mock.patch("foreman.definitions.layers.project_definitions", return_value=fake), \
                mock.patch("foreman.mutations.tasks.project_definitions", return_value=fake):
            TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "review"))
        self.assertEqual(resumed.step_visit_counts["review"], 0)

    def test_an_unreadable_route_is_chosen_again_without_its_events(self) -> None:
        store, project, task = self._start()
        reason = "The route after step 'develop' could not be chosen: git failed"
        blocked = self._block_at_step(
            store, project, task, "develop", detail=reason, event_type="workflow.route_unreadable",
            payload={"step": "develop", "trigger": "completion:done", "reason": reason, "carried_output": "Done."},
            step_ran=True, route={"trigger": "completion:done", "carried_output": "Done."},
        )
        blocked = self._blocked(store, blocked.id, "route_unreadable")
        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "test"))

    def test_a_write_outside_the_scope_is_accepted_without_its_events(self) -> None:
        store, project, task = self._start()
        blocked = self._block_at_step(
            store, project, task, "develop", detail=VIOLATION["detail"],
            event_type="engine.write_scope_violation", payload=VIOLATION, start_checked=True,
            write_scope=VIOLATION,
        )
        blocked = self._blocked(store, blocked.id, "write_scope")
        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", None))
        accepted = self._unblocked_event(store, task.id).payload["accepted_write_scope"]
        self.assertEqual(accepted["paths"], ["secret.txt"])
        self.assertEqual(accepted["to_sha"], "b" * 40)

    def test_the_kinds_that_start_over(self) -> None:
        cases = {
            "branch": ("engine.branch_violation", {"clear_resume_point": True}),
            "plan_refused": ("engine.plan_refused", {"step_ran": True}),
            "asks_exceeded": ("workflow.asks_exceeded", {"step_ran": True}),
            "resource_refused": ("resource.refused", {}),
        }
        for kind, (event_type, extra) in cases.items():
            with self.subTest(kind=kind):
                store, project, task = self._start()
                blocked = self._block_at_step(
                    store, project, task, "review", kind=kind, detail=f"Blocked: {kind}.",
                    event_type=event_type, payload={"step": "review"}, **extra,
                )
                blocked = self._blocked(store, blocked.id, kind)
                self.assertEqual(blocked_kind(blocked, store), "engine")
                TaskMutations(store, via="cli").unblock_task(blocked)
                resumed = store.get_task(task.id)
                self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", None))

    def test_an_engine_error_starts_over_without_its_events(self) -> None:
        store, project, task = self._start()
        task = self._at_step(store, project, task, "review")
        orchestrator = self._orchestrator(store)
        orchestrator.leases.acquire(task, project)
        orchestrator.block_task_for_error(task.id, "The engine failed: boom")
        blocked = self._blocked(store, task.id, "engine_error")
        self.assertEqual(blocked.block.step, "review")
        TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(store.get_task(task.id).workflow_current_step, None)

    # ── Kinds a person's change blocks with ────────────────────────────────

    def test_a_persons_block_starts_over_without_its_events(self) -> None:
        store, project, task = self._start()
        blocked = Mutations(store, via="cli", actor="alice").block_task(store.get_task(task.id), "Wait for the spec.")
        blocked = self._blocked(store, blocked.id, "person")
        TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(store.get_task(task.id).status, "todo")

    def test_a_requested_block_is_a_persons(self) -> None:
        store, project, task = self._start()
        store.request_task_block(task.id, reason="Hold it.")
        self.assertEqual(store.get_task(task.id).requested_block, Block(kind="person"))
        store.apply_requested_block(task.id)
        blocked = self._blocked(store, task.id, "person")
        self.assertIsNone(blocked.requested_block)
        TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(store.get_task(task.id).status, "todo")

    def test_a_requested_block_does_not_hide_a_check_that_failed_meanwhile(self) -> None:
        """The step a Block waited for ended in a block of the engine's own (FOR-419)."""

        failed = {
            "leaked": Block(kind="branch", step="develop"),
            "scope": Block(kind="write_scope", step="develop", write_scope=write_scope_of(VIOLATION)),
            "unchecked": Block(kind="engine_error", step="develop", range_unchecked=True),
        }
        for name, block in {**failed, "error": Block(kind="engine_error", step="develop")}.items():
            with self.subTest(name):
                store, _, task = self._start()
                task = store.get_task(task.id)
                task.status, task.blocked_reason, task.block = "blocked", "The check failed.", block
                store.save_task(task)
                store.request_task_block(task.id, reason="Hold it.", by="olga")
                store.apply_requested_block(task.id)
                blocked = store.get_task(task.id)
                self.assertIsNone(blocked.block_requested)
                self.assertEqual(store.transitions(task.id)[-1].actor, "olga")
                if name in failed:
                    self.assertEqual(blocked.block, block)
                    self.assertEqual(blocked.blocked_reason, "The check failed. Hold it.")
                else:
                    self.assertEqual(blocked.block, Block(kind="person"))
                    self.assertEqual(blocked.blocked_reason, "Hold it.")

    def test_a_step_start_check_starts_over_and_accepts_what_it_found_without_its_events(self) -> None:
        store, project, task = self._start()
        task = store.get_task(task.id)
        task.status = "done"
        store.save_task(task)
        account = StartAccount(reason=VIOLATION["detail"], events=((VIOLATION_EVENT, dict(VIOLATION)),))
        with self.assertRaises(MutationError):
            raise TaskMutations(store, via="cli")._block_for_start(task, account, "develop", "reopened")
        blocked = self._blocked(store, task.id, "step_start")
        self.assertEqual(blocked.block.step, "develop")
        TaskMutations(store, via="cli").unblock_task(blocked)
        self.assertEqual(store.get_task(task.id).status, "todo")
        self.assertEqual(
            self._unblocked_event(store, task.id).payload["accepted_write_scope"]["paths"], ["secret.txt"]
        )

    # ── Blocks made before blocks were recorded ────────────────────────────

    def _blocked_before(self, store, project, task, step, reason, events=()) -> Task:
        """A task blocked as an engine of the version before left it: no record, its events."""

        task = store.get_task(task.id)
        task.status = "blocked"
        task.blocked_reason = reason
        move_task(task, step, made_by="step", outcome="test", again=True)
        task.workflow_carried_output = "What the step was given."
        task.step_visit_counts = {"develop": 1, step or "develop": 1}
        task.block = None
        store.save_task(task)
        if events:
            run = Run(
                id=f"run-{task.id}-block",
                project_id=project.id,
                task_id=task.id,
                role_id="_builtin:orchestrator",
                agent_backend="system",
                workflow_step=step or "orchestrator",
                status="completed",
                outcome="blocked",
                outcome_detail=reason,
                created_at=utc_now_text(),
                completed_at=utc_now_text(),
            )
            store.save_run(run)
            for number, (event_type, payload) in enumerate(events):
                store.save_event(Event(id=f"event-{task.id}-{number}", run_id=run.id, task_id=task.id,
                                       project_id=project.id, event_type=event_type, payload=dict(payload)))
        with store._connection:
            store._connection.execute("UPDATE tasks SET block_json = NULL WHERE id = %s", (task.id,))
        unrecorded = store.get_task(task.id)
        self.assertIsNone(unrecorded.block)
        return unrecorded

    def test_a_task_blocked_before_is_classified_once_by_the_old_rules(self) -> None:
        cases = [
            ("merge_approval", "Awaiting human approval", (), "gate", "merge_approval"),
            ("develop", "Waiting for an answer to a question", (), "question", "develop"),
            ("review", "Task cost $2.00 exceeds limit $1.00",
             (("gate.cost_exceeded", {"scope": "task"}),), "project_limit", "review"),
            ("review", "Review failed on its last model.",
             (("workflow.models_exhausted", {"step": "review"}),), "models_exhausted", "review"),
            ("review", "Run exceeded time limit.",
             (("workflow.step_timed_out", {"step": "review", "reason": "Run exceeded time limit."}),),
             "step_timed_out", "review"),
            ("review", "The worker was lost.",
             (("workflow.step_lost", {"step": "review", "reason": "The worker was lost."}),), "step_lost", "review"),
            ("develop", "The route after step 'develop' could not be chosen: git failed",
             (("workflow.route_unreadable", {"step": "develop", "trigger": "completion:done",
                                             "reason": "The route after step 'develop' could not be chosen",
                                             "carried_output": "Done."}),), "route_unreadable", None),
            (None, VIOLATION["detail"], ((VIOLATION_EVENT, VIOLATION),), "write_scope", None),
            (None, "Blocked by a person.", (), "unrecorded", None),
        ]
        for step, reason, events, kind, resume_at in cases:
            with self.subTest(kind=kind):
                store, project, task = self._start(merge_approval="human")
                unrecorded = self._blocked_before(store, project, task, step, reason, events)
                block = block_of(store, unrecorded)
                self.assertEqual((block.kind, block.resume_at), (kind, resume_at))
                self.assertIsNotNone(block.classified_from)
                # Written once: read again with its events gone, it is the same.
                self._forget_events(store, task.id)
                stored = store.get_task(task.id)
                self.assertEqual(stored.block, block)
                self.assertEqual(stored.block.classified_from, block.classified_from)

    def test_an_unblock_of_a_task_blocked_before_does_what_it_did(self) -> None:
        store, project, task = self._start()
        unrecorded = self._blocked_before(
            store, project, task, "review", "Run exceeded time limit.",
            (("workflow.step_timed_out", {"step": "review", "reason": "Run exceeded time limit."}),),
        )
        TaskMutations(store, via="cli").unblock_task(unrecorded)
        self.assertEqual(store.get_task(task.id).workflow_current_step, "review")

    def test_an_engine_of_the_version_before_leaves_no_stale_record(self) -> None:
        store, project, task = self._start()
        Mutations(store, via="cli", actor="alice").block_task(store.get_task(task.id), "Hold.")
        self.assertEqual(store.get_task(task.id).block.kind, "person")
        # The version before unblocks and blocks again writing neither column.
        with store._connection:
            store._connection.execute("UPDATE tasks SET status = 'todo', blocked_reason = NULL WHERE id = %s", (task.id,))
        self.assertIsNone(store.get_task(task.id).block)
        with store._connection:
            store._connection.execute(
                "UPDATE tasks SET status = 'blocked', blocked_reason = 'Awaiting human approval', "
                "workflow_current_step = 'merge_approval' WHERE id = %s",
                (task.id,),
            )
        self.assertIsNone(store.get_task(task.id).block)
        self.assertEqual(block_of(store, store.get_task(task.id)).kind, "gate")

    # ── The record itself ──────────────────────────────────────────────────

    def test_the_kind_is_from_a_closed_list(self) -> None:
        with self.assertRaises(BlockError):
            Block(kind="something")
        store, project, task = self._start()
        with self.assertRaises(Exception):
            with store._connection:
                store._connection.execute(
                    "UPDATE tasks SET status = 'blocked', block_json = %s WHERE id = %s",
                    (json.dumps({"kind": "something"}), task.id),
                )
        for kind in BLOCK_KINDS:
            self.assertEqual(Block.from_mapping(Block(kind=kind, step="s").as_dict()).kind, kind)

    def test_the_api_and_the_command_line_carry_the_record(self) -> None:
        from foreman.services import Services

        store, project, task = self._start()
        Mutations(store, via="cli", actor="alice").block_task(store.get_task(task.id), "Hold.")
        shown = Services(store).tasks.get_task(task.id)
        history = Services(store).reports.history(task.id)
        self.assertEqual(history["task"]["blocked_kind"], "engine")
        self.assertEqual(history["task"]["block"]["kind"], "person")
        self.assertEqual(shown["block"]["kind"], "person")
        self.assertEqual(shown["blocked_kind"], "engine")


# ── Nothing reads a reason's words or events to learn a block's kind ─────────

#: The one module that may: it classifies, once, a block made before blocks were recorded.
LEGACY = REPO / "foreman" / "history" / "legacy_blocks.py"

#: What learned a block's kind from events or words before; gone now.
REMOVED = {
    "capped_step_block",
    "unreadable_route_block",
    "limit_block",
    "timed_out_step_block",
    "_write_scope_block",
    "LIMIT_BLOCK_EVENTS",
}


def _sources():
    for path in sorted((REPO / "foreman").rglob("*.py")):
        if path != LEGACY:
            yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _names_blocked_reason(node: ast.AST) -> bool:
    return any(
        (isinstance(n, ast.Attribute) and n.attr == "blocked_reason")
        or (isinstance(n, ast.Name) and n.id in ("QUESTION_BLOCKED_REASON", "HUMAN_GATE_BLOCKED_REASON", "UNCHECKED_WORDS"))
        for n in ast.walk(node)
    )


def test_no_code_compares_a_blocks_reason_to_learn_its_kind() -> None:
    found = []
    for path, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare) and any(
                not isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops
            ):
                sides = [node.left, *node.comparators]
                if any(_names_blocked_reason(side) for side in sides):
                    found.append(f"{path.relative_to(REPO)}:{node.lineno}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("startswith", "endswith", "find", "index", "count")
                and _names_blocked_reason(node.func.value)
            ):
                found.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert found == [], f"a block's reason compared with text: {found}"


def test_what_read_events_to_learn_a_block_is_gone_and_the_old_rules_are_read_once() -> None:
    found = []
    importers = []
    for path, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, (ast.Name, ast.Attribute)):
                name = node.id if isinstance(node, ast.Name) else node.attr
                if name in REMOVED:
                    found.append(f"{path.relative_to(REPO)}:{node.lineno} {name}")
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("legacy_blocks"):
                importers.append(str(path.relative_to(REPO)))
            if isinstance(node, ast.FunctionDef) and node.name in REMOVED:
                found.append(f"{path.relative_to(REPO)}:{node.lineno} def {node.name}")
    assert found == []
    # Only the reader of a block's record asks the old rules, for a task without one.
    assert importers == ["foreman/history/blocks.py"]


def test_the_blocked_kinds_the_api_names_are_unchanged() -> None:
    from foreman.definitions.gate_steps import BLOCKED_KINDS

    assert BLOCKED_KINDS == ("gate", "question", "engine")
    for kind in BLOCK_KINDS:
        shown = Block(kind=kind).shown_kind
        assert shown == (kind if kind in ("gate", "question") else "engine")


class TheMigrationLeavesBlocksToTheirFirstReadTests(OrchestratorTestCase):
    """A task blocked at schema 63 is classified once, by the old rules, after migration 64."""

    def test_a_task_blocked_before_the_migration_is_classified_once(self) -> None:
        import tempfile

        from foreman.store.base import _LEDGER_DDL
        from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = ForemanStore(self.new_database(migrated=False))
        self.addCleanup(store.close)
        store._connection.executescript(_LEDGER_DDL)
        store.migrate([m for m in POSTGRES_MIGRATIONS if m[0] < 64])
        self.assertEqual(store.schema_version(), 63)
        now = utc_now_text()
        with store._connection:
            store._connection.execute(
                "INSERT INTO projects (id, name, repo_path, methodology, workflow_id, default_branch, "
                "autonomy_level, settings_json, created_at, updated_at) VALUES "
                "('proj', 'Old', %s, 'development', 'development', 'main', 'supervised', '{}', %s, %s)",
                (temp.name, now, now),
            )
            store._connection.execute(
                "INSERT INTO sprints (id, project_id, title, status, created_at) "
                "VALUES ('s', 'proj', 'Sprint', 'active', %s)",
                (now,),
            )
            for task_id, step, reason in (
                ("waits", "merge_approval", "Awaiting human approval"),
                ("asked", "develop", "Waiting for an answer to a question"),
                ("held", None, "Hold it."),
            ):
                store._connection.execute(
                    "INSERT INTO tasks (id, sprint_id, project_id, title, status, blocked_reason, "
                    "workflow_current_step, created_at) VALUES (%s, 's', 'proj', %s, 'blocked', %s, %s, %s)",
                    (task_id, task_id, reason, step, now),
                )
        # 64 and every migration after it.
        self.assertEqual(store.migrate()[0], 64)
        kinds = {}
        for task_id in ("waits", "asked", "held"):
            task = store.get_task(task_id)
            self.assertIsNone(task.block, "the migration writes no record")
            kinds[task_id] = blocked_kind(task, store)
            self.assertIsNotNone(store.get_task(task_id).block, "the first read writes it")
        self.assertEqual(kinds, {"waits": "gate", "asked": "question", "held": "engine"})
        self.assertEqual(store.get_task("held").block.kind, "unrecorded")

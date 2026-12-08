"""A task that asked a question, or is blocked, gives its place back and still counts in what conflicts.

ADR-0053 decision 6, amending ADR-0051 decisions 2 and 3: with one place, a
question no longer stops tasks that are independent of it. The tasks that
depend on it or whose expected files overlap it wait, and the selector records
why, naming it. A task at a gate keeps its place. Once answered, the task takes
the next free place before any task not started. A block of the project's
scope holds the project's queue.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import httpx

from foreman.domain.transitions import move_task
from foreman.cli import main
from foreman.definitions.question import QUESTION_BLOCKED_REASON, read_question
from foreman.domain.blocks import Block, resuming
from foreman.domain.models import Event, Run, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.plan import PLAN_EVENT
from foreman.engine.results import AgentExecutionResult
from foreman.engine.step_resources import RESOURCE_REFUSED_EVENT
from foreman.mutations import Mutations, MutationError
from foreman.services import Services
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase
from sign_in_support import signed_in_dashboard_app

SHARED = "foreman/shared.py"

QUESTION = {
    "question": "Which store holds it?",
    "options": ["Postgres", "A file"],
    "recommendation": {"option": 1, "why": "It is the source of truth."},
}


class ByTask:
    """An agent executor that acts by task, and records the order the steps ran in."""

    def __init__(self, test: OrchestratorTestCase, asks: dict[str, dict] | None = None) -> None:
        self.test = test
        self.calls: list[tuple[str, str]] = []
        #: Task id -> the question its developer asks, once.
        self.asks = dict(asks or {})

    def execute(self, *, role, project, task, workflow_step, prompt, session_id, carried_output):
        del project, prompt, session_id, carried_output
        self.calls.append((task.id, role.id))
        if role.id == "developer":
            question = self.asks.pop(task.id, None)
            if question is not None:
                return AgentExecutionResult(
                    outcome="ask",
                    detail=question["question"],
                    session_id="session-1",
                    record={"kind": "question", "fields": question},
                )
            tree = self.test.work_dir(task, self.test.repo_path)
            self.test.write_text(tree / "ready.txt", "x\n")
            self.test.write_text(tree / f"{task.id}.txt", "x\n")
            self.test.commit_all(tree, f"feat: {task.id}")
            return AgentExecutionResult(outcome="done", detail="Done.", session_id="s")
        return AgentExecutionResult(outcome="approve", detail="ok")

    def tasks_started(self) -> list[str]:
        seen: list[str] = []
        for task_id, _ in self.calls:
            if task_id not in seen:
                seen.append(task_id)
        return seen


class WaitingTaskTests(OrchestratorTestCase):
    def _start(self):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, sprint, first = self.seed_project(store, repo_path=repo_path)
        project.settings["completion_guard_enabled"] = False
        store.save_project(project)
        self.repo_path = repo_path
        self.db_path = db_path
        return store, project, sprint, first

    def _task(self, store, sprint, name: str, *, priority: int, depends_on=()) -> Task:
        task = Task(
            id=f"task-{name}",
            sprint_id=sprint.id,
            project_id=sprint.project_id,
            title=f"Task {name}",
            status="todo",
            task_type="feature",
            priority=priority,
            order_index=priority,
            depends_on_task_ids=list(depends_on),
            created_at="2026-03-30T12:20:00Z",
        )
        store.save_task(task)
        return store.get_task(task.id)

    def _plan(self, store, task: Task, *paths: str) -> None:
        """An applied plan for ``task`` whose expected files are ``paths``."""

        run = Run(
            id=f"run-plan-{task.id}",
            task_id=task.id,
            project_id=task.project_id,
            role_id="planner",
            agent_backend="claude_code",
            model="m",
            status="completed",
            workflow_step="plan",
            record={"kind": "plan", "fields": {"expected_files": [{"path": p, "why": "w"} for p in paths]}},
            started_at="2026-03-30T12:16:00Z",
            completed_at="2026-03-30T12:16:00Z",
            created_at="2026-03-30T12:16:00Z",
        )
        store.save_run(run)
        store.save_event(
            Event(
                id=f"evt-plan-{task.id}",
                run_id=run.id,
                task_id=task.id,
                project_id=task.project_id,
                event_type=PLAN_EVENT,
                payload={"plan_run_id": run.id},
                timestamp="2026-03-30T12:16:00Z",
            )
        )

    def _block(self, store, task: Task, block: Block, *, step: str, reason: str) -> Task:
        task = store.get_task(task.id)
        task.status = "blocked"
        move_task(task, step, made_by="step", outcome="test", again=True)
        task.blocked_reason = reason
        task.block = block
        store.save_task(task)
        return store.get_task(task.id)

    def _orchestrator(self, store, executor) -> ForemanOrchestrator:
        return ForemanOrchestrator(
            store, roles=self.roles, workflows=self.workflows, agent_executor=executor
        )

    def _agent_runs(self, store, task: Task) -> list[Run]:
        return [run for run in store.list_runs(task_id=task.id) if run.role_id in ("developer", "code_reviewer")]

    # --- With one place, a waiting task holds only what conflicts with it -------------

    def _held_and_independent(self, block: Block, *, step: str, reason: str) -> None:
        store, project, sprint, a = self._start()
        self.assertEqual(project.settings.get("parallel_tasks", 1), 1)
        self._plan(store, a, SHARED)
        a = self._block(store, a, block, step=step, reason=reason)
        # C and D come before B in the sprint's order: only their conflict with
        # A keeps them back.
        c = self._task(store, sprint, "c", priority=30, depends_on=[a.id])
        d = self._task(store, sprint, "d", priority=20)
        self._plan(store, d, SHARED, "docs/d.md")
        b = self._task(store, sprint, "b", priority=10)
        executor = ByTask(self)

        result = self._orchestrator(store, executor).run_project(project.id)

        # B, independent of A, ran to its end; C and D did not start.
        self.assertEqual(executor.tasks_started(), [b.id])
        self.assertEqual(store.get_task(b.id).status, "done")
        for held in (c, d):
            self.assertEqual(store.get_task(held.id).status, "todo")
            self.assertEqual(self._agent_runs(store, held), [])
        self.assertEqual(store.get_task(a.id).status, "blocked")

        # The selector recorded why, naming A.
        waits = store.start_waits(project.id)
        self.assertEqual((waits[c.id].reason, waits[c.id].waits_for), ("depends_on", (a.id,)))
        self.assertEqual(
            (waits[d.id].reason, waits[d.id].waits_for, waits[d.id].paths),
            ("overlaps", (a.id,), (SHARED,)),
        )
        self.assertNotIn(b.id, waits)
        self.assertIsNotNone(waits[c.id].since)

        # The board says it, with the recorded reason.
        a_key = store.get_task(a.id).task_key or a.id
        board = Services(store).reports.board(project.id)
        cards = {card["id"]: card for card in board["tasks"]}
        self.assertEqual(cards[c.id]["start_wait"]["waits_for"], [a_key])
        self.assertEqual(cards[d.id]["start_wait"]["reason"], "overlaps")
        self.assertIsNone(cards[b.id]["start_wait"])
        return store, project, result, a_key

    def test_a_question_holds_what_depends_on_it_and_overlaps_it_and_nothing_else(self) -> None:
        store, project, result, a_key = self._held_and_independent(
            Block(kind="question", step="develop", resume_at="develop"),
            step="develop",
            reason=QUESTION_BLOCKED_REASON,
        )
        self.assertEqual(result.stop_reason, "waiting_for_decision")
        self.assertIn(a_key, result.detail)

    def test_a_task_blocked_by_a_failure_counts_in_what_conflicts_in_the_same_way(self) -> None:
        self._held_and_independent(
            resuming("step_cap", "develop"), step="develop", reason="Step 'develop' reached its cap."
        )

    def test_foreman_board_says_why_each_waiting_task_waits(self) -> None:
        store, project, _, a_key = self._held_and_independent(
            Block(kind="question", step="develop", resume_at="develop"),
            step="develop",
            reason=QUESTION_BLOCKED_REASON,
        )
        out = self._board_text(project.id)
        line_c = next(line for line in out.splitlines() if "task-c" in line)
        line_d = next(line for line in out.splitlines() if "task-d" in line)
        self.assertIn(f"waits=depends on {a_key}", line_c)
        self.assertIn(f"waits=its expected files overlap those of {a_key} ({SHARED})", line_d)
        line_a = next(line for line in out.splitlines() if line.startswith("- task-1 "))
        self.assertIn("blocked_kind=question", line_a)
        self.assertNotIn("scope=", line_a)
        Mutations(store, via="cli", actor="mario").set_block_scope(store.get_task("task-1"), "project")
        out = self._board_text(project.id)
        line_a = next(line for line in out.splitlines() if line.startswith("- task-1 "))
        self.assertIn("scope=project", line_a)

    def _board_text(self, project_id: str) -> str:
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["board", project_id, "--db", str(self.db_path)]), 0)
        return buffer.getvalue()

    # --- A task at a gate keeps its place ------------------------------------------------

    def test_a_task_at_a_gate_still_holds_its_place(self) -> None:
        store, project, sprint, a = self._start()
        a = self._block(
            store,
            a,
            Block(kind="gate", step="merge_approval", resume_at="merge_approval"),
            step="merge_approval",
            reason="Awaiting human approval",
        )
        b = self._task(store, sprint, "b", priority=10)
        executor = ByTask(self)
        orchestrator = self._orchestrator(store, executor)

        result = orchestrator.run_project(project.id)

        # With one place, B does not start beside A at its gate.
        self.assertEqual(result.stop_reason, "waiting_for_decision")
        self.assertEqual(executor.calls, [])
        self.assertEqual(store.get_task(b.id).status, "todo")
        wait = store.start_waits(project.id)[b.id]
        self.assertEqual((wait.reason, wait.waits_for), ("places_taken", (a.id,)))
        # With places, a gate holds one of them.
        choice = orchestrator.selector.select_for_places(project, places=1, at_gate=[a.id])
        self.assertEqual((choice.start, [t.id for t in choice.holding]), ((), [a.id]))
        choice = orchestrator.selector.select_for_places(project, places=2, at_gate=[a.id])
        self.assertEqual([t.id for t in choice.start], [b.id])

    # --- Once answered, the task comes first ------------------------------------------

    def test_after_the_answer_the_task_takes_the_next_place_before_tasks_not_started(self) -> None:
        store, project, sprint, a = self._start()
        executor = ByTask(self, asks={a.id: QUESTION})
        self._orchestrator(store, executor).run_project(project.id)
        self.assertEqual(store.get_task(a.id).status, "blocked")
        self.assertEqual(store.get_task(a.id).block.scope, "task")
        # Two tasks not started, ahead of A in the sprint's order.
        b = self._task(store, sprint, "b", priority=30)
        e = self._task(store, sprint, "e", priority=20)
        Mutations(store, via="cli", actor="mario").answer_question(store.get_task(a.id), option=1)

        # Each selector gives the answered task the next free place.
        orchestrator = self._orchestrator(store, executor)
        choice = orchestrator.selector.select_for_places(project, places=1)
        self.assertEqual([t.id for t in choice.start], [a.id])
        orchestrator.leases.release(store.get_task(a.id), project)
        executor.calls.clear()

        orchestrator.run_project(project.id)

        self.assertEqual(executor.tasks_started(), [a.id, b.id, e.id])
        self.assertEqual({store.get_task(t.id).status for t in (a, b, e)}, {"done"})

    # --- A block of the project's scope holds the queue ------------------------------

    def test_a_question_asked_with_the_projects_scope_lets_nothing_new_start(self) -> None:
        store, project, sprint, a = self._start()
        b = self._task(store, sprint, "b", priority=0)
        executor = ByTask(self, asks={a.id: {**QUESTION, "scope": "project"}})

        result = self._orchestrator(store, executor).run_project(project.id)

        blocked = store.get_task(a.id)
        self.assertEqual((blocked.block.kind, blocked.block.scope), ("question", "project"))
        self.assertEqual(blocked.block.scope_set_by, "agent:developer")
        self.assertIsNotNone(blocked.block.scope_set_at)
        self.assertEqual(executor.tasks_started(), [a.id])
        self.assertEqual(store.get_task(b.id).status, "todo")
        wait = store.start_waits(project.id)[b.id]
        self.assertEqual((wait.reason, wait.waits_for), ("queue_held", (a.id,)))
        self.assertEqual(result.stop_reason, "held")
        # With places too.
        choice = self._orchestrator(store, executor).selector.select_for_places(project, places=3)
        self.assertEqual(choice.start, ())

    def test_a_question_may_ask_for_the_projects_scope_and_the_roles_are_told(self) -> None:
        record = {"outcome": "ask", **QUESTION, "scope": "project"}
        fields, problem = read_question(f"```foreman-record\n{json.dumps(record)}\n```")
        self.assertIsNone(problem)
        self.assertEqual(fields["scope"], "project")
        fields, _ = read_question(f"```foreman-record\n{json.dumps({**record, 'scope': 'task'})}\n```")
        self.assertNotIn("scope", fields)
        _, problem = read_question(f"```foreman-record\n{json.dumps({**record, 'scope': 'all'})}\n```")
        self.assertIn("`scope`", problem)
        from foreman.definitions.roles import render_prompt

        for role_id in ("developer", "code_reviewer"):
            self.assertIn("`scope` (optional): `project`", render_prompt(self.roles[role_id], {}))

    def test_the_engine_gives_a_refused_resource_the_projects_scope(self) -> None:
        store, project, sprint, a = self._start()
        b = self._task(store, sprint, "b", priority=0)
        a = store.get_task(a.id)
        a.status = "in_progress"
        move_task(a, "develop", made_by="step", outcome="test", again=True)
        store.save_task(a)
        orchestrator = self._orchestrator(store, ByTask(self))
        orchestrator.runner._block_at_step(
            a,
            "develop",
            kind="resource_refused",
            detail="Step 'develop' needs db, which project-1 can no longer use.",
            event_type=RESOURCE_REFUSED_EVENT,
            payload={"step": "develop", "reason": "gone"},
        )
        block = store.get_task(a.id).block
        self.assertEqual((block.kind, block.scope, block.scope_set_by), ("resource_refused", "project", "foreman"))
        self.assertIsNone(orchestrator.selector.select_next_task(project))
        self.assertEqual(store.start_waits(project.id)[b.id].reason, "queue_held")

    def test_a_person_widens_and_narrows_a_block_from_the_command_line(self) -> None:
        store, project, sprint, a = self._start()
        a = self._block(
            store,
            a,
            Block(kind="question", step="develop", resume_at="develop"),
            step="develop",
            reason=QUESTION_BLOCKED_REASON,
        )
        b = self._task(store, sprint, "b", priority=0)

        self.assertEqual(main(["task", "scope", a.id, "project", "--db", str(self.db_path)]), 0)
        block = store.get_task(a.id).block
        self.assertEqual(block.scope, "project")
        self.assertTrue(block.scope_set_by)
        self.assertIsNotNone(block.scope_set_at)
        changed = [e for e in store.list_events(task_id=a.id) if e.event_type == "human.block_scope_changed"]
        self.assertEqual(len(changed), 1)
        self.assertEqual(
            (changed[0].payload["from_scope"], changed[0].payload["scope"], changed[0].payload["via"]),
            ("task", "project", "cli"),
        )
        orchestrator = self._orchestrator(store, ByTask(self))
        self.assertIsNone(orchestrator.selector.select_next_task(project))
        self.assertIn("scope project, set by", self._task_show(a.id))

        # Narrowed again, B may start.
        self.assertEqual(main(["task", "scope", a.id, "task", "--db", str(self.db_path)]), 0)
        self.assertEqual(store.get_task(a.id).block.scope, "task")
        self.assertEqual(orchestrator.selector.select_next_task(project).id, b.id)

        # A task that is not blocked has no block to scope; the same scope twice is refused.
        with self.assertRaises(MutationError):
            Mutations(store, via="cli").set_block_scope(store.get_task(b.id), "project")

    def _task_show(self, task_id: str) -> str:
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["task", "show", task_id, "--db", str(self.db_path)]), 0)
        return buffer.getvalue()

    def test_a_person_changes_the_scope_through_the_api(self) -> None:
        store, project, sprint, a = self._start()
        self._block(
            store,
            a,
            Block(kind="question", step="develop", resume_at="develop"),
            step="develop",
            reason=QUESTION_BLOCKED_REASON,
        )

        async def send(body: dict) -> httpx.Response:
            app = signed_in_dashboard_app(str(self.db_path))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(f"/api/tasks/{a.id}/block-scope", json=body)

        response = asyncio.run(send({"scope": "project"}))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["block"]["scope"], "project")
        self.assertTrue(response.json()["block"]["scope_set_by"])
        changed = [e for e in store.list_events(task_id=a.id) if e.event_type == "human.block_scope_changed"]
        self.assertEqual(changed[0].payload["via"], "dashboard")
        refused = asyncio.run(send({"scope": "everything"}))
        self.assertEqual(refused.status_code, 400, refused.text)

    def test_a_paused_project_scoped_block_lets_the_queue_go(self) -> None:
        store, project, sprint, a = self._start()
        held = Block(kind="question", step="develop", resume_at="develop")
        a = self._block(
            store,
            a,
            replace(held, scope="project", scope_set_by="mario", scope_set_at="2026-12-08T10:00:00Z"),
            step="develop",
            reason=QUESTION_BLOCKED_REASON,
        )
        b = self._task(store, sprint, "b", priority=0)
        orchestrator = self._orchestrator(store, ByTask(self))
        self.assertIsNone(orchestrator.selector.select_next_task(project))
        Mutations(store, via="cli", actor="mario").pause_task(store.get_task(a.id))
        self.assertEqual(orchestrator.selector.select_next_task(project).id, b.id)

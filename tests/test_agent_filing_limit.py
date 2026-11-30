"""A cap on what one task's agents file by signal, and no repeated filings (ADR-0045 section 4, FOR-83)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.mutations import MutationError, Mutations
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase
from test_finding_signals import finding_payload


def task_payload(title: str, **overrides: object) -> dict[str, object]:
    return {"title": title, "task_type": "fix", "description": "d", "criteria": "c", **overrides}


class FilingLimitTests(OrchestratorTestCase):
    def setUp(self) -> None:
        self.repo_path, self.db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project, _, self.task = self.seed_project(self.store, repo_path=self.repo_path)
        self.set_limit(3)
        self.git(self.repo_path, "branch", "feat/task-1")
        self.task.branch_name = "feat/task-1"
        self.store.save_task(self.task)
        self.task = self.store.get_task(self.task.id)

    def set_limit(self, limit: int | None) -> None:
        settings = dict(self.project.settings)
        if limit is None:
            settings.pop("max_filings_per_task", None)
        else:
            settings["max_filings_per_task"] = limit
        self.project = replace(self.project, settings=settings)
        self.store.save_project(self.project)

    def orchestrator(self, store: ForemanStore | None = None) -> ForemanOrchestrator:
        return ForemanOrchestrator(store or self.store, roles=self.roles, workflows=self.workflows)

    def run_for(self, orchestrator: ForemanOrchestrator, step: str = "develop", role_id: str = "developer"):
        task = orchestrator.store.get_task(self.task.id)
        return task, orchestrator.records.create_running_run(
            task, role_id=role_id, workflow_step=step, agent_backend="claude_code"
        )

    def send(self, orchestrator, run, task, kind: str, payload, role_id: str = "developer") -> None:
        orchestrator.signals.persist_agent_event(
            run, task, self.project, role_id, AgentEventRecord(f"signal.{kind}", payload=payload)
        )

    def rejected(self, store: ForemanStore | None = None) -> list:
        return [
            e for e in (store or self.store).list_events(task_id=self.task.id)
            if e.event_type == "signal.rejected"
        ]

    def titles(self) -> list[str]:
        return sorted(t.title for t in self.store.list_tasks(project_id=self.project.id) if t.id != self.task.id)

    # ── the limit ─────────────────────────────────────────────────────────

    def test_findings_and_tasks_count_together_and_the_step_carries_on(self) -> None:
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "finding", finding_payload(title="first defect"))
        self.send(orch, run, task, "task_created", task_payload("first follow-up"))
        self.send(orch, run, task, "finding", finding_payload(title="second defect"))
        self.assertEqual(self.rejected(), [])
        self.send(orch, run, task, "finding", finding_payload(title="third defect"))
        self.send(orch, run, task, "task_created", task_payload("second follow-up"))
        self.assertEqual(len(self.store.list_findings(self.project.id)), 2)
        self.assertEqual(self.titles(), ["first follow-up"])
        first, second = self.rejected()
        self.assertEqual(first.payload["signal"], "finding")
        self.assertEqual(second.payload["signal"], "task_created")
        for event in (first, second):
            self.assertIn("max_filings_per_task = 3", event.payload["reason"])
            self.assertIn(self.task.task_key, event.payload["reason"])
        # The step carries on: a signal after the refusals is applied as before.
        self.send(orch, run, task, "blocker", {"message": "stuck"})
        self.assertEqual(self.store.get_task(self.task.id).status, "blocked")

    def test_the_count_holds_across_a_retry_an_unblock_and_a_restart(self) -> None:
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "task_created", task_payload("one"))
        self.send(orch, run, task, "finding", finding_payload(title="two"))
        # A retry: a new run of the same step.
        task, retry = self.run_for(orch)
        self.send(orch, retry, task, "task_created", task_payload("three"))
        self.send(orch, retry, task, "task_created", task_payload("four"))
        self.assertEqual(len(self.rejected()), 1)
        # An unblock: the task was blocked, a person unblocks it, and a later step files again.
        task = self.store.get_task(self.task.id)
        task.status = "blocked"
        task.blocked_reason = "waiting"
        self.store.save_task(task)
        Mutations(self.store, via="cli", actor="person", role="human").unblock_task(
            self.store.get_task(self.task.id)
        )
        task, later = self.run_for(orch, step="review", role_id="code_reviewer")
        self.send(orch, later, task, "finding", finding_payload(title="five"), role_id="code_reviewer")
        self.assertEqual(len(self.rejected()), 2)
        # A worker restart: a new store on the same file, a new orchestrator, nothing in memory.
        self.store.close()
        fresh = ForemanStore(self.db_path)
        self.addCleanup(fresh.close)
        restarted = self.orchestrator(fresh)
        task, again = self.run_for(restarted)
        self.send(restarted, again, task, "task_created", task_payload("six"))
        self.assertEqual(len(self.rejected(fresh)), 3)
        self.assertEqual(self.titles_in(fresh), ["one", "three"])
        self.assertEqual([f.title for f in fresh.list_findings(self.project.id)], ["two"])

    def titles_in(self, store: ForemanStore) -> list[str]:
        return sorted(t.title for t in store.list_tasks(project_id=self.project.id) if t.id != self.task.id)

    def test_sightings_refused_filings_and_review_findings_do_not_count(self) -> None:
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "finding", finding_payload(title="the defect"))
        for _ in range(5):  # a sighting of the same defect, from other steps
            _, other = self.run_for(orch, step=f"review")
            self.send(orch, other, task, "finding", finding_payload(title="the defect"))
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 1)
        # A refused repeat of an open task, and a refused task of a limit, count for nothing.
        self.send(orch, run, task, "task_created", task_payload("Implement orchestrator loop"))
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 1)
        # A finding collected from a review has another source.
        Mutations(self.store, via="engine", actor="engine", role="engine").report_finding(
            self.project, title="small", severity="S3", source="review", found_task=task
        )
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 1)
        self.send(orch, run, task, "task_created", task_payload("a"))
        self.send(orch, run, task, "task_created", task_payload("b"))
        self.send(orch, run, task, "task_created", task_payload("c"))  # refused: the limit
        self.send(orch, run, task, "task_created", task_payload("d"))  # refused
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 3)

    def test_events_pruned_and_a_filed_task_deleted_do_not_lower_the_count(self) -> None:
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "task_created", task_payload("one"))
        self.send(orch, run, task, "task_created", task_payload("two"))
        self.send(orch, run, task, "finding", finding_payload(title="three"))
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 3)
        # Retention prunes every old event it may; a filed task is deleted.
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        self.store.prune_old_events(project_id=self.project.id, older_than=future)
        self.assertEqual([e for e in self.store.list_events(task_id=self.task.id) if e.event_type.startswith("engine.task_created")], [])
        filed = next(t for t in self.store.list_tasks(project_id=self.project.id) if t.title == "one")
        self.store.delete_task(filed.id)
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 3)
        self.send(orch, run, task, "task_created", task_payload("four"))
        self.assertEqual(self.titles(), ["two"])
        self.assertEqual(len(self.rejected()), 1)

    def test_a_deleted_filer_whose_id_is_used_again_hands_its_count_to_nobody(self) -> None:
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        for title in ("one", "two", "three"):
            self.send(orch, run, task, "task_created", task_payload(title))
        old_key = task.task_key
        self.store.delete_task(self.task.id)
        # A new task with the same title (so the same id) gets another key and a fresh count.
        again = self.store.save_task(replace(task, id=self.task.id, task_key="", status="in_progress"))
        self.assertNotEqual(again.task_key, old_key)
        self.assertEqual(self.store.agent_filings_count(self.project.id, again.task_key), 0)
        self.assertEqual(self.store.agent_filings_count(self.project.id, old_key), 3)

    # ── refused once, applied once ────────────────────────────────────────

    def test_a_refused_signal_is_recorded_once_when_replayed_and_a_filed_one_files_once(self) -> None:
        self.set_limit(1)
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "task_created", task_payload("only one"))
        self.send(orch, run, task, "task_created", task_payload("only one"))  # a replay
        self.assertEqual(self.titles(), ["only one"])
        self.assertEqual(self.rejected(), [])
        for _ in range(2):  # the same refused signal, replayed in a retried step
            task, retry = self.run_for(orch)
            self.send(orch, retry, task, "task_created", task_payload("too many"))
            self.send(orch, retry, task, "finding", finding_payload(title="too many"))
        self.assertEqual([e.payload["signal"] for e in self.rejected()], ["task_created", "finding"])
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 1)

    # ── repeats ───────────────────────────────────────────────────────────

    def test_a_task_that_repeats_an_open_planned_or_declined_task_is_refused_naming_it(self) -> None:
        self.set_limit(50)
        mutations = Mutations(self.store, via="cli", actor="person", role="human")
        filed = {}
        for status in ("triage", "todo", "in_progress", "blocked", "declined"):
            task = mutations.file_task(self.project, title=f"Work for {status}").task
            task.status = status
            self.store.save_task(task)
            filed[status] = task
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        for status, existing in filed.items():
            with self.subTest(status):
                before = len(self.rejected())
                title = f"  WORK for {status}!! "  # case, spacing and punctuation evened out
                self.send(orch, run, task, "task_created", task_payload(title))
                rejected = self.rejected()
                self.assertEqual(len(rejected), before + 1)
                self.assertIn(existing.task_key, rejected[-1].payload["reason"])
                self.assertIn("repeats", rejected[-1].payload["reason"])
        self.assertEqual(self.store.agent_filings_count(self.project.id, task.task_key), 0)

    def test_a_task_that_repeats_a_done_or_cancelled_task_is_filed(self) -> None:
        mutations = Mutations(self.store, via="cli", actor="person", role="human")
        for status in ("done", "cancelled"):
            task = mutations.file_task(self.project, title=f"Over and {status}").task
            task.status = status
            self.store.save_task(task)
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "task_created", task_payload("over and DONE"))
        self.send(orch, run, task, "task_created", task_payload("Over and cancelled."))
        self.assertEqual(self.rejected(), [])
        self.assertEqual(sum(1 for t in self.titles() if t.lower().startswith("over and")), 4)

    def test_a_deleted_task_whose_title_is_used_again_does_not_block_the_title(self) -> None:
        mutations = Mutations(self.store, via="cli", actor="person", role="human")
        old = mutations.file_task(self.project, title="Reused title").task
        self.store.delete_task(old.id)
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "task_created", task_payload("Reused title"))
        self.assertEqual(self.rejected(), [])
        (new,) = [t for t in self.store.list_tasks(project_id=self.project.id) if t.title == "Reused title"]
        self.assertNotEqual(new.task_key, old.task_key)
        self.assertEqual(self.store.agent_task_filing(self.project.id, next(iter(self.filing_digests()))), new.task_key)

    def filing_digests(self) -> list[str]:
        return [r[0] for r in self.store._connection.execute("SELECT digest FROM agent_task_filings")]

    # ── who is not limited ────────────────────────────────────────────────

    def test_a_persons_and_the_intake_apis_filings_are_not_limited(self) -> None:
        self.set_limit(0)
        person = Mutations(self.store, via="cli", actor="person", role="human")
        person.file_task(self.project, title="By a person one")
        person.report_finding(self.project, title="By a person", severity="S3")
        api = Mutations(self.store, via="api", actor="token", role="api")
        for index in range(3):
            api.file_task(self.project, title=f"By the API {index}")
        self.assertEqual(len(self.titles()), 4)
        self.assertEqual(self.store.agent_filings_count(self.project.id, self.task.task_key), 0)
        # ... while an agent of this task, at a limit of 0, files nothing.
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        self.send(orch, run, task, "task_created", task_payload("By an agent"))
        self.assertEqual(len(self.rejected()), 1)

    def test_an_unusable_settings_blob_does_not_lift_the_limit(self) -> None:
        self.project = replace(self.project, settings={**self.project.settings, "task_selection_mode": "nonsense"})
        self.store.save_project(self.project)
        orch = self.orchestrator()
        task, run = self.run_for(orch)
        for index in range(11):
            self.send(orch, run, task, "task_created", task_payload(f"follow-up {index}"))
        self.assertEqual(len(self.titles()), 10)
        self.assertEqual(len(self.rejected()), 1)


class FilingLimitSettingTests(OrchestratorTestCase):
    def test_default_and_validation(self) -> None:
        self.assertEqual(ProjectSettings.from_raw({}).max_filings_per_task, 10)
        self.assertEqual(ProjectSettings.from_raw({"max_filings_per_task": 0}).max_filings_per_task, 0)
        self.assertEqual(ProjectSettings.from_raw({"max_filings_per_task": 4.0}).max_filings_per_task, 4)
        for bad in (-1, 1001, 2.5, "3", True, [3]):
            with self.subTest(bad):
                with self.assertRaises(SettingsError):
                    ProjectSettings.from_raw({"max_filings_per_task": bad})

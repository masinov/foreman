"""Opt-in live workflow. See docs/guide/workers.md before running."""

import os
import threading

from engine_support import OrchestratorTestCase
from test_worker_checkouts import _Through
from test_workers import _call_through, _enrolled

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.services.definition_forms import (
    describe_project_definitions,
    save_from_dashboard,
)
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.repo.git import run_git
from foreman.store import ForemanStore
from foreman.worker import Worker
from foreman.worker.checkouts import Checkouts


class LiveCodexWorkflow(OrchestratorTestCase):
    def test_codex_develops_and_reviews_on_a_worker(self) -> None:
        model = os.environ.get("FOREMAN_LIVE_CODEX_MODEL")
        if not model:
            self.skipTest("Set FOREMAN_LIVE_CODEX_MODEL to spend real model quota.")
        repo, database = self.create_workspace()
        self.initialize_repo(repo)
        with ForemanStore(database) as store:
            store.initialize()
            project, _, task = self.seed_project(
                store,
                repo_path=repo,
                task_title="Add the readiness marker",
                acceptance_criteria="Commit only ready.txt containing the single line ready. "
                "Check it with the project's test command.",
                test_command='test "$(cat ready.txt)" = ready',
            )
            project.settings.update(
                default_model="claude-sonnet-5-5",
                steps_run_on="worker",
                max_step_visits=2,
            )
            store.save_project(project)
            self.assertEqual(
                main(
                    [
                        "role",
                        "use",
                        project.id,
                        "developer",
                        "--backend",
                        "codex",
                        "--model",
                        model,
                        "--db",
                        str(database),
                    ]
                ),
                0,
            )
            definitions = describe_project_definitions(store, project.id)
            reviewer = next(
                r for r in definitions["roles"] if r["id"] == "code_reviewer"
            )
            fields = dict(
                reviewer, backend="codex", models=[model], accept_open_reads=True
            )
            save_from_dashboard(
                store,
                project.id,
                "role",
                "code_reviewer",
                {"fields": fields},
                changed_by="test",
            )
            _, credential = _enrolled(store)
            app = create_dashboard_app(str(database))
            worker = Worker(
                "https://testserver",
                credential,
                checkouts=Checkouts(repo.parent / "worker", _Through(app)),
                call=_call_through(app),
                poll_seconds=0.2,
                flush_seconds=0.1,
            )
            stop = threading.Event()
            thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
            thread.start()
            try:
                result = ForemanOrchestrator(store).run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            self.assertEqual(result.stop_reason, "sprint_resolved")
            self.assertEqual(store.get_task(task.id).status, "done")
            runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.agent_backend == "codex"
            ]
            self.assertEqual({r.workflow_step for r in runs}, {"develop", "review"})
            for run in runs:
                self.assertEqual(run.model, model)
                self.assertTrue(run.session_id)
                self.assertGreater(run.token_count, 0)
            events = store.list_events(task_id=task.id)
            self.assertGreaterEqual(
                sum(e.event_type == "agent.worker_acquired" for e in events), 2
            )
            self.assertEqual(run_git(repo, "show", "main:ready.txt").stdout, "ready")

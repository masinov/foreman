"""Opt-in live workflow on agy (the Antigravity CLI). See docs/guide/agy.md before running."""

import os
import re
import threading

from engine_support import OrchestratorTestCase
from test_worker_checkouts import _Through
from test_workers import _call_through, _enrolled

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.data import ROLES_DIR
from foreman.services.definition_forms import save_from_dashboard
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.repo.git import run_git
from foreman.store import ForemanStore
from foreman.worker import Worker
from foreman.worker.checkouts import Checkouts


def _reviewer_on_agy(model: str) -> str:
    """The shipped code reviewer on agy: in the task's checkout, changing nothing.

    agy cannot be kept to Foreman's sandbox, so the reviewer runs where the
    developer did, with no write to the branch and every edit tool refused.
    """

    text = (ROLES_DIR / "code_reviewer.toml").read_text(encoding="utf-8")
    text = re.sub(r'(?m)^backend = .*$', 'backend = "agy"', text, count=1)
    text = re.sub(r'(?m)^model = .*$', f'model = "{model}"', text, count=1)
    text = re.sub(r'(?m)^run_scope = .*$', 'run_scope = "branch"', text, count=1)
    text = re.sub(r'(?m)^allowed = \[(.*"Bash")\]$', lambda m: f'allowed = [{m.group(1)}, "WebSearch"]', text, count=1)
    return text


class LiveAgyWorkflow(OrchestratorTestCase):
    def test_agy_develops_and_reviews_on_a_worker(self) -> None:
        model = os.environ.get("FOREMAN_LIVE_AGY_MODEL")
        if not model:
            self.skipTest("Set FOREMAN_LIVE_AGY_MODEL to spend real model quota.")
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
                main(["role", "use", project.id, "developer", "--backend", "agy", "--model", model, "--db", str(database)]),
                0,
            )
            save_from_dashboard(
                store, project.id, "role", "code_reviewer", {"text": _reviewer_on_agy(model)}, changed_by="test"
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

            if result.stop_reason != "sprint_resolved":
                said = [
                    f"{e.event_type}: {str(e.payload)[:600]}"
                    for e in store.list_events(task_id=task.id)
                    if e.event_type.startswith(("agent.error", "agent.raw", "engine.", "workflow.", "task."))
                ]
                self.fail(f"{result.stop_reason}: {store.get_task(task.id).blocked_reason}\n" + "\n".join(said[-25:]))
            self.assertEqual(store.get_task(task.id).status, "done")
            runs = [r for r in store.list_runs(task_id=task.id) if r.agent_backend == "agy"]
            self.assertEqual({r.workflow_step for r in runs}, {"develop", "review"})
            for run in runs:
                self.assertEqual(run.model, model)
                self.assertTrue(run.session_id)
                self.assertGreater(run.token_count, 0)
            self.assertEqual(run_git(repo, "show", "main:ready.txt").stdout, "ready")

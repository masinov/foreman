"""A sprint's check runs where the project's tests or steps run: on a worker, recorded as the sprint's (FOR-309)."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.definitions.layers import save_workflow
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.definitions.workflows import WorkflowLoadError, default_workflows_dir, load_workflow_text, load_workflows
from foreman.domain.models import Project, Run, Sprint, Task, utc_now_text
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import MutationError, Mutations, resources as resource_mutations, workers as worker_mutations
from foreman.repo.git import head_sha, run_git
from foreman.repo.worktrees import WorktreeManager
from foreman.runner import wire
from foreman.runner.command import CommandRunner
from foreman.runner.worker_steps import WorkerStepRunner
from foreman.services import Services
from foreman.services.resources import list_resources as list_resources_service
from foreman.store import ForemanStore
from foreman.worker import Worker
from foreman.worker.checkouts import Checkouts, StepKey

from test_worker_checkouts import _Through
from test_workers import BASE, _call_through, _enrolled


def _git(path: Path, *args: str) -> str:
    return run_git(path, *args).stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for args in (
        ("init", "-q"),
        ("checkout", "-q", "-b", "main"),
        ("config", "user.email", "t@example.com"),
        ("config", "user.name", "T"),
        ("config", "core.autocrlf", "false"),
    ):
        _git(repo, *args)
    (repo / "README.md").write_text("# repo\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")


def _commit(repo: Path, name: str, text: str, message: str) -> str:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _sprint_workflow_toml(workflow_id: str, body: str) -> str:
    return (
        f'[workflow]\nid = "{workflow_id}"\nname = "{workflow_id}"\nmethodology = "sprint"\n\n'
        + body.strip()
        + "\n"
    )


def _seed(
    database: str,
    repo: Path,
    *,
    settings: dict,
    workflow_toml: str | None = None,
    task_count: int = 1,
) -> tuple[Project, Sprint, list[Task]]:
    with ForemanStore(database) as store:
        store.initialize()
        project = Project(
            id="p",
            name="P",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings=dict(settings),
        )
        store.save_project(project)
        if workflow_toml is not None:
            save_workflow(store, project.id, workflow_toml, changed_by="olga")
        sprint = Sprint(id="s", project_id="p", title="Sprint s", status="planned")
        store.save_sprint(sprint)
        tasks = []
        for idx in range(1, task_count + 1):
            task = Task(
                id=f"t{idx}",
                sprint_id="s",
                project_id="p",
                title=f"Task {idx}",
                status="todo",
                task_key=f"P-{idx}",
            )
            store.save_task(task)
            tasks.append(task)
        Mutations(store, via="cli", actor="olga").transition_sprint(store.get_sprint("s"), "active")
        return store.get_project("p"), store.get_sprint("s"), tasks


def _orchestrator(store: ForemanStore, repo: Path, *, fixes: bool = True) -> ForemanOrchestrator:
    roles = load_roles(default_roles_dir())
    workflows = load_workflows(default_workflows_dir(), available_role_ids=set(roles))
    # Include any project-saved workflows so custom sprint workflows resolve cleanly.
    from foreman.definitions.layers import project_definitions

    defs = project_definitions(store, "p")
    orch = ForemanOrchestrator(store, roles=defs.roles or roles, workflows=defs.workflows or workflows)
    orch._merged_commits = {}  # type: ignore[attr-defined]
    orch._ran_tasks = []  # type: ignore[attr-defined]

    def run_task(project, task):
        before = _git(repo, "rev-parse", "HEAD")
        (repo / f"{task.id}.txt").write_text(task.title, encoding="utf-8")
        if fixes and task.task_type == "fix":
            (repo / "ok").write_text("fixed\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"merge {task.task_key}")
        sha = _git(repo, "rev-parse", "HEAD")
        run = orch.records.create_system_run(task, workflow_step="merge", outcome="success", detail="")
        orch.records.emit_event(run, "engine.merge", {"sha": sha, "target_before": before})
        orch._merged_commits[task.task_key] = sha  # type: ignore[attr-defined]
        task.status = "done"
        store.save_task(task)
        orch._ran_tasks.append(task.id)  # type: ignore[attr-defined]
        return task

    orch.run_task = run_task  # type: ignore[method-assign]
    return orch


def _start_real_worker(
    database: str,
    credential: str,
    worker_root: Path,
    *,
    runners=None,
    poll_seconds: float = 0.15,
    flush_seconds: float = 0.05,
):
    app = create_dashboard_app(database)
    transport = _Through(app)
    checkouts = Checkouts(worker_root, transport)
    stop = threading.Event()
    worker = Worker(
        "https://testserver",
        credential,
        runners=runners if runners is not None else {"command": CommandRunner(tick_seconds=0.1)},
        checkouts=checkouts,
        call=_call_through(app),
        poll_seconds=poll_seconds,
        flush_seconds=flush_seconds,
    )
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    return worker, stop, thread


_TEST_SCRIPT = """\
import os, pathlib, subprocess, sys
cwd = os.getcwd()
sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
base = os.environ.get("FOREMAN_TASK_BASE", "UNSET")
print(f"CWD={cwd}")
print(f"HEAD={sha}")
print(f"TASK_BASE={base}")
report_dir = os.environ.get("FOREMAN_TEST_REPORT_DIR")
ok = pathlib.Path("ok").exists()
if report_dir:
    failures = 0 if ok else 1
    xml = f'<testsuite name="sprint" tests="2" failures="{failures}"><testcase name="a"/><testcase name="b"/></testsuite>'
    (pathlib.Path(report_dir) / "results.xml").write_text(xml, encoding="utf-8")
sys.exit(0 if ok else 3)
"""


# ── Criterion 1 & 2: test step on worker, default branch copy, sprint records ──────────


def test_sprint_test_step_runs_on_worker_in_copy_of_default_branch_and_records_as_sprint(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "run_check.py", _TEST_SCRIPT, "add sprint check probe")

    test_cmd = f'"{sys.executable}" run_check.py'
    _seed(
        database,
        repo,
        settings={
            "sprint_workflow": "sprint_checked",
            "tests_run_on": "worker",
            "worker_labels": ["windows", "cad"],
            "test_command": test_cmd,
        },
    )
    with ForemanStore(database) as store:
        # Decoy worker lacks the required labels and must never take the sprint's check.
        _, decoy_cred = _enrolled(store, "linux-box", labels=["linux"])
        _, win_cred = _enrolled(store, "win-box", labels=["windows", "cad"])

    _, decoy_stop, decoy_thread = _start_real_worker(database, decoy_cred, tmp_path / "decoy-worker")
    _, win_stop, win_thread = _start_real_worker(database, win_cred, tmp_path / "win-worker")
    try:
        with ForemanStore(database) as store:
            orch = _orchestrator(store, repo, fixes=True)
            result = orch.run_project("p")

            assert result.stop_reason == "sprint_resolved"
            place = store.sprint_place("s")
            assert place.workflow_current_step == "finish"
            assert [
                (m.from_step, m.to_step, m.outcome, m.made_by)
                for m in store.transitions("s", owner_kind="sprint")
            ] == [
                (None, "tasks", "start", "step"),
                ("tasks", "check", "done", "step"),
                ("check", "fix", "failure", "step"),
                ("fix", "tasks", "created", "step"),
                ("tasks", "check", "done", "step"),
                ("check", "finish", "success", "step"),
            ]

            # Runs and events belong to the sprint's workflow instance and have no task.
            runs = [r for r in store.list_runs(instance_id=place.instance.id) if r.role_id == "_builtin:run_tests"]
            assert len(runs) == 2
            assert [r.outcome for r in runs] == ["failure", "success"]
            for run in runs:
                assert run.task_id is None
                assert run.instance_id == place.instance.id
                events = store.list_events(run_id=run.id)
                assert events
                for ev in events:
                    assert ev.task_id is None
                    assert ev.instance_id == place.instance.id
                [ran_ev] = [ev for ev in events if ev.event_type == "engine.test_run"]
                assert ran_ev.payload["on"] == "worker"
                assert ran_ev.payload["worker"] == "win-box"
                assert "TASK_BASE=UNSET" in ran_ev.payload["stdout"]
                # Ran inside win-worker's throwaway copy, never on the server or decoy worker.
                cwd_line = next(line for line in ran_ev.payload["stdout"].splitlines() if line.startswith("CWD="))
                worker_cwd = Path(cwd_line.split("=", 1)[1])
                assert (tmp_path / "win-worker") in worker_cwd.parents
                assert not worker_cwd.exists()  # throwaway copy removed after step
                # Ran on the default branch's head commit.
                head_line = next(line for line in ran_ev.payload["stdout"].splitlines() if line.startswith("HEAD="))
                assert head_line.split("=", 1)[1] == ran_ev.payload["head_sha"]

            # Facts belong to the sprint's instance, carry worker + JUnit counts, no task_base.
            facts = [f for f in store.facts("s", owner_kind="sprint") if f.name == "tests.result"]
            assert len(facts) == 2
            assert [f.value["exit_code"] for f in facts] == [3, 0]
            assert [f.value["on"] for f in facts] == ["worker", "worker"]
            assert [f.value["worker"] for f in facts] == ["win-box", "win-box"]
            assert facts[0].subject.commit == orch._merged_commits["P-1"]  # type: ignore[attr-defined]
            assert facts[1].subject.commit == head_sha(repo, "refs/heads/main")
            assert facts[1].value["counts"]["tests"] == 2
            assert facts[1].value["counts"]["passed"] == 2
            assert facts[1].value["counts"]["failed"] == 0
            assert "task_base" not in facts[1].value
            # No active worker steps or leases left behind.
            assert store.running_worker_steps() == []
            assert store.queued_worker_steps("any") == []
    finally:
        win_stop.set()
        decoy_stop.set()
        win_thread.join(timeout=10)
        decoy_thread.join(timeout=10)


# ── Criterion 3: sprint command step runs its own command, not test_command ────────────


def test_sprint_command_step_runs_its_own_command_on_worker_not_test_command(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(
        repo,
        "full_suite.py",
        "import os, pathlib, sys\nprint('STEP_CMD_RAN')\nprint('CWD=' + os.getcwd())\nsys.exit(0 if pathlib.Path('t1.txt').exists() else 5)\n",
        "add full suite",
    )
    step_cmd = f'"{sys.executable}" full_suite.py'
    workflow = _sprint_workflow_toml(
        "sprint_cmd_check",
        f"""
        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "suite"
        role = "_builtin:command"
        command = {json.dumps(step_cmd)}
        timeout_seconds = 120

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"

        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"

        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "suite"

        [[transitions]]
        from = "suite"
        trigger = "completion:success"
        to = "finish"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"
        """,
    )
    _seed(
        database,
        repo,
        workflow_toml=workflow,
        settings={
            "sprint_workflow": "sprint_cmd_check",
            # Deliberately broken test_command and tests_run_on=engine: the command step
            # follows steps_run_on and runs its own `command`, never `test_command`.
            "test_command": "echo WRONG_COMMAND && exit 99",
            "tests_run_on": "engine",
            "steps_run_on": "worker",
            "worker_labels": ["gpu"],
        },
    )
    with ForemanStore(database) as store:
        _, cred = _enrolled(store, "gpu-box", labels=["gpu"])

    _, stop, thread = _start_real_worker(database, cred, tmp_path / "gpu-worker")
    try:
        with ForemanStore(database) as store:
            result = _orchestrator(store, repo, fixes=False).run_project("p")

            assert result.stop_reason == "sprint_resolved"
            place = store.sprint_place("s")
            assert place.workflow_current_step == "finish"
            [fact] = [f for f in store.facts("s", owner_kind="sprint") if f.name == "command.result"]
            assert fact.value["command"] == step_cmd
            assert fact.value["exit_code"] == 0
            assert fact.value["on"] == "worker"
            assert fact.value["worker"] == "gpu-box"
            assert "STEP_CMD_RAN" in fact.value["output_tail"]
            assert fact.subject.commit == head_sha(repo, "refs/heads/main")
            assert [f for f in store.facts("s", owner_kind="sprint") if f.name == "tests.result"] == []
            [run] = [r for r in store.list_runs(instance_id=place.instance.id) if r.role_id == "_builtin:command"]
            assert run.task_id is None and run.outcome == "success"
            [ran] = [e for e in store.list_events(run_id=run.id) if e.event_type == "engine.command_run"]
            cwd_line = next(line for line in ran.payload["stdout"].splitlines() if line.startswith("CWD="))
            assert (tmp_path / "gpu-worker") in Path(cwd_line.split("=", 1)[1]).parents
    finally:
        stop.set()
        thread.join(timeout=10)


def test_sprint_command_step_moves_on_failure_and_files_fix_on_worker(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(
        repo,
        "suite.py",
        "import pathlib, sys\nprint('SUITE_CHECK')\nsys.exit(0 if pathlib.Path('ok').exists() else 4)\n",
        "add suite",
    )
    step_cmd = f'"{sys.executable}" suite.py'
    workflow = _sprint_workflow_toml(
        "sprint_cmd_fix",
        f"""
        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "suite"
        role = "_builtin:command"
        command = {json.dumps(step_cmd)}
        max_visits = 3

        [[steps]]
        id = "fix"
        role = "_builtin:create_tasks"
        from_failure = "suite"
        max_tasks = 2

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"

        [[steps]]
        id = "stuck"
        role = "_builtin:human_gate"

        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"

        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "suite"

        [[transitions]]
        from = "suite"
        trigger = "completion:success"
        to = "finish"

        [[transitions]]
        from = "suite"
        trigger = "completion:failure"
        to = "fix"

        [[transitions]]
        from = "suite"
        trigger = "completion:capped"
        to = "stuck"

        [[transitions]]
        from = "fix"
        trigger = "completion:created"
        to = "tasks"

        [[transitions]]
        from = "fix"
        trigger = "completion:capped"
        to = "stuck"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"

        [[transitions]]
        from = "stuck"
        trigger = "completion:approve"
        to = "close"
        """,
    )
    _seed(
        database,
        repo,
        workflow_toml=workflow,
        settings={
            "sprint_workflow": "sprint_cmd_fix",
            "test_command": "echo WRONG && exit 99",
            "steps_run_on": "worker",
            "worker_labels": ["full"],
        },
    )
    with ForemanStore(database) as store:
        _, cred = _enrolled(store, "full-box", labels=["full"])

    _, stop, thread = _start_real_worker(database, cred, tmp_path / "full-worker")
    try:
        with ForemanStore(database) as store:
            result = _orchestrator(store, repo, fixes=True).run_project("p")
            assert result.stop_reason == "sprint_resolved"
            assert store.sprint_place("s").workflow_current_step == "finish"
            facts = [f for f in store.facts("s", owner_kind="sprint") if f.name == "command.result"]
            assert [f.value["exit_code"] for f in facts] == [4, 0]
            assert [f.value["command"] for f in facts] == [step_cmd, step_cmd]
            assert [f.value["worker"] for f in facts] == ["full-box", "full-box"]
    finally:
        stop.set()
        thread.join(timeout=10)


# ── Criterion 4: waiting for a worker, and a worker lost mid-check ────────────────────


def test_with_no_worker_for_labels_sprint_waits_says_what_it_waits_for_and_runs_on_arrival(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "ok", "yes\n", "ok")
    _commit(repo, "run_check.py", _TEST_SCRIPT, "add probe")

    _seed(
        database,
        repo,
        settings={
            "sprint_workflow": "sprint_checked",
            "tests_run_on": "worker",
            "worker_labels": ["windows", "screen"],
            "test_command": f'"{sys.executable}" run_check.py',
        },
    )
    # Mark the one task done so the pass moves straight to the sprint's check.
    with ForemanStore(database) as store:
        task = store.get_task("t1")
        task.status = "done"
        store.save_task(task)
        # Only a non-matching worker is running at first.
        _, other_cred = _enrolled(store, "linux-only", labels=["linux"])
        _, win_cred = _enrolled(store, "win-screen", labels=["windows", "screen"])

    _, other_stop, other_thread = _start_real_worker(database, other_cred, tmp_path / "linux-worker")
    outcome: dict[str, object] = {}

    def run_engine() -> None:
        try:
            with ForemanStore(database) as store:
                outcome["result"] = _orchestrator(store, repo, fixes=False).run_project("p")
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    # Shorten the wait announcement interval so the waiting event is recorded promptly.
    with (
        patch("foreman.runner.worker_steps.SAY_WAITING_AFTER_SECONDS", 0.05),
        patch("foreman.runner.worker_steps.POLL_SECONDS", 0.05),
        patch("foreman.engine.commands.TICK_SECONDS", 0.1),
    ):
        engine_thread = threading.Thread(target=run_engine, daemon=True)
        engine_thread.start()
        try:
            # Wait until the sprint queues the worker step and records what it waits for.
            deadline = time.monotonic() + 10.0
            waited_line = ""
            while time.monotonic() < deadline:
                with ForemanStore(database) as store:
                    place = store.sprint_place("s")
                    queued = store.queued_worker_steps("any")
                    events = store.list_events(instance_id=place.instance.id) if place else []
                    foreman_lines = [
                        e.payload.get("text", "")
                        for e in events
                        if e.event_type == "engine.test_output" and e.payload.get("stream") == "foreman"
                    ]
                    if queued and foreman_lines:
                        waited_line = foreman_lines[0]
                        assert queued[0].task_id is None
                        assert queued[0].instance_id == place.instance.id
                        assert queued[0].labels == ["screen", "windows"]
                        assert place.workflow_current_step == "check"
                        assert store.get_sprint_block("s") is None
                        break
                time.sleep(0.05)
            assert waited_line, "Sprint did not record what it waits for"
            assert "Waiting for a worker to run the tests" in waited_line
            assert "screen, windows" in waited_line

            # Now the matching worker arrives: the check runs and finishes.
            _, win_stop, win_thread = _start_real_worker(database, win_cred, tmp_path / "win-worker")
            try:
                engine_thread.join(timeout=20)
            finally:
                win_stop.set()
                win_thread.join(timeout=10)
        finally:
            other_stop.set()
            other_thread.join(timeout=10)

    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"].stop_reason == "sprint_resolved"  # type: ignore[union-attr]
    with ForemanStore(database) as store:
        assert store.sprint_place("s").workflow_current_step == "finish"
        [fact] = [f for f in store.facts("s", owner_kind="sprint") if f.name == "tests.result"]
        assert fact.value["exit_code"] == 0 and fact.value["worker"] == "win-screen"


def test_worker_lost_mid_check_retries_automatically_and_leaves_sprint_at_step_when_exhausted(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "ok", "yes\n", "ok")
    _commit(repo, "run_check.py", _TEST_SCRIPT, "add probe")

    # Part A: worker loses lease mid-check once; retry succeeds without moving/failing sprint.
    _seed(
        database,
        repo,
        settings={
            "sprint_workflow": "sprint_checked",
            "tests_run_on": "worker",
            "test_command": f'"{sys.executable}" run_check.py',
            "max_infra_retries": 2,
        },
    )
    with ForemanStore(database) as store:
        task = store.get_task("t1")
        task.status = "done"
        store.save_task(task)
        flaky_worker, _ = _enrolled(store, "flaky-box")
        _, good_cred = _enrolled(store, "good-box")

    outcome: dict[str, object] = {}

    def run_engine() -> None:
        try:
            with ForemanStore(database) as store:
                outcome["result"] = _orchestrator(store, repo, fixes=False).run_project("p")
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    with (
        patch("foreman.runner.worker_steps.POLL_SECONDS", 0.05),
        patch("foreman.engine.commands.TICK_SECONDS", 0.1),
    ):
        engine_thread = threading.Thread(target=run_engine, daemon=True)
        engine_thread.start()

        # Flaky worker acquires the first step with a tiny lease and disappears without renewing.
        deadline = time.monotonic() + 10.0
        acquired_id = None
        while time.monotonic() < deadline:
            with ForemanStore(database) as store:
                step = worker_mutations.offered_step(store, flaky_worker)
                if step is not None:
                    worker_mutations.acquire_step(store, flaky_worker, step.id, lease_seconds=0.1)
                    acquired_id = step.id
                    break
            time.sleep(0.05)
        assert acquired_id is not None

        # Wait until the engine declares the first step lost and queues the retry.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            with ForemanStore(database) as store:
                first = store.get_worker_step(acquired_id)
                queued = store.queued_worker_steps("any")
                if first is not None and first.state == "lost" and queued:
                    # Sprint is still at 'check' — never moved to 'fix'.
                    assert store.sprint_place("s").workflow_current_step == "check"
                    break
            time.sleep(0.05)

        # Now the healthy worker arrives and completes the retried check.
        _, good_stop, good_thread = _start_real_worker(database, good_cred, tmp_path / "good-worker")
        try:
            engine_thread.join(timeout=20)
        finally:
            good_stop.set()
            good_thread.join(timeout=10)

    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"].stop_reason == "sprint_resolved"  # type: ignore[union-attr]
    with ForemanStore(database) as store:
        assert store.sprint_place("s").workflow_current_step == "finish"
        # No fix task was filed for the lost worker.
        assert len(store.list_tasks(sprint_id="s")) == 1
        place = store.sprint_place("s")
        events = store.list_events(instance_id=place.instance.id)
        assert any(
            e.event_type == "engine.test_output" and "Sending the tests to a worker again" in e.payload.get("text", "")
            for e in events
        )


def test_worker_revoked_mid_check_leaves_sprint_at_step_blocked_and_unblock_runs_again(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "ok", "yes\n", "ok")
    _commit(repo, "run_check.py", _TEST_SCRIPT, "add probe")

    _seed(
        database,
        repo,
        settings={
            "sprint_workflow": "sprint_checked",
            "tests_run_on": "worker",
            "test_command": f'"{sys.executable}" run_check.py',
            "max_infra_retries": 0,
        },
    )
    with ForemanStore(database) as store:
        task = store.get_task("t1")
        task.status = "done"
        store.save_task(task)
        doomed, _ = _enrolled(store, "doomed-box")
        _, good_cred = _enrolled(store, "replacement-box")

    outcome: dict[str, object] = {}

    def run_engine() -> None:
        with ForemanStore(database) as store:
            outcome["result"] = _orchestrator(store, repo, fixes=False).run_project("p")

    with (
        patch("foreman.runner.worker_steps.POLL_SECONDS", 0.05),
        patch("foreman.engine.commands.TICK_SECONDS", 0.1),
    ):
        engine_thread = threading.Thread(target=run_engine, daemon=True)
        engine_thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            with ForemanStore(database) as store:
                step = worker_mutations.offered_step(store, doomed)
                if step is not None:
                    worker_mutations.acquire_step(store, doomed, step.id)
                    worker_mutations.revoke_worker(store, "doomed-box")
                    break
            time.sleep(0.05)
        engine_thread.join(timeout=15)

    assert outcome["result"].stop_reason == "held"  # type: ignore[union-attr]
    with ForemanStore(database) as store:
        # Sprint stays at 'check', blocked (never filed a fix task).
        assert store.sprint_place("s").workflow_current_step == "check"
        block = store.get_sprint_block("s")
        assert block is not None and "doomed-box" in block.reason
        assert len(store.list_tasks(sprint_id="s")) == 1
        Mutations(store, via="cli", actor="olga").unblock_sprint(store.get_sprint("s"))

    # Unblocked: check runs again on the replacement worker and passes.
    _, stop, thread = _start_real_worker(database, good_cred, tmp_path / "replacement-worker")
    try:
        with ForemanStore(database) as store:
            result = _orchestrator(store, repo, fixes=False).run_project("p")
            assert result.stop_reason == "sprint_resolved"
            assert store.sprint_place("s").workflow_current_step == "finish"
            assert store.running_worker_steps() == []
    finally:
        stop.set()
        thread.join(timeout=10)


# ── Criterion 5: resource holds for a sprint's check on a worker ──────────────────────


def test_sprint_workflow_allows_needs_only_on_check_steps() -> None:
    good = _sprint_workflow_toml(
        "sprint_needs_ok",
        """
        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "check"
        role = "_builtin:run_tests"
        needs = ["screen"]

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"

        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"

        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "check"

        [[transitions]]
        from = "check"
        trigger = "completion:success"
        to = "finish"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"
        """,
    )
    loaded = load_workflow_text(good, "sprint_needs_ok.toml")
    assert loaded.get_step("check").needs == ("screen",)

    bad = good.replace('role = "_builtin:run_tasks"', 'role = "_builtin:run_tasks"\nneeds = ["screen"]')
    with pytest.raises(WorkflowLoadError, match="only a check step"):
        load_workflow_text(bad, "sprint_needs_bad.toml")


def test_sprint_check_holds_project_and_worker_resources_pins_worker_and_releases_on_exit(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    entered = tmp_path / "entered"
    release_gate = tmp_path / "go"
    probe = (
        f"import pathlib, time\n"
        f"pathlib.Path({str(entered)!r}).write_text('in', encoding='utf-8')\n"
        f"deadline = time.monotonic() + 15\n"
        f"while not pathlib.Path({str(release_gate)!r}).exists() and time.monotonic() < deadline:\n"
        f"    time.sleep(0.05)\n"
        f"print('HELD_AND_DONE')\n"
    )
    _commit(repo, "hold_probe.py", probe, "add hold probe")

    workflow = _sprint_workflow_toml(
        "sprint_with_resources",
        """
        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "check"
        role = "_builtin:run_tests"
        needs = ["staging", "screen"]

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"

        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"

        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "check"

        [[transitions]]
        from = "check"
        trigger = "completion:success"
        to = "finish"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"
        """,
    )
    with ForemanStore(database) as store:
        store.initialize()
        project = Project(
            id="p",
            name="P",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={
                "sprint_workflow": "sprint_default",
                "tests_run_on": "worker",
                "worker_labels": ["windows"],
                "test_command": f'"{sys.executable}" hold_probe.py',
            },
        )
        store.save_project(project)
        staging = resource_mutations.add_resource(
            store, name="staging", project_id="p", holders=1, actor="olga"
        )
        # Two workers share the label, but only `win-screen` has the `screen` resource.
        _, plain_cred = _enrolled(store, "win-plain", labels=["windows"])
        added_screen = worker_mutations.add_worker(
            store, name="win-screen", labels=["windows"], resources=[("screen", 1)], actor="olga"
        )
        screen_cred = worker_mutations.enrol_worker(store, added_screen.enrol_token).credential
        screen_res = added_screen.resources[0]

        save_workflow(store, "p", workflow, changed_by="olga")
        project = store.get_project("p")
        project.settings = {**project.settings, "sprint_workflow": "sprint_with_resources"}
        store.save_project(project)
        sprint = Sprint(id="s", project_id="p", title="Sprint s", status="planned")
        store.save_sprint(sprint)
        task = Task(id="t1", sprint_id="s", project_id="p", title="T1", status="done", task_key="P-1")
        store.save_task(task)
        Mutations(store, via="cli", actor="olga").transition_sprint(store.get_sprint("s"), "active")

    _, plain_stop, plain_thread = _start_real_worker(database, plain_cred, tmp_path / "plain-worker")
    _, screen_stop, screen_thread = _start_real_worker(database, screen_cred, tmp_path / "screen-worker")
    outcome: dict[str, object] = {}

    def run_engine() -> None:
        try:
            with ForemanStore(database) as store:
                outcome["result"] = _orchestrator(store, repo, fixes=False).run_project("p")
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    engine_thread = threading.Thread(target=run_engine, daemon=True)
    engine_thread.start()
    try:
        deadline = time.monotonic() + 15.0
        while not entered.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert entered.exists(), "Worker never entered check command"

        # While the check runs on win-screen, BOTH staging and screen are held by the sprint's instance.
        with ForemanStore(database) as store:
            place = store.sprint_place("s")
            held = store.resource_holders([staging.id, screen_res.id])
            assert set(held) == {staging.id, screen_res.id}
            for resource_id in (staging.id, screen_res.id):
                [lease] = held[resource_id]
                assert lease.task_id is None
                assert lease.instance_id == place.instance.id
                assert lease.run_id is not None

            # Services surface and CLI show the sprint holding staging.
            listed = list_resources_service(store, project_id="p")["resources"]
            staging_entry = next(r for r in listed if r["name"] == "staging")
            assert staging_entry["held_by"][0]["sprint_id"] == "s"
            assert staging_entry["held_by"][0]["task_id"] is None
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with redirect_stdout(buf):
                assert main(["resource", "list", "--project", "p", "--db", database]) == 0
            assert "sprint s" in buf.getvalue()

        release_gate.write_text("go", encoding="utf-8")
        engine_thread.join(timeout=20)
    finally:
        release_gate.write_text("go", encoding="utf-8")
        plain_stop.set()
        screen_stop.set()
        plain_thread.join(timeout=10)
        screen_thread.join(timeout=10)

    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"].stop_reason == "sprint_resolved"  # type: ignore[union-attr]
    with ForemanStore(database) as store:
        assert store.sprint_place("s").workflow_current_step == "finish"
        [fact] = [f for f in store.facts("s", owner_kind="sprint") if f.name == "tests.result"]
        assert fact.value["worker"] == "win-screen"
        assert "HELD_AND_DONE" in fact.value["output_tail"]
        # Resources released when the check ended.
        assert store.resource_holders([staging.id, screen_res.id]) == {}


def test_sprint_check_waits_for_held_resource_and_runs_once_released(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "ok", "yes\n", "ok")
    _commit(repo, "run_check.py", _TEST_SCRIPT, "add probe")

    workflow = _sprint_workflow_toml(
        "sprint_wait_res",
        """
        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "check"
        role = "_builtin:run_tests"
        needs = ["staging"]

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"

        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"

        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "check"

        [[transitions]]
        from = "check"
        trigger = "completion:success"
        to = "finish"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"
        """,
    )
    with ForemanStore(database) as store:
        store.initialize()
        project = Project(
            id="p",
            name="P",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={
                "sprint_workflow": "sprint_default",
                "tests_run_on": "worker",
                "test_command": f'"{sys.executable}" run_check.py',
            },
        )
        store.save_project(project)
        staging = resource_mutations.add_resource(
            store, name="staging", project_id="p", holders=1, actor="olga"
        )
        _, cred = _enrolled(store, "box")
        save_workflow(store, "p", workflow, changed_by="olga")
        project = store.get_project("p")
        project.settings = {**project.settings, "sprint_workflow": "sprint_wait_res"}
        store.save_project(project)
        sprint = Sprint(id="s", project_id="p", title="Sprint s", status="planned")
        store.save_sprint(sprint)
        task = Task(id="t1", sprint_id="s", project_id="p", title="T1", status="done", task_key="P-1")
        store.save_task(task)
        Mutations(store, via="cli", actor="olga").transition_sprint(store.get_sprint("s"), "active")

        # Hold `staging` under another task first.
        backlog = store.ensure_backlog("p", created_at=utc_now_text())
        other_task = Task(id="t-other", sprint_id=backlog.id, project_id="p", title="Other", status="in_progress", task_key="P-99")
        store.save_task(other_task)
        taken = store.take_resources(
            project_id="p",
            task_id="t-other",
            step="test",
            holder_id="other-engine",
            lease_token="tok-other",
            needs=("staging",),
            plans=((staging.id,),),
        )
        assert taken.ready

        # Sprint check sees staging is held: waits (not blocked!), records what it waits for.
        waiting = _orchestrator(store, repo, fixes=False).run_project("p")
        assert waiting.stop_reason == "waiting"
        assert "staging is held by P-99" in waiting.detail
        assert store.get_sprint_block("s") is None
        place = store.sprint_place("s")
        assert place.workflow_current_step == "check"
        assert [w.instance_id for w in store.open_resource_waits(instance_id=place.instance.id)] == [place.instance.id]
        assert any(e.event_type == "engine.resource_wait" for e in store.list_sprint_events("s"))

        # Release the other task's hold on staging.
        store.release_resource_leases(task_id="t-other", holder_id="other-engine", lease_token="tok-other")

    # Next pass takes staging, runs on worker, records waited, releases staging.
    _, stop, thread = _start_real_worker(database, cred, tmp_path / "worker")
    try:
        with ForemanStore(database) as store:
            done = _orchestrator(store, repo, fixes=False).run_project("p")
            assert done.stop_reason == "sprint_resolved"
            assert store.sprint_place("s").workflow_current_step == "finish"
            assert any(e.event_type == "engine.resource_waited" for e in store.list_sprint_events("s"))
            assert store.resource_holders([staging.id]) == {}
            assert store.open_resource_waits(instance_id=store.sprint_place("s").instance.id) == []
    finally:
        stop.set()
        thread.join(timeout=10)


def test_sprint_step_command_hold_on_worker_acquires_renews_and_releases(
    database: str, tmp_path: Path
) -> None:
    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _seed(database, repo, settings={"sprint_workflow": "sprint_checked"})
    with ForemanStore(database) as store:
        place = store.sprint_place("s")
        screen = resource_mutations.add_resource(store, name="screen", project_id="p", holders=1, actor="olga")
        _, cred = _enrolled(store, "box")
        run = Run(
            id="run-sprint-cmd-hold",
            task_id=None,
            instance_id=place.instance.id,
            project_id="p",
            role_id="_builtin:command",
            workflow_step="check",
            agent_backend="builtin",
            status="running",
            created_at=utc_now_text(),
        )
        store.save_run(run)
        from foreman.domain.workers import WorkerStep

        store.queue_worker_step(
            WorkerStep(
                id="wstep-hold",
                project_id="p",
                task_id=None,
                instance_id=place.instance.id,
                backend="command",
            )
        )

    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    acquired = client.post(
        f"{BASE}/worker/steps/wstep-hold/acquire",
        headers={"Authorization": f"Bearer {cred}"},
    ).json()
    as_step = {"Authorization": f"Bearer {acquired['step_token']}"}
    fencing = acquired["fencing"]

    asked = client.post(
        f"{BASE}/worker/steps/wstep-hold/holds/ask",
        json={"fencing": fencing, "name": "screen", "limit_seconds": 60, "command": "pytest"},
        headers=as_step,
    )
    assert asked.status_code == 200 and asked.json()["state"] == "held"
    hold_id = asked.json()["hold_id"]

    with ForemanStore(database) as store:
        [lease] = store.resource_holders([screen.id])[screen.id]
        assert lease.task_id is None and lease.instance_id == place.instance.id and lease.hold_kind == "command"

    renewed = client.post(
        f"{BASE}/worker/steps/wstep-hold/holds/renew",
        json={"fencing": fencing, "hold_id": hold_id},
        headers=as_step,
    )
    assert renewed.status_code == 200 and renewed.json()["held"] is True

    given = client.post(
        f"{BASE}/worker/steps/wstep-hold/holds/give-back",
        json={"fencing": fencing, "hold_id": hold_id, "ended": "done", "exit_code": 0},
        headers=as_step,
    )
    assert given.status_code == 200 and given.json()["given_back"] is True

    with ForemanStore(database) as store:
        assert store.resource_holders([screen.id]) == {}
        types = [e.event_type for e in store.list_events(run_id=run.id)]
        assert "engine.resource_hold_taken" in types and "engine.resource_hold_ended" in types
        for ev in store.list_events(run_id=run.id):
            assert ev.task_id is None and ev.instance_id == place.instance.id


# ── Criterion 6: worker of the version before runs it or refuses cleanly ──────────────


def test_worker_of_version_before_runs_sprint_check_leaving_nothing_leased(
    database: str, tmp_path: Path
) -> None:
    """A pre-FOR-278 worker ignores ``instance_id`` and passes ``task_id=""`` to Checkouts; it still runs cleanly."""

    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "ok", "yes\n", "ok")
    _commit(repo, "run_check.py", _TEST_SCRIPT, "add probe")
    _seed(
        database,
        repo,
        settings={
            "sprint_workflow": "sprint_checked",
            "tests_run_on": "worker",
            "test_command": f'"{sys.executable}" run_check.py',
        },
    )
    with ForemanStore(database) as store:
        task = store.get_task("t1")
        task.status = "done"
        store.save_task(task)
        _, cred = _enrolled(store, "old-worker")

    app = create_dashboard_app(database)
    call = _call_through(app)
    checkouts = Checkouts(tmp_path / "old-worker-disk", _Through(app))

    class _OlderWorker(Worker):
        """Simulates a worker from before FOR-278: ignores ``instance_id`` on acquire."""

        def run_step(self, step_id: str) -> bool:
            orig_call = self._call

            def strip_instance(server, method, path, body=None, token=None, **kw):
                answer = orig_call(server, method, path, body, token, **kw)
                if path.endswith("/acquire"):
                    answer = dict(answer)
                    answer.pop("instance_id", None)
                return answer

            self._call = strip_instance
            try:
                return super().run_step(step_id)
            finally:
                self._call = orig_call

    stop = threading.Event()
    worker = _OlderWorker(
        "https://testserver",
        cred,
        runners={"command": CommandRunner(tick_seconds=0.1)},
        checkouts=checkouts,
        call=call,
        poll_seconds=0.15,
        flush_seconds=0.05,
    )
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    try:
        with ForemanStore(database) as store:
            result = _orchestrator(store, repo, fixes=False).run_project("p")
            assert result.stop_reason == "sprint_resolved"
            assert store.sprint_place("s").workflow_current_step == "finish"
            assert store.running_worker_steps() == []
            assert store.queued_worker_steps("any") == []
            assert store.list_runs(project_id="p", status="running") == []
    finally:
        stop.set()
        thread.join(timeout=10)


def test_older_worker_without_command_backend_refuses_cleanly_leaving_nothing_running_or_leased(
    database: str, tmp_path: Path
) -> None:
    """An even older worker lacking ``command`` refuses with a clear reason and leaves nothing running or leased."""

    repo = tmp_path / "server" / "repo"
    _init_repo(repo)
    _commit(repo, "ok", "yes\n", "ok")
    workflow = _sprint_workflow_toml(
        "sprint_old_worker_refuse",
        """
        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "check"
        role = "_builtin:run_tests"
        needs = ["staging"]

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"

        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"

        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "check"

        [[transitions]]
        from = "check"
        trigger = "completion:success"
        to = "finish"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"
        """,
    )
    with ForemanStore(database) as store:
        store.initialize()
        project = Project(
            id="p",
            name="P",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={
                "sprint_workflow": "sprint_default",
                "tests_run_on": "worker",
                "test_command": "true",
            },
        )
        store.save_project(project)
        staging = resource_mutations.add_resource(store, name="staging", project_id="p", holders=1, actor="olga")
        _, cred = _enrolled(store, "ancient-worker")
        save_workflow(store, "p", workflow, changed_by="olga")
        project = store.get_project("p")
        project.settings = {**project.settings, "sprint_workflow": "sprint_old_worker_refuse"}
        store.save_project(project)
        sprint = Sprint(id="s", project_id="p", title="Sprint s", status="planned")
        store.save_sprint(sprint)
        task = Task(id="t1", sprint_id="s", project_id="p", title="T1", status="done", task_key="P-1")
        store.save_task(task)
        Mutations(store, via="cli", actor="olga").transition_sprint(store.get_sprint("s"), "active")

    # Worker has no 'command' runner (simulates a worker from before command steps existed).
    _, stop, thread = _start_real_worker(database, cred, tmp_path / "ancient-disk", runners={})
    try:
        with ForemanStore(database) as store:
            result = _orchestrator(store, repo, fixes=False).run_project("p")
            assert result.stop_reason == "held"
            block = store.get_sprint_block("s")
            assert block is not None and "no harness for the backend 'command'" in block.reason
            # Sprint stays at 'check'; nothing left running or leased.
            assert store.sprint_place("s").workflow_current_step == "check"
            assert store.running_worker_steps() == []
            assert store.queued_worker_steps("any") == []
            assert store.list_runs(project_id="p", status="running") == []
            assert store.resource_holders([staging.id]) == {}
    finally:
        stop.set()
        thread.join(timeout=10)

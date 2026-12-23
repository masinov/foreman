"""Repositories travel to a worker and back as git bundles (ADR-0047 section 6)."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.domain.sandbox import SandboxPolicy
from foreman.repo.git import commits_behind, head_sha, run_git
from foreman.repo.transport import (
    MODE_BRANCH,
    MODE_COPY,
    MergeTarget,
    TransportError,
    apply_commits,
    base_ref_for,
    context_files,
    repository_of,
    take_bundle,
    write_bundle,
)
from foreman.runner.base import AgentEvent, InfrastructureError
from foreman.runner.worker_steps import WorkerStepRunner
from foreman.store import ForemanStore
from foreman.worker import ServerRefused, Worker, read_worker_state
from foreman.domain.given import MESSAGE, PromptPart, compose
from foreman.worker.checkouts import (
    CONFLICT_NOTE_PART,
    MERGE_TARGET_NOTE_PART,
    CheckoutError,
    Checkouts,
    StepKey,
)

from test_workers import BASE, _Runner, _call_through, _config, _enrolled, _project_and_task

BRANCH = "feat/the-task"


def _git(path: Path, *args: str) -> str:
    return run_git(path, *args).stdout


def _commit(path: Path, name: str, text: str, message: str) -> str:
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    # The bytes given: Windows would otherwise write each newline as CRLF.
    target.write_bytes(text.encode("utf-8"))
    _git(path, "add", "-A")
    _git(path, "commit", "--quiet", "-m", message)
    return _git(path, "rev-parse", "HEAD")


@pytest.fixture
def server_repo(tmp_path: Path) -> tuple[Path, Path]:
    """The server's repository and the task's own checkout of it, on the task's branch."""

    repo = tmp_path / "server" / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.name", "The Server")
    _git(repo, "config", "user.email", "server@example.invalid")
    # The server runs on Linux: its git leaves line ends alone, whatever this machine's does.
    _git(repo, "config", "core.autocrlf", "false")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    _commit(repo, "README.md", "One.\n", "Start")
    checkout = tmp_path / "server" / "task"
    _git(repo, "worktree", "add", "--quiet", "-b", BRANCH, str(checkout), "main")
    (checkout / ".foreman").mkdir()
    (checkout / ".foreman" / "status.md").write_text("The task so far.\n", encoding="utf-8")
    return repo, checkout


class _Through:
    """Bundles carried by the app in this process, as the worker's HTTP calls would."""

    def __init__(self, app) -> None:
        self.client = TestClient(app, base_url="https://testserver")
        self.fail_sends = 0
        self.fetched: list[list[str]] = []

    def _refuse(self, response) -> None:
        if response.status_code >= 400:
            raise ServerRefused(str(response.json().get("error")), status=response.status_code)

    def fetch(self, step: StepKey, have: list[str], dest: Path) -> bool:
        self.fetched.append(list(have))
        response = self.client.post(
            f"{BASE}/worker/steps/{step.step_id}/repository",
            json={"fencing": step.fencing, "have": have},
            headers={"Authorization": f"Bearer {step.token}"},
        )
        self._refuse(response)
        if response.status_code == 204:
            return False
        dest.write_bytes(response.content)
        return True

    def send(self, step: StepKey, source: Path) -> dict:
        if self.fail_sends:
            self.fail_sends -= 1
            raise ServerRefused("The server could not be reached.")
        response = self.client.post(
            f"{BASE}/worker/steps/{step.step_id}/commits?fencing={step.fencing}",
            content=source.read_bytes(),
            headers={"Authorization": f"Bearer {step.token}"},
        )
        self._refuse(response)
        return response.json()


class _Site:
    """A server with one task, and a worker with a disk of its own."""

    def __init__(self, database: str, checkout: Path, worker_root: Path) -> None:
        self.database = database
        self.checkout = checkout
        with ForemanStore(database) as store:
            store.initialize()
            self.project, self.task = _project_and_task(store)
            _, self.credential = _enrolled(store)
        self.app = create_dashboard_app(database)
        self.transport = _Through(self.app)
        self.checkouts = Checkouts(worker_root, self.transport)

    def run_step(self, behave, *, accepts_commits: bool = True, **config):
        """Run one step on the worker; the events the engine read, and the harness."""

        harness = _Runner(behave)
        stop = threading.Event()
        worker = Worker(
            "https://testserver",
            self.credential,
            runners={"claude_code": harness},
            checkouts=self.checkouts,
            call=_call_through(self.app),
            poll_seconds=0.2,
            flush_seconds=0.05,
        )
        thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
        thread.start()
        try:
            with ForemanStore(self.database) as store:
                repository = repository_of(self.checkout, accepts_commits=accepts_commits)
                repository["context_dir"] = ".foreman"
                repository["context_files"] = context_files(self.checkout / ".foreman")
                runner = WorkerStepRunner(
                    store,
                    project_id=self.project.id,
                    task_id=self.task.id,
                    repository=repository,
                    poll_seconds=0.02,
                )
                events = list(runner.run(_config(working_dir=self.checkout, **config)))
        finally:
            stop.set()
            thread.join(timeout=10)
        return events, harness


def _commits_a_file(name: str, text: str = "Made on the worker.\n"):
    def behave(config):
        _commit(config.working_dir, name, text, f"Add {name}")
        yield AgentEvent("agent.message", {"text": f"In {config.working_dir}"})
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    return behave


# --- A task's branch, there and back ------------------------------------------------


def test_a_worker_works_in_its_own_checkout_and_its_commits_reach_the_servers_branch(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")

    events, harness = site.run_step(_commits_a_file("made.txt"))

    assert events[-1].event_type == "agent.completed"
    worked_in = harness.configs[0].working_dir
    assert worked_in == site.checkouts.task_path(site.project.id, site.task.id)
    assert tmp_path / "server" not in worked_in.parents
    # The engine's context files went with the step; they are not committed.
    assert (worked_in / ".foreman" / "status.md").read_text() == "The task so far.\n"
    # The commit is on the server's branch and in the server's checkout; the worker commits
    # under the server's git identity.
    assert head_sha(repo, f"refs/heads/{BRANCH}") == head_sha(worked_in)
    assert (checkout / "made.txt").read_text() == "Made on the worker.\n"
    clone = site.checkouts.clone_path(site.project.id)
    assert _git(clone, "config", "user.name") == "The Server"
    assert _git(clone, "config", "user.email") == "server@example.invalid"
    assert _git(checkout, "status", "--porcelain") == ""
    assert _git(repo, "for-each-ref", "refs/foreman/") == ""


def test_the_next_step_starts_from_what_the_server_has_and_fetches_only_what_is_new(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    site.run_step(_commits_a_file("first.txt"))
    # The server moves the branch between two steps (it merges the default branch in).
    on_server = _commit(checkout, "from-server.txt", "Added on the server.\n", "Server's own")

    seen: dict[str, object] = {}

    def behave(config):
        seen["head"] = head_sha(config.working_dir)
        seen["files"] = sorted(p.name for p in config.working_dir.iterdir() if p.is_file())
        yield from _commits_a_file("second.txt")(config)

    events, _ = site.run_step(behave)

    assert events[-1].event_type == "agent.completed"
    assert seen["head"] == on_server
    assert {"first.txt", "from-server.txt"} <= set(seen["files"])
    assert (checkout / "second.txt").is_file()
    # The second fetch named what the worker held, and the first named nothing.
    assert site.transport.fetched[0] == [] and site.transport.fetched[1]


def test_commits_the_server_did_not_take_go_with_the_tasks_next_step(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    before = head_sha(checkout)
    site.transport.fail_sends = 1

    with pytest.raises(InfrastructureError, match="did not take the step's commits"):
        site.run_step(_commits_a_file("kept.txt"))
    assert head_sha(checkout) == before

    def nothing_new(config):
        assert (config.working_dir / "kept.txt").is_file()
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    events, _ = site.run_step(nothing_new)

    assert events[-1].event_type == "agent.completed"
    assert (checkout / "kept.txt").is_file()


def test_uncommitted_work_of_a_stopped_step_is_carried_when_the_branch_moves(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    _commit(checkout, "shared.txt", "one\ntwo\nthree\n", "A file two steps will change")
    _commit(checkout, "other.txt", "as it was\n", "A file only the step changes")
    site = _Site(database, checkout, tmp_path / "worker")

    def stopped_midway(config):
        (config.working_dir / "shared.txt").write_text("one\nthe step's two\nthree\n")
        (config.working_dir / "other.txt").write_text("the step's\n")
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    site.run_step(stopped_midway)
    # The branch moves on the server before the next step, in the same lines.
    _commit(checkout, "shared.txt", "one\nthe server's two\nthree\n", "The branch moves")
    _commit(checkout, "new.txt", "new\n", "And gains a file")

    def looks(config):
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    events, harness = site.run_step(looks)

    assert events[-1].event_type == "agent.completed"
    config = harness.configs[0]
    work = config.working_dir
    assert head_sha(work) == head_sha(checkout)
    assert (work / "new.txt").is_file()
    # What did not collide is there as it was left; what did carries both sides.
    assert (work / "other.txt").read_text() == "the step's\n"
    shared = (work / "shared.txt").read_text()
    assert "<<<<<<<" in shared and "the step's two" in shared and "the server's two" in shared
    assert "conflict markers" in config.prompt and "shared.txt" in config.prompt
    assert "other.txt" not in config.prompt.split("Note from the worker's machine")[1]
    # No merge is in progress, and the changes as they were are kept.
    assert run_git(work, "diff", "--name-only", "--diff-filter=U").stdout == ""
    assert "uncommitted work of an earlier step" in run_git(work, "stash", "list").stdout


def test_uncommitted_work_that_does_not_collide_is_carried_without_a_word(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    _commit(checkout, "shared.txt", "one\ntwo\nthree\n", "A file two steps will change")
    site = _Site(database, checkout, tmp_path / "worker")

    def stopped_midway(config):
        (config.working_dir / "shared.txt").write_text("the step's one\ntwo\nthree\n")
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    site.run_step(stopped_midway)
    _commit(checkout, "shared.txt", "one\ntwo\nthe server's three\n", "The branch moves")

    def looks(config):
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    events, harness = site.run_step(looks)

    config = harness.configs[0]
    assert events[-1].event_type == "agent.completed"
    assert (config.working_dir / "shared.txt").read_text() == "the step's one\ntwo\nthe server's three\n"
    assert "Note from the worker" not in config.prompt
    assert run_git(config.working_dir, "stash", "list").stdout == ""


def test_a_step_that_commits_nothing_sends_nothing(database: str, server_repo, tmp_path) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    before = head_sha(checkout)

    def behave(config):
        (config.working_dir / "uncommitted.txt").write_text("Not yet.\n")
        yield AgentEvent("agent.completed", {"cost_usd": 0.0})

    events, harness = site.run_step(behave)

    assert events[-1].event_type == "agent.completed"
    assert head_sha(checkout) == before
    # Uncommitted work stays in the task's checkout on the worker, for its next step.
    assert (harness.configs[0].working_dir / "uncommitted.txt").is_file()


# --- A copy of a commit: nothing comes back --------------------------------------------


def test_a_sandboxed_step_works_on_a_copy_that_goes_with_it_and_sends_nothing_back(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    before = head_sha(checkout)
    seen: dict[str, object] = {}

    def behave(config):
        seen["sandbox"] = config.sandbox
        seen["head"] = head_sha(config.working_dir)
        seen["branch"] = _git(config.working_dir, "branch", "--show-current")
        seen["temp"] = config.sandbox.temp_dir.is_dir()
        yield from _commits_a_file("smuggled.txt")(config)

    policy = SandboxPolicy(
        allowed_hosts=("example.com",),
        deny_roots=(Path("/home/the-server"),),
        read_paths=(checkout, repo / ".git" / "objects"),
        temp_dir=Path("/tmp/on-the-server"),
    )
    events, harness = site.run_step(behave, accepts_commits=False, sandbox=policy)

    assert events[-1].event_type == "agent.completed"
    worked_in = harness.configs[0].working_dir
    assert worked_in == site.checkouts.copy_path(site.project.id, site.task.id)
    assert (seen["head"], seen["branch"]) == (before, "")
    # The policy is drawn around this machine's paths, not the server's.
    sandbox = seen["sandbox"]
    assert sandbox.allowed_hosts == ("example.com",)
    assert sandbox.deny_roots == (Path.home().resolve(),)
    assert sandbox.read_paths == (worked_in.resolve(),)
    assert seen["temp"] and not sandbox.temp_dir.exists()
    # Nothing came back, and the copy is gone.
    assert head_sha(repo, f"refs/heads/{BRANCH}") == before
    assert not (checkout / "smuggled.txt").exists()
    assert not worked_in.exists()


# --- What the server takes ---------------------------------------------------------------


def test_the_server_takes_only_commits_that_continue_the_tasks_branch(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    before = head_sha(checkout)
    elsewhere = tmp_path / "elsewhere"
    _git(tmp_path, "clone", "--quiet", "--branch", BRANCH, str(repo), str(elsewhere))
    _git(elsewhere, "config", "user.name", "W")
    _git(elsewhere, "config", "user.email", "w@example.invalid")
    bundle = tmp_path / "b.bundle"

    # History rewritten: a commit that does not have the branch's head behind it.
    _git(elsewhere, "checkout", "--quiet", "--orphan", "other")
    rewritten = _commit(elsewhere, "x.txt", "x\n", "Another history")
    assert write_bundle(elsewhere, rewritten, bundle, name="t")
    with pytest.raises(TransportError, match="do not continue the task's branch"):
        apply_commits(checkout, BRANCH, bundle, name="step")
    assert head_sha(checkout) == before
    assert _git(repo, "for-each-ref", "refs/foreman/") == ""

    # The checkout is on another branch than the step's.
    with pytest.raises(TransportError, match="not other-branch"):
        apply_commits(checkout, "other-branch", bundle, name="step")

    # Not a bundle at all.
    bundle.write_bytes(b"not a bundle")
    with pytest.raises(TransportError, match="not a git bundle"):
        take_bundle(checkout, bundle, name="step")

    # A bundle that rests on commits this side does not have.
    _git(elsewhere, "checkout", "--quiet", BRANCH)
    first = _commit(elsewhere, "a.txt", "a\n", "A")
    second = _commit(elsewhere, "b.txt", "b\n", "B")
    assert write_bundle(elsewhere, second, bundle, name="t", have=[first])
    with pytest.raises(TransportError, match="could not be read"):
        apply_commits(checkout, BRANCH, bundle, name="step")
    assert head_sha(checkout) == before

    # What continues the branch is taken, once; again changes nothing.
    assert write_bundle(elsewhere, second, bundle, name="t", have=[before])
    applied = apply_commits(checkout, BRANCH, bundle, name="step")
    assert (applied.before, applied.after, applied.moved) == (before, second, True)
    assert (checkout / "b.txt").is_file()
    assert apply_commits(checkout, BRANCH, bundle, name="step").moved is False
    assert write_bundle(elsewhere, second, bundle, name="t", have=[second]) is False


def test_only_the_step_that_holds_a_branch_sends_commits_to_it(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    client = TestClient(site.app, base_url="https://testserver")

    store = ForemanStore(database)
    runner = WorkerStepRunner(
        store,
        project_id=site.project.id,
        task_id=site.task.id,
        repository=repository_of(checkout, accepts_commits=False),
        tick_seconds=0.0,
        poll_seconds=0.01,
    )
    following = runner.run(_config(working_dir=checkout))
    next(following)
    step_id = store.queued_worker_steps("any")[0].id
    acquired = client.post(
        f"{BASE}/worker/steps/{step_id}/acquire",
        headers={"Authorization": f"Bearer {site.credential}"},
    ).json()

    assert acquired["config"]["repository"]["mode"] == MODE_COPY
    bearer = {"Authorization": f"Bearer {acquired['step_token']}"}
    commits = f"{BASE}/worker/steps/{acquired['id']}/commits?fencing={acquired['fencing']}"
    refused = client.post(commits, content=b"anything", headers=bearer)
    assert refused.status_code == 409 and "copy" in refused.json()["error"]
    # A copy is still fetched.
    fetch = f"{BASE}/worker/steps/{acquired['id']}/repository"
    fetched = client.post(fetch, json={"fencing": acquired["fencing"], "have": []}, headers=bearer)
    assert fetched.status_code == 200 and fetched.content.startswith(b"# v")
    held = client.post(
        fetch, json={"fencing": acquired["fencing"], "have": [head_sha(checkout)]}, headers=bearer
    )
    assert held.status_code == 204
    # An older fencing number, the worker's own credential, a person: none opens them.
    stale = client.post(fetch, json={"fencing": acquired["fencing"] - 1}, headers=bearer)
    assert stale.status_code == 409
    worker_bearer = {"Authorization": f"Bearer {site.credential}"}
    assert client.post(fetch, json={"fencing": 1}, headers=worker_bearer).status_code == 409
    assert client.post(fetch, json={"fencing": 1}).status_code == 401
    assert acquired["config"]["repository"]["branch"] is None
    # Once the server is done with the step, its credential fetches nothing.
    following.close()
    store.close()
    ended = client.post(fetch, json={"fencing": acquired["fencing"], "have": []}, headers=bearer)
    assert ended.status_code == 409


def test_a_checkout_that_cannot_be_made_fails_the_step_before_any_agent_runs(
    database: str, server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    in_the_way = site.checkouts.task_path(site.project.id, site.task.id)
    in_the_way.mkdir(parents=True)
    (in_the_way / "someone-elses.txt").write_text("mine\n")

    def never(config):
        raise AssertionError("no agent runs without its checkout")
        yield  # pragma: no cover

    with pytest.raises(Exception, match="is not a checkout of Foreman's"):
        site.run_step(never)
    assert (in_the_way / "someone-elses.txt").is_file()

    with pytest.raises(CheckoutError, match="named no commit"):
        site.checkouts.open(
            step=StepKey("s", "t", 1), project_id="p", task_id="t", repository={"mode": MODE_BRANCH}
        )


# --- Which disk a worker works on ----------------------------------------------------------


def test_a_worker_keeps_its_own_checkouts_unless_it_is_enrolled_on_the_servers_disk(
    database: str, tmp_path, monkeypatch, capsys
) -> None:
    from foreman.mutations import workers

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    with ForemanStore(database) as store:
        store.initialize()
        one = workers.add_worker(store, name="far", actor="tests")
        two = workers.add_worker(store, name="near", actor="tests")
    monkeypatch.setattr(
        "foreman.cli.workers.call_server", _call_through(create_dashboard_app(database))
    )

    assert main(["worker", "enrol", "--server", "https://testserver", "--token", one.enrol_token]) == 0
    assert read_worker_state().shared_disk is False
    assert str(tmp_path / "data" / "foreman" / "worker") in capsys.readouterr().out

    assert main(
        ["worker", "enrol", "--server", "https://testserver", "--token", two.enrol_token, "--shared-disk"]
    ) == 0
    assert read_worker_state().shared_disk is True
    assert "the server's own" in capsys.readouterr().out


_PROJECTS_TESTS = """
import os, pathlib, sys
print("in " + os.getcwd())
report = pathlib.Path(os.environ["FOREMAN_TEST_REPORT_DIR"]) / "report.xml"
report.write_text('<testsuite tests="2" failures="%s"><testcase name="a"/><testcase name="b">%s</testcase></testsuite>'
                  % (("1", '<failure message="no"/>') if pathlib.Path("broken").exists() else ("0", "")))
sys.exit(1 if pathlib.Path("broken").exists() else 0)
"""


def _tests_on_the_worker(site: _Site, checkout: Path):
    """Run the project's test step with a real worker and a real command; its result and events."""

    import sys

    from foreman.engine.builtins import BuiltinExecutor
    from foreman.runner.command import CommandRunner

    recorded = []
    stop = threading.Event()
    worker = Worker(
        "https://testserver",
        site.credential,
        runners={"command": CommandRunner(tick_seconds=0.2)},
        checkouts=site.checkouts,
        call=_call_through(site.app),
        poll_seconds=0.2,
        flush_seconds=0.05,
    )
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    try:
        with ForemanStore(site.database) as store:
            project = store.get_project(site.project.id)
            project.settings.update(
                {"tests_run_on": "worker", "test_command": f'"{sys.executable}" run_tests.py'}
            )
            result = BuiltinExecutor()._run_tests(
                project=project,
                task=site.task,
                store=store,
                working_dir=checkout,
                event_recorder=recorded.append,
            )
    finally:
        stop.set()
        thread.join(timeout=10)
    return result, recorded


_A_CHECK = """\
import os, pathlib, sys
print("in", os.getcwd())
sys.exit(0 if pathlib.Path("ok").exists() else 3)
"""


def _command_on_the_worker(site: _Site, checkout: Path, command: str):
    """Run a command step with a real worker and a real command; its result and events."""

    from foreman.engine.builtins import BuiltinExecutor
    from foreman.runner.command import CommandRunner

    recorded = []
    stop = threading.Event()
    worker = Worker(
        "https://testserver",
        site.credential,
        runners={"command": CommandRunner(tick_seconds=0.2)},
        checkouts=site.checkouts,
        call=_call_through(site.app),
        poll_seconds=0.2,
        flush_seconds=0.05,
    )
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    try:
        with ForemanStore(site.database) as store:
            project = store.get_project(site.project.id)
            # A command step runs where the project's steps run, as an agent's does.
            project.settings.update({"steps_run_on": "worker"})
            result = BuiltinExecutor().execute(
                "_builtin:command",
                project=project,
                task=site.task,
                step_id="check",
                carried_output=None,
                store=store,
                working_dir=checkout,
                command=command,
                timeout_seconds=60,
                event_recorder=recorded.append,
            )
    finally:
        stop.set()
        thread.join(timeout=10)
    return result, recorded


def test_a_command_step_runs_on_a_worker_in_a_copy_of_the_tasks_commit(
    database: str, server_repo, tmp_path
) -> None:
    import sys

    _, checkout = server_repo
    _commit(checkout, "check.py", _A_CHECK, "A check")
    # Not committed: the worker runs what the server holds as commits.
    (checkout / "ok").write_text("x", encoding="utf-8")
    site = _Site(database, checkout, tmp_path / "worker")
    command = f'"{sys.executable}" check.py'

    result, recorded = _command_on_the_worker(site, checkout, command)

    assert result.outcome == "failure", result.detail
    assert "Command failed in" in result.detail and "on the worker box (exit 3)" in result.detail
    [started] = [r for r in recorded if r.event_type == "engine.command_started"]
    assert (started.payload["on"], started.payload["timeout_seconds"]) == ("worker", 60)
    ran = [r for r in recorded if r.event_type == "engine.command_run"][0].payload
    assert (ran["on"], ran["worker"], ran["exit_code"], ran["passed"]) == ("worker", "box", 3, False)
    assert ran["head_sha"] == head_sha(checkout)
    assert ran["output_digest"].startswith("sha256:")
    # A command step reads no test report: its record has none.
    assert "report" not in ran
    said = [r.payload["text"] for r in recorded if r.event_type == "engine.command_output"]
    where = Path(next(line for line in said if line.startswith("in "))[3:])
    assert tmp_path / "worker" in where.parents
    assert not where.exists()

    _git(checkout, "add", "ok")
    _git(checkout, "commit", "--quiet", "-m", "What the check asks for")
    result, recorded = _command_on_the_worker(site, checkout, command)

    assert result.outcome == "success", result.detail
    assert "Command succeeded in" in result.detail
    ran = [r for r in recorded if r.event_type == "engine.command_run"][0].payload
    assert (ran["exit_code"], ran["passed"], ran["head_sha"]) == (0, True, head_sha(checkout))


def test_a_worker_marks_the_tests_as_an_agents_code_and_not_a_command_step(
    database: str, server_repo, tmp_path
) -> None:
    """FOR-F253: the test command runs what an agent wrote; a command step's line is the project's own."""

    import sys

    _repo, checkout = server_repo
    _commit(
        checkout, "run_tests.py",
        "import os\nprint('MARK=' + os.environ.get('FOREMAN_AGENT_STEP', 'none'))\n", "Add probe script",
    )
    site = _Site(database, checkout, tmp_path / "worker")

    _result, recorded = _tests_on_the_worker(site, checkout)
    [ran] = [r.payload for r in recorded if r.event_type == "engine.test_run"]
    assert ran["stdout"] == "MARK=1"

    _result, recorded = _command_on_the_worker(site, checkout, f'"{sys.executable}" run_tests.py')
    [ran] = [r.payload for r in recorded if r.event_type == "engine.command_run"]
    assert ran["stdout"] == "MARK=none"


def test_a_worker_does_not_run_the_setup_command(database: str, server_repo, tmp_path) -> None:
    """A worker's checkout is the repository's files only, so no unmarked setup runs there (FOR-357).

    Should a worker come to run it, it must carry ``FOREMAN_AGENT_STEP`` as on the server.
    """

    _repo, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    ran = tmp_path / "setup-ran"
    with ForemanStore(database) as store:
        project = store.get_project(site.project.id)
        project.settings["worktree_setup_command"] = f'touch "{ran}"'
        store.save_project(project)

    result, _recorded = _command_on_the_worker(site, checkout, "true")

    assert result.outcome == "success", result.detail
    assert not ran.exists()


_TASK_BASE_PROBE = """\
import os, subprocess
base = os.environ.get("FOREMAN_TASK_BASE")
print("BASE=" + ("UNSET" if base is None else base))
branches = subprocess.check_output(
    ["git", "for-each-ref", "refs/heads", "refs/remotes"], text=True
).strip()
print("BRANCHES=" + (branches or "NONE"))
if base is not None:
    changed = subprocess.check_output(["git", "diff", "--name-only", base, "HEAD"], text=True).strip()
    print("CHANGED=" + ",".join(changed.splitlines()))
"""


def test_worker_commands_receive_task_base_and_git_diff_works_in_the_detached_copy(
    database: str, server_repo, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from foreman.domain.models import Event, Run
    from foreman.engine.step_facts import facts_of_engine_event

    repo, checkout = server_repo
    base_sha = head_sha(repo, "refs/heads/main")
    assert base_sha
    _commit(checkout, "run_tests.py", _TASK_BASE_PROBE, "Add probe script")
    _commit(checkout, "feature.py", "VALUE = 1\n", "Add feature")
    # Default branch moves on after the task branched off.
    _commit(repo, "on_main.py", "MAIN = 1\n", "Main moves on")
    assert head_sha(repo, "refs/heads/main") != base_sha

    site = _Site(database, checkout, tmp_path / "worker")

    # 1. Test step on the worker.
    test_result, test_recorded = _tests_on_the_worker(site, checkout)
    assert test_result.outcome == "success", test_result.detail
    test_ran = [r for r in test_recorded if r.event_type == "engine.test_run"][0].payload
    assert test_ran["task_base"] == base_sha
    assert test_ran["stdout"].splitlines() == [
        f"BASE={base_sha}",
        "BRANCHES=NONE",
        "CHANGED=feature.py,run_tests.py",
    ]
    test_run = Run(
        id="r-test",
        task_id=site.task.id,
        project_id=site.project.id,
        role_id="_builtin:run_tests",
        workflow_step="test",
        agent_backend="builtin",
    )
    [test_fact] = facts_of_engine_event(
        site.task,
        test_run,
        Event(
            id="e-test",
            run_id=test_run.id,
            task_id=site.task.id,
            project_id=site.project.id,
            event_type="engine.test_run",
            payload=test_ran,
        ),
        step="test",
        visit=1,
    )
    assert test_fact.name == "tests.result"
    assert test_fact.value["task_base"] == base_sha

    # 2. Command step on the worker sees the exact same FOREMAN_TASK_BASE and diff.
    cmd_result, cmd_recorded = _command_on_the_worker(
        site, checkout, f'"{sys.executable}" run_tests.py'
    )
    assert cmd_result.outcome == "success", cmd_result.detail
    cmd_ran = [r for r in cmd_recorded if r.event_type == "engine.command_run"][0].payload
    assert cmd_ran["task_base"] == base_sha
    assert cmd_ran["stdout"].splitlines() == [
        f"BASE={base_sha}",
        "BRANCHES=NONE",
        "CHANGED=feature.py,run_tests.py",
    ]
    cmd_run = Run(
        id="r-cmd",
        task_id=site.task.id,
        project_id=site.project.id,
        role_id="_builtin:command",
        workflow_step="check",
        agent_backend="builtin",
    )
    [cmd_fact] = facts_of_engine_event(
        site.task,
        cmd_run,
        Event(
            id="e-cmd",
            run_id=cmd_run.id,
            task_id=site.task.id,
            project_id=site.project.id,
            event_type="engine.command_run",
            payload=cmd_ran,
        ),
        step="check",
        visit=1,
    )
    assert cmd_fact.name == "command.result"
    assert cmd_fact.value["task_base"] == base_sha

    # 3. When there is no single base (default branch unreadable), the variable is unset
    # on the worker even if the host environment has one, and task_base is omitted.
    monkeypatch.setenv("FOREMAN_TASK_BASE", "stale-worker-host-base")
    with ForemanStore(site.database) as store:
        project = store.get_project(site.project.id)
        project.default_branch = "no-such-branch"
        store.save_project(project)
    no_base_result, no_base_recorded = _command_on_the_worker(
        site, checkout, f'"{sys.executable}" run_tests.py'
    )
    assert no_base_result.outcome == "success", no_base_result.detail
    no_base_ran = [r for r in no_base_recorded if r.event_type == "engine.command_run"][0].payload
    assert "task_base" not in no_base_ran
    assert no_base_ran["stdout"].splitlines() == ["BASE=UNSET", "BRANCHES=NONE"]


def test_a_command_step_no_worker_could_run_waits_for_a_person(
    database: str, server_repo, tmp_path, monkeypatch
) -> None:
    from foreman.engine import commands
    from foreman.engine.builtins import BuiltinExecutor
    from foreman.runner.base import AgentEvent

    _, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")

    class _Lost:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def run(self, config):
            yield AgentEvent(
                "agent.error",
                payload={"error": "The worker box stopped answering.", "lease_expired": True},
            )

    monkeypatch.setattr(commands, "WorkerStepRunner", _Lost)
    recorded = []
    with ForemanStore(site.database) as store:
        project = store.get_project(site.project.id)
        project.settings.update({"steps_run_on": "worker", "max_infra_retries": 1})
        result = BuiltinExecutor().execute(
            "_builtin:command", project=project, task=site.task, step_id="check",
            carried_output=None, store=store, working_dir=checkout, command="anything",
            event_recorder=recorded.append,
        )  # fmt: skip

    # Not the command failing: the task waits, and the step is run again on unblock.
    assert result.outcome == "blocked"
    assert result.detail == "The command could not be run on a worker: The worker box stopped answering."
    said = [r.payload["text"] for r in recorded if r.event_type == "engine.command_output"]
    assert [line for line in said if "again" in line] == [
        "The worker box stopped answering. Sending the command to a worker again (attempt 2 of 2)."
    ]


def test_the_test_step_runs_its_command_on_a_worker_in_a_copy_of_the_tasks_commit(
    database: str, server_repo, tmp_path
) -> None:
    _, checkout = server_repo
    _commit(checkout, "run_tests.py", _PROJECTS_TESTS, "The project's tests")
    # Not committed: the worker tests what the server holds as commits.
    (checkout / "broken").write_text("x", encoding="utf-8")
    site = _Site(database, checkout, tmp_path / "worker")

    result, recorded = _tests_on_the_worker(site, checkout)

    assert result.outcome == "success", result.detail
    assert "on the worker box" in result.detail
    ran = [record for record in recorded if record.event_type == "engine.test_run"][0].payload
    assert (ran["on"], ran["worker"], ran["exit_code"], ran["passed"]) == ("worker", "box", 0, True)
    assert ran["head_sha"] == head_sha(checkout)
    assert (ran["report"]["tests"], ran["report"]["failed"]) == (2, 0)
    said = [r.payload["text"] for r in recorded if r.event_type == "engine.test_output"]
    where = Path(next(line for line in said if line.startswith("in "))[3:])
    assert tmp_path / "worker" in where.parents
    # The copy went with the step.
    assert not where.exists()


def test_tests_that_fail_on_a_worker_fail_the_step_with_their_count(
    database: str, server_repo, tmp_path
) -> None:
    _, checkout = server_repo
    _commit(checkout, "run_tests.py", _PROJECTS_TESTS, "The project's tests")
    _commit(checkout, "broken", "x", "Break them")
    site = _Site(database, checkout, tmp_path / "worker")

    result, recorded = _tests_on_the_worker(site, checkout)

    assert result.outcome == "failure"
    ran = [record for record in recorded if record.event_type == "engine.test_run"][0].payload
    assert (ran["exit_code"], ran["passed"], ran["report"]["failed"]) == (1, False, 1)


def test_tests_no_worker_could_run_block_the_task_and_are_not_a_failure(
    database: str, server_repo, tmp_path
) -> None:
    from foreman.engine.builtins import BuiltinExecutor

    _, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    recorded = []

    with ForemanStore(site.database) as store:
        project = store.get_project(site.project.id)
        project.settings.update({"tests_run_on": "worker", "test_command": "anything"})
        # No worker runs: the step is closed from outside, as a revoked worker's is.
        closer = threading.Timer(
            0.5, lambda: _close_the_queued_step(site.database, site.project.id)
        )
        closer.start()
        result = BuiltinExecutor()._run_tests(
            project=project, task=site.task, store=store, working_dir=checkout,
            event_recorder=recorded.append,
        )  # fmt: skip
        closer.join()

    assert result.outcome == "blocked"
    assert "could not be run on a worker" in result.detail


def test_tests_whose_worker_stopped_answering_are_sent_to_a_worker_again(
    database: str, server_repo, tmp_path, monkeypatch
) -> None:
    from foreman.engine import commands
    from foreman.engine.builtins import BuiltinExecutor
    from foreman.runner import command as command_step
    from foreman.runner.base import AgentEvent

    _, checkout = server_repo
    site = _Site(database, checkout, tmp_path / "worker")
    sent: list[str] = []

    class _LosesItsFirstWorkers:
        """Stands for the server's side of a worker: lost a number of times, then the tests pass."""

        lost_times = 2

        def __init__(self, *args, **kwargs) -> None:
            pass

        def run(self, config):
            sent.append(config.prompt)
            if len(sent) <= self.lost_times:
                yield AgentEvent(
                    "agent.error",
                    payload={"error": "The worker box stopped answering.", "worker_lost": True, "lease_expired": True},
                )
                return
            yield AgentEvent(command_step.FINISHED, payload={"exit_code": 0, "timed_out": False})

    monkeypatch.setattr(commands, "WorkerStepRunner", _LosesItsFirstWorkers)

    def run(retries: int):
        sent.clear()
        recorded = []
        with ForemanStore(site.database) as store:
            project = store.get_project(site.project.id)
            project.settings.update(
                {"tests_run_on": "worker", "test_command": "anything", "max_infra_retries": retries}
            )
            result = BuiltinExecutor()._run_tests(
                project=project, task=site.task, store=store, working_dir=checkout,
                event_recorder=recorded.append,
            )  # fmt: skip
        said = [r.payload["text"] for r in recorded if r.event_type == "engine.test_output"]
        return result, [line for line in said if "again" in line]

    result, said = run(3)
    assert result.outcome == "success", result.detail
    assert len(sent) == 3
    assert said[0].endswith("Sending the tests to a worker again (attempt 2 of 4).")

    # A worker lost every time blocks the task; it is not a failure of the tests.
    result, said = run(1)
    assert result.outcome == "blocked"
    assert "stopped answering" in result.detail
    assert (len(sent), len(said)) == (2, 1)


def _close_the_queued_step(database: str, project_id: str) -> None:
    with ForemanStore(database) as store:
        for step in store.queued_worker_steps("any"):
            store.close_worker_step(step.id, "2026-12-05T00:00:00+00:00")


def test_a_worker_stopped_at_its_machine_ends_its_step_and_takes_no_more_until_resumed(
    database: str, server_repo, tmp_path
) -> None:
    import sys

    from foreman.runner.command import CommandRunner

    _, checkout = server_repo
    _commit(checkout, "wait.py", "import time\nprint('waiting', flush=True)\ntime.sleep(120)\n", "A long command")
    site = _Site(database, checkout, tmp_path / "worker")
    stopped_here = threading.Event()
    stop = threading.Event()
    worker = Worker(
        "https://testserver",
        site.credential,
        runners={"command": CommandRunner(tick_seconds=0.2)},
        checkouts=site.checkouts,
        stopped=stopped_here.is_set,
        call=_call_through(site.app),
        poll_seconds=0.2,
        flush_seconds=0.05,
    )
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()

    def step(store):
        return WorkerStepRunner(
            store,
            project_id=site.project.id,
            task_id=site.task.id,
            repository=repository_of(checkout, accepts_commits=False),
            poll_seconds=0.02,
        ).run(_config(backend="command", prompt=f'"{sys.executable}" wait.py', working_dir=checkout))

    try:
        with ForemanStore(site.database) as store:
            started = time.monotonic()
            said = []
            for event in step(store):
                said.append(event)
                if event.event_type == "command.output":
                    # The person at the machine stops it while the command runs.
                    stopped_here.set()
            assert time.monotonic() - started < 60
            assert said[-1].event_type == "agent.error"
            assert "stopped at the worker's machine" in said[-1].payload["error"]
            assert said[-1].payload["worker_lost"] is True

            # Stopped, it takes nothing: the next step waits.
            waiting = step(store)
            seen = []
            for event in waiting:
                seen.append(event.event_type)
                if event.event_type == "agent.tick" or len(seen) > 400:
                    break
                if event.event_type == "agent.worker_acquired":
                    break
            assert "agent.worker_acquired" not in seen
            waiting.close()

            # Resumed, it takes the next one.
            stopped_here.clear()
            for event in step(store):
                if event.event_type == "command.output":
                    stopped_here.set()
                    taken = True
            assert taken
    finally:
        stop.set()
        thread.join(timeout=10)


def test_a_bundle_is_only_what_the_other_side_lacks(server_repo, tmp_path) -> None:
    repo, checkout = server_repo
    first = head_sha(checkout)
    second = _commit(checkout, "big.txt", "x" * 50_000, "Big")
    whole, part = tmp_path / "whole.bundle", tmp_path / "part.bundle"

    assert write_bundle(checkout, second, whole, name="s")
    assert write_bundle(checkout, second, part, name="s", have=[first, "not-a-sha", "f" * 40])

    listed = subprocess.run(
        ["git", "bundle", "verify", str(part)], cwd=checkout, capture_output=True, text=True
    )
    assert first in listed.stdout + listed.stderr
    assert _git(repo, "for-each-ref", "refs/foreman/") == ""
    assert repository_of(tmp_path / "nowhere", accepts_commits=True) is None
    described = repository_of(checkout, accepts_commits=True)
    assert (described["mode"], described["branch"], described["head"]) == (MODE_BRANCH, BRANCH, second)


# --- A worker's checkouts on their own, with no server process ---------------------------
#
# What follows needs no database: the server's side is its task checkout on this
# disk. These are the tests of a worker's own git work, and the Windows job runs
# them there, where a worker runs for real (docs/TESTING.md).


class _ServerDisk:
    """The server's side of the bundles, read from and written to its task checkout directly."""

    def __init__(self, checkout: Path) -> None:
        self.checkout = checkout
        self.fetched: list[list[str]] = []
        self.extra: list[str] = []

    def fetch(self, step: StepKey, have: list[str], dest: Path) -> bool:
        self.fetched.append(list(have))
        return write_bundle(
            self.checkout,
            head_sha(self.checkout),
            dest,
            name=step.step_id,
            have=have,
            extra=self.extra,
        )

    def send(self, step: StepKey, source: Path) -> dict:
        applied = apply_commits(self.checkout, BRANCH, source, name=step.step_id)
        return {"before": applied.before, "after": applied.after}


class _Disk:
    """A worker's checkouts, and the server's task checkout they come from."""

    def __init__(self, checkout: Path, worker_root: Path) -> None:
        self.checkout = checkout
        self.transport = _ServerDisk(checkout)
        self.checkouts = Checkouts(worker_root, self.transport)
        self.steps = 0

    def open(self, *, accepts_commits: bool = True, merge_target: MergeTarget | None = None):
        self.steps += 1
        repository = repository_of(self.checkout, accepts_commits=accepts_commits)
        self.transport.extra = [merge_target.commit] if merge_target is not None else []
        if merge_target is not None and repository is not None:
            repository["merge_target"] = merge_target.as_dict()
        return self.checkouts.open(
            step=StepKey(step_id=f"step-{self.steps}", token="t", fencing=1),
            project_id="project",
            task_id="task",
            repository=repository,
        )


def _write(path: Path, text: str) -> None:
    """Write the bytes given: Windows would otherwise turn each newline into CRLF."""

    path.write_bytes(text.encode("utf-8"))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def test_a_checkout_alone_carries_a_stopped_steps_uncommitted_work_when_the_branch_moves(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    _commit(checkout, "shared.txt", "one\ntwo\nthree\n", "A file two steps will change")
    _commit(checkout, "other.txt", "as it was\n", "A file only the step changes")
    disk = _Disk(checkout, tmp_path / "worker")

    first = disk.open()
    _write(first.path / "shared.txt", "one\nthe step's two\nthree\n")
    _write(first.path / "other.txt", "the step's\n")
    first.close()  # Stopped midway: nothing committed, nothing sent.
    assert first.path.is_dir()
    _commit(checkout, "shared.txt", "one\nthe server's two\nthree\n", "The branch moves")
    _commit(checkout, "new.txt", "new\n", "And gains a file")

    second = disk.open()

    work = second.path
    assert work == first.path
    assert head_sha(work) == head_sha(checkout)
    assert second.conflicted == ("shared.txt",)
    assert _read(work / "new.txt") == "new\n"
    assert _read(work / "other.txt") == "the step's\n"
    shared = _read(work / "shared.txt")
    assert "<<<<<<<" in shared and "the step's two" in shared and "the server's two" in shared
    assert _git(work, "diff", "--name-only", "--diff-filter=U") == ""
    assert "uncommitted work of an earlier step" in _git(work, "stash", "list")
    given = _config(working_dir=checkout)
    prompt = second.configure(given).prompt
    note = prompt.split("Note from the worker's machine")[1]
    assert "shared.txt" in note and "other.txt" not in note
    # The note is a part the worker reports back, placed by the function every
    # prompt is built by: the text is the prompt and the part, nothing else (FOR-296).
    [part] = second.added
    assert (part.name, part.place) == (CONFLICT_NOTE_PART, MESSAGE)
    assert prompt == compose([PromptPart("prompt", given.prompt), part])


def test_a_checkout_alone_carries_work_that_does_not_collide_without_a_word(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    _commit(checkout, "shared.txt", "one\ntwo\nthree\n", "A file two steps will change")
    disk = _Disk(checkout, tmp_path / "worker")

    first = disk.open()
    _write(first.path / "shared.txt", "the step's one\ntwo\nthree\n")
    first.close()
    _commit(checkout, "shared.txt", "one\ntwo\nthe server's three\n", "The branch moves")

    second = disk.open()

    assert second.conflicted == ()
    assert head_sha(second.path) == head_sha(checkout)
    assert _read(second.path / "shared.txt") == "the step's one\ntwo\nthe server's three\n"
    assert _git(second.path, "stash", "list") == ""
    assert "Note from the worker" not in second.configure(_config(working_dir=checkout)).prompt
    assert second.added == ()


def test_a_checkout_alone_refuses_to_move_over_a_file_git_does_not_track_and_loses_nothing(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    disk = _Disk(checkout, tmp_path / "worker")
    first = disk.open()
    _write(first.path / "new.txt", "the step's own\n")
    first.close()
    _commit(checkout, "new.txt", "the server's\n", "The branch gains the same file")

    with pytest.raises(CheckoutError, match="could not be moved"):
        disk.open()

    assert _read(first.path / "new.txt") == "the step's own\n"
    assert _git(first.path, "stash", "list") == ""


def test_a_checkout_alone_sends_its_commits_and_the_next_step_fetches_only_what_is_new(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    disk = _Disk(checkout, tmp_path / "worker")

    first = disk.open()
    made = _commit(first.path, "made.txt", "Made on the worker.\n", "Add made.txt")
    assert first.send_commits()
    assert not first.send_commits()
    first.close()
    assert head_sha(checkout) == made
    assert _read(checkout / "made.txt") == "Made on the worker.\n"
    on_server = _commit(checkout, "from-server.txt", "Added on the server.\n", "Server's own")

    second = disk.open()

    assert head_sha(second.path) == on_server
    assert disk.transport.fetched[0] == [] and made in disk.transport.fetched[1]
    assert not second.send_commits()


def test_a_checkout_alone_keeps_the_servers_bytes_whatever_this_machines_git_does_with_line_ends(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    (checkout / "unix.txt").write_bytes(b"one\ntwo\n")
    (checkout / "dos.txt").write_bytes(b"one\r\ntwo\r\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "--quiet", "-m", "Both line ends")
    disk = _Disk(checkout, tmp_path / "worker")

    opened = disk.open()

    assert (opened.path / "unix.txt").read_bytes() == b"one\ntwo\n"
    assert (opened.path / "dos.txt").read_bytes() == b"one\r\ntwo\r\n"
    assert _git(opened.path, "status", "--porcelain") == ""


def test_a_copy_alone_is_made_at_the_commit_and_removed_with_its_step(server_repo, tmp_path) -> None:
    repo, checkout = server_repo
    disk = _Disk(checkout, tmp_path / "worker")

    copy = disk.open(accepts_commits=False)

    assert copy.branch is None
    assert head_sha(copy.path) == head_sha(checkout)
    _commit(copy.path, "not-sent.txt", "Stays here.\n", "A review's own commit")
    assert not copy.send_commits()
    copy.close()  # Git's objects are read-only; Windows removes them only when made writable.
    assert not copy.path.exists()
    assert not (checkout / "not-sent.txt").exists()


def test_a_checkout_alone_fetches_the_merge_target_ref_and_names_it_in_the_prompt(
    server_repo, tmp_path
) -> None:
    repo, checkout = server_repo
    _commit(checkout, "shared.txt", "task version\n", "Task changes shared.txt")
    disk = _Disk(checkout, tmp_path / "worker")

    # First step fetches the task branch; the worker now holds its tip.
    first = disk.open()
    first.close()

    # Main moves on the server in the same file while the task waits.
    main_sha = _commit(repo, "shared.txt", "main version\n", "Main changes shared.txt")
    target = MergeTarget(branch="main", commit=main_sha, ref=base_ref_for("main"))

    second = disk.open(merge_target=target)
    work = second.path
    # The worker's copy has no local main branch, and holds the exact commit under the named ref.
    assert head_sha(work, "refs/heads/main") is None
    assert head_sha(work, target.ref) == main_sha
    # No temporary fetch refs were left behind in the worker's clone.
    clone = disk.checkouts.clone_path("project")
    assert _git(clone, "for-each-ref", "refs/foreman/in/fetch-") == ""

    given = _config(working_dir=checkout)
    prompt = second.configure(given).prompt
    assert target.ref in prompt and main_sha in prompt
    [part] = second.added
    assert (part.name, part.place) == (MERGE_TARGET_NOTE_PART, MESSAGE)
    assert prompt == compose([PromptPart("prompt", given.prompt), part])

    # Merging the named ref conflicts, the developer resolves it, and sends the merge commit back.
    merge = run_git(work, "merge", target.ref, check=False)
    assert merge.returncode != 0
    _write(work / "shared.txt", "resolved task + main\n")
    _git(work, "add", "shared.txt")
    _git(work, "commit", "--quiet", "--no-edit")
    assert second.send_commits()
    second.close()

    assert commits_behind(repo, BRANCH, "main") == 0
    assert _read(checkout / "shared.txt") == "resolved task + main\n"
    assert _git(repo, "for-each-ref", "refs/foreman/") == ""

    # Once the branch already contains the target commit, the checkout does not ask to merge it again.
    third = disk.open(merge_target=target)
    third.configure(given)
    assert third.added == ()
    third.close()


def test_merge_target_from_mapping_refuses_refs_outside_foreman_base() -> None:
    sha = "a" * 40
    assert MergeTarget.from_mapping({"branch": "main", "commit": sha, "ref": "refs/heads/main"}) is None
    assert (
        MergeTarget.from_mapping({"branch": "main", "commit": sha, "ref": "refs/remotes/origin/main"})
        is None
    )
    assert MergeTarget.from_mapping({"branch": "main", "commit": "not-a-sha", "ref": "refs/foreman/base/main"}) is None
    assert MergeTarget.from_mapping({"branch": "main", "commit": sha, "ref": "refs/foreman/base/"}) is None
    valid = MergeTarget.from_mapping(
        {"branch": "release/1.0", "commit": sha, "ref": base_ref_for("release/1.0")}
    )
    assert valid == MergeTarget(branch="release/1.0", commit=sha, ref="refs/foreman/base/release/1.0")


# --- The engine, its steps on a worker with a disk of its own ------------------------------

from engine_support import OrchestratorTestCase, ScriptedNativeRunner  # noqa: E402
from foreman.engine.orchestrator import ForemanOrchestrator  # noqa: E402


class EngineOnAWorkerWithItsOwnDiskTests(OrchestratorTestCase):
    def test_a_task_is_developed_on_the_worker_and_merged_on_the_server(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        worker_root = Path(repo_path).parent / "the-workers-disk"
        worked_in: list[Path] = []

        def develop(config):
            worked_in.append(Path(config.working_dir))
            return self._native_developer_success(config)

        def review(config):
            worked_in.append(Path(config.working_dir))
            return self._native_reviewer_approve(config)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            store.save_project(project)
            _, credential = _enrolled(store)
            app = create_dashboard_app(str(db_path))
            stop = threading.Event()
            worker = Worker(
                "https://testserver",
                credential,
                runners={"claude_code": ScriptedNativeRunner({1: develop, 2: review})},
                checkouts=Checkouts(worker_root, _Through(app)),
                call=_call_through(app),
                poll_seconds=0.2,
                flush_seconds=0.05,
            )
            thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
            thread.start()
            try:
                result = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                ).run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            self.assertEqual(result.stop_reason, "sprint_resolved")
            self.assertEqual(store.get_task(task.id).status, "done")
        # Every step ran on the worker's own disk, never in the server's checkouts.
        self.assertEqual(len(worked_in), 2)
        for path in worked_in:
            self.assertIn(worker_root, path.parents)
        # What the developer committed there was merged here.
        merged = run_git(repo_path, "show", f"{project.default_branch}:feature.txt").stdout
        self.assertEqual(merged, "implemented")

    def test_a_worker_step_given_a_refresh_conflict_merges_the_named_ref_and_merges_without_an_update_round(
        self,
    ) -> None:
        from engine_support import DEV_REPORT, ran_tests, reviewed

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "base\n")
        self.commit_all(repo_path, "chore: baseline shared file")
        worker_root = Path(repo_path).parent / "the-workers-disk"
        expected_ref = base_ref_for("main")
        main_after_other_task: list[str] = []
        observed: dict[str, object] = {}

        def develop_one(config):
            work_dir = Path(config.working_dir)
            self.write_text(work_dir / "shared.txt", "task version\n")
            self.write_text(work_dir / "feature.txt", "implemented\n")
            self.write_text(work_dir / "ready.txt", "ready\n")
            self.commit_all(work_dir, "feat: task edits shared file")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "First pass done.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        def review_one(config):
            # Another task lands on main while this task is sent back to develop.
            self.git(repo_path, "checkout", "-q", "main")
            self.write_text(repo_path / "shared.txt", "other task on main\n")
            self.write_text(repo_path / "other.txt", "from another task\n")
            self.commit_all(repo_path, "feat: second task merges into main")
            main_after_other_task.append(head_sha(repo_path, "refs/heads/main"))
            return (
                ran_tests(),
                AgentEvent(
                    "agent.message",
                    payload={"text": reviewed("DENY: Please polish after rebase."), "phase": "result"},
                ),
                AgentEvent("agent.completed", payload={"cost_usd": 0.1}),
            )

        def develop_two(config):
            work_dir = Path(config.working_dir)
            target_sha = main_after_other_task[0]
            observed["prompt"] = config.prompt
            observed["has_local_main"] = head_sha(work_dir, "refs/heads/main")
            observed["target_ref_sha"] = head_sha(work_dir, expected_ref)
            # The prompt names the ref to merge, and the checkout holds the exact commit under it.
            self.assertIn(expected_ref, config.prompt)
            self.assertIn(target_sha, config.prompt)
            self.assertIsNone(observed["has_local_main"])
            self.assertEqual(observed["target_ref_sha"], target_sha)

            merge = run_git(work_dir, "merge", expected_ref, check=False)
            self.assertNotEqual(merge.returncode, 0)
            self.write_text(work_dir / "shared.txt", "resolved task + main\n")
            self.git(work_dir, "add", "shared.txt")
            self.git(work_dir, "commit", "-q", "--no-edit")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "Resolved refresh conflict.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        def review_two(config):
            # Before review runs, the server's task branch is already up to date with main.
            observed["behind_before_merge"] = commits_behind(repo_path, task.branch_name, "main")
            return self._native_reviewer_approve(config)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            project.settings["completion_guard_enabled"] = False
            store.save_project(project)
            _, credential = _enrolled(store)
            app = create_dashboard_app(str(db_path))
            stop = threading.Event()
            worker = Worker(
                "https://testserver",
                credential,
                runners={
                    "claude_code": ScriptedNativeRunner(
                        {1: develop_one, 2: review_one, 3: develop_two, 4: review_two}
                    )
                },
                checkouts=Checkouts(worker_root, _Through(app)),
                call=_call_through(app),
                poll_seconds=0.2,
                flush_seconds=0.05,
            )
            thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
            thread.start()
            try:
                result = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                ).run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            self.assertEqual(result.stop_reason, "sprint_resolved")
            self.assertEqual(store.get_task(task.id).status, "done")
            self.assertEqual(observed["behind_before_merge"], 0)
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            # Merge ran once and landed cleanly — no _update_behind_branch round.
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "deny"),
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            sync_conflicts = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "engine.branch_sync_conflict"
            ]
            self.assertEqual(len(sync_conflicts), 1)
            self.assertEqual(sync_conflicts[0]["mode"], "refresh_conflict")
            self.assertEqual(sync_conflicts[0]["target_sha"], main_after_other_task[0])
            added_facts = [f for f in store.facts(task.id) if f.name == "step.added"]
            self.assertEqual(len(added_facts), 1)
            self.assertEqual(
                [part["name"] for part in added_facts[0].value["added"]],
                [MERGE_TARGET_NOTE_PART],
            )
        self.assertEqual(run_git(repo_path, "show", "main:shared.txt").stdout, "resolved task + main")
        self.assertEqual(run_git(repo_path, "show", "main:other.txt").stdout, "from another task")

    def test_a_worker_step_given_a_merge_conflict_merges_the_named_ref_and_merges_without_an_update_round(
        self,
    ) -> None:
        from engine_support import DEV_REPORT

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "base\n")
        self.commit_all(repo_path, "chore: baseline shared file")
        worker_root = Path(repo_path).parent / "the-workers-disk"
        expected_ref = base_ref_for("main")
        main_after_gate: list[str] = []
        observed: dict[str, object] = {}

        def develop_one(config):
            work_dir = Path(config.working_dir)
            self.write_text(work_dir / "shared.txt", "task version\n")
            self.write_text(work_dir / "feature.txt", "implemented\n")
            self.write_text(work_dir / "ready.txt", "ready\n")
            self.commit_all(work_dir, "feat: task edits shared file")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "First pass done.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        def develop_two(config):
            work_dir = Path(config.working_dir)
            target_sha = main_after_gate[0]
            self.assertIn(expected_ref, config.prompt)
            self.assertIn(target_sha, config.prompt)
            self.assertIsNone(head_sha(work_dir, "refs/heads/main"))
            self.assertEqual(head_sha(work_dir, expected_ref), target_sha)

            merge = run_git(work_dir, "merge", expected_ref, check=False)
            self.assertNotEqual(merge.returncode, 0)
            self.write_text(work_dir / "shared.txt", "resolved after merge conflict\n")
            self.git(work_dir, "add", "shared.txt")
            self.git(work_dir, "commit", "-q", "--no-edit")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "Resolved merge conflict.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        def review_two(config):
            observed["behind_before_second_merge"] = commits_behind(repo_path, task.branch_name, "main")
            return self._native_reviewer_approve(config)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            project.settings["merge_approval"] = "human"
            project.settings["completion_guard_enabled"] = False
            store.save_project(project)
            _, credential = _enrolled(store)
            app = create_dashboard_app(str(db_path))
            stop = threading.Event()
            worker = Worker(
                "https://testserver",
                credential,
                runners={
                    "claude_code": ScriptedNativeRunner(
                        {
                            1: develop_one,
                            2: self._native_reviewer_approve,
                            3: develop_two,
                            4: review_two,
                        }
                    )
                },
                checkouts=Checkouts(worker_root, _Through(app)),
                call=_call_through(app),
                poll_seconds=0.2,
                flush_seconds=0.05,
            )
            thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
            thread.start()
            try:
                orchestrator = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                )
                # Pass 1: develop -> test -> review -> pauses at merge_approval.
                orchestrator.run_project(project.id)
                paused = store.get_task(task.id)
                self.assertEqual(paused.workflow_current_step, "merge_approval")

                # Main moves with a conflicting edit while waiting at the gate.
                self.git(repo_path, "checkout", "-q", "main")
                self.write_text(repo_path / "shared.txt", "main edit at gate\n")
                self.commit_all(repo_path, "fix: main moves at gate")
                main_after_gate.append(head_sha(repo_path, "refs/heads/main"))

                # Approving hits conflict at merge -> develop resolves via named ref -> review -> gate.
                orchestrator.resume_human_gate(task.id, outcome="approve")
                back_at_gate = store.get_task(task.id)
                self.assertEqual(back_at_gate.workflow_current_step, "merge_approval")
                self.assertEqual(observed["behind_before_second_merge"], 0)

                # Approving again merges directly with no update round.
                orchestrator.resume_human_gate(task.id, outcome="approve")
            finally:
                stop.set()
                thread.join(timeout=15)

            self.assertEqual(store.get_task(task.id).status, "done")
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "conflict"),
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            sync_conflicts = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "engine.branch_sync_conflict"
            ]
            self.assertEqual(len(sync_conflicts), 1)
            self.assertEqual(sync_conflicts[0]["mode"], "merge_conflict_recovery")
            self.assertEqual(sync_conflicts[0]["target_sha"], main_after_gate[0])
        self.assertEqual(
            run_git(repo_path, "show", "main:shared.txt").stdout,
            "resolved after merge conflict",
        )

    def test_worker_test_step_updates_behind_branch_and_tests_merged_commit(self) -> None:
        from engine_support import DEV_REPORT
        from foreman.runner.command import CommandRunner

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        worker_root = Path(repo_path).parent / "the-workers-disk"
        dev_head: list[str] = []
        main_after_dev: list[str] = []

        def develop_one(config):
            work_dir = Path(config.working_dir)
            self.write_text(work_dir / "feature.txt", "implemented on worker\n")
            self.write_text(work_dir / "ready.txt", "ready\n")
            self.commit_all(work_dir, "feat: add feature on worker")
            dev_head.append(head_sha(work_dir) or "")
            # Default branch advances cleanly while the developer is working.
            self.git(repo_path, "checkout", "-q", "main")
            self.write_text(repo_path / "from_main.txt", "landed while developing\n")
            self.commit_all(repo_path, "feat: main advances while developing")
            main_after_dev.append(head_sha(repo_path, "refs/heads/main") or "")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "Implemented.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            project.settings["tests_run_on"] = "worker"
            project.settings["merge_approval"] = "auto"
            project.settings["completion_guard_enabled"] = False
            project.settings["test_command"] = (
                "test -f from_main.txt && test -f feature.txt && git rev-parse HEAD"
            )
            store.save_project(project)
            _, credential = _enrolled(store)
            app = create_dashboard_app(str(db_path))
            stop = threading.Event()
            worker = Worker(
                "https://testserver",
                credential,
                runners={
                    "claude_code": ScriptedNativeRunner(
                        {
                            1: develop_one,
                            2: self._native_reviewer_approve,
                        }
                    ),
                    "command": CommandRunner(tick_seconds=0.2),
                },
                checkouts=Checkouts(worker_root, _Through(app)),
                call=_call_through(app),
                poll_seconds=0.2,
                flush_seconds=0.05,
            )
            thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
            thread.start()
            try:
                orchestrator = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                )
                orchestrator.run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            # Updated at test on the server, sent to the worker, and merged directly with no update round.
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            sync_events = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "engine.branch_sync"
            ]
            self.assertEqual(len(sync_events), 1)
            self.assertEqual(sync_events[0]["step"], "test")
            self.assertEqual(sync_events[0]["mode"], "test_update")
            self.assertEqual(sync_events[0]["commits_behind"], 1)
            self.assertEqual(sync_events[0]["target_sha"], main_after_dev[0])

            [test_run_event] = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "engine.test_run"
            ]
            merged_sha = test_run_event["stdout"].strip().splitlines()[-1]
            self.assertNotEqual(merged_sha, dev_head[0])
            self.assertEqual(test_run_event["on"], "worker")
            self.assertEqual(test_run_event["head_sha"], merged_sha)
            self.assertEqual(test_run_event["task_base"], main_after_dev[0])
            self.assertEqual(
                run_git(repo_path, "merge-base", "--is-ancestor", main_after_dev[0], merged_sha, check=False).returncode,
                0,
            )
            [test_fact] = [f for f in store.facts(task.id) if f.name == "tests.result"]
            self.assertEqual(test_fact.subject.commit, merged_sha)
        self.assertEqual(run_git(repo_path, "show", "main:feature.txt").stdout, "implemented on worker")
        self.assertEqual(run_git(repo_path, "show", "main:from_main.txt").stdout, "landed while developing")

    def test_worker_test_step_conflict_sends_back_to_develop_without_running_tests(self) -> None:
        from engine_support import DEV_REPORT
        from foreman.runner.command import CommandRunner

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "base\n")
        self.commit_all(repo_path, "chore: baseline shared file")
        worker_root = Path(repo_path).parent / "the-workers-disk"
        expected_ref = base_ref_for("main")
        main_after_dev: list[str] = []
        test_invocations: list[str] = []

        class CountingCommandRunner(CommandRunner):
            def run(self, config):
                test_invocations.append(config.prompt)
                yield from super().run(config)

        def develop_one(config):
            work_dir = Path(config.working_dir)
            self.write_text(work_dir / "shared.txt", "worker task version\n")
            self.write_text(work_dir / "ready.txt", "ready\n")
            self.commit_all(work_dir, "feat: worker edits shared file")
            # Default branch moves with a conflicting edit while develop runs.
            self.git(repo_path, "checkout", "-q", "main")
            self.write_text(repo_path / "shared.txt", "main conflicting version\n")
            self.commit_all(repo_path, "feat: main edits shared file")
            main_after_dev.append(head_sha(repo_path, "refs/heads/main") or "")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "First pass done.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        def develop_two(config):
            work_dir = Path(config.working_dir)
            target_sha = main_after_dev[0]
            # No test ran on the worker before this conflict-resolution pass.
            self.assertEqual(test_invocations, [])
            self.assertIn("Merge conflict against 'main'.", config.prompt)
            self.assertIn(expected_ref, config.prompt)
            self.assertEqual(head_sha(work_dir, expected_ref), target_sha)
            merge = run_git(work_dir, "merge", expected_ref, check=False)
            self.assertNotEqual(merge.returncode, 0)
            self.write_text(work_dir / "shared.txt", "resolved on worker\n")
            self.git(work_dir, "add", "shared.txt")
            self.git(work_dir, "commit", "-q", "--no-edit")
            return (
                AgentEvent(
                    "agent.message",
                    payload={"text": "Resolved conflict.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"},
                ),
                AgentEvent("agent.completed", payload={"session_id": "dev-1", "cost_usd": 0.1}),
            )

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            project.settings["tests_run_on"] = "worker"
            project.settings["merge_approval"] = "auto"
            project.settings["completion_guard_enabled"] = False
            project.settings["test_command"] = "grep -q 'resolved on worker' shared.txt && git rev-parse HEAD"
            store.save_project(project)
            _, credential = _enrolled(store)
            app = create_dashboard_app(str(db_path))
            stop = threading.Event()
            worker = Worker(
                "https://testserver",
                credential,
                runners={
                    "claude_code": ScriptedNativeRunner(
                        {
                            1: develop_one,
                            2: develop_two,
                            3: self._native_reviewer_approve,
                        }
                    ),
                    "command": CountingCommandRunner(tick_seconds=0.2),
                },
                checkouts=Checkouts(worker_root, _Through(app)),
                call=_call_through(app),
                poll_seconds=0.2,
                flush_seconds=0.05,
            )
            thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
            thread.start()
            try:
                orchestrator = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                )
                orchestrator.run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "conflict"),
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            # The worker ran the test command exactly once, after conflict resolution.
            self.assertEqual(len(test_invocations), 1)
            # The branch was up to date on the second test entry, so no test_update sync ran.
            self.assertEqual(
                [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.branch_sync"],
                [],
            )
        self.assertEqual(run_git(repo_path, "show", "main:shared.txt").stdout, "resolved on worker")

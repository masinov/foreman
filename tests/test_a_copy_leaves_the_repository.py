"""Nothing done on a copy of the database reaches the real repository (FOR-416).

A copy keeps each project's repository path and settings, so what a dashboard
does in its own process would be done to the real checkout. Here a copy
``make_review_copy`` made is served beside the real project it names
(``copy_support.RealProject``), which is compared file by file.
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from api_requests_support import At, ready_to_read, request_for, to_read
from copy_support import RealProject, copies, programs_started, rows
from foreman.api.app import API_PREFIXES, ROUTERS, create_dashboard_app
from foreman.api.context import ApiContext
from foreman.domain.models import Sprint
from foreman.engine import control
from foreman.store import ForemanStore
from foreman.mutations import workers
from foreman.services import access
from off_the_loop_support import Call, until
from sign_in_support import signed_in_dashboard_app

ROOT = Path(__file__).resolve().parent.parent
SENTENCE = (
    "This is a copy of the database, whose projects name the real repositories: "
    "nothing done here changes one or starts an agent."
)
NO_ENGINE = "No engine or worker runs on a copy of the database: its projects name the real repositories."


@pytest.fixture
def make_copy(postgres_server, tmp_path: Path):
    with copies(postgres_server, tmp_path, migrated=True) as make:
        yield make


@pytest.fixture
def real(store: ForemanStore, tmp_path: Path) -> RealProject:
    return RealProject(store, tmp_path / "real")


@pytest.fixture
def an_agent_program(tmp_path: Path, monkeypatch) -> Path:
    """A ``claude`` first on the path, which notes that it was started; the file it notes it in."""

    programs = tmp_path / "programs"
    programs.mkdir()
    noted = tmp_path / "agent-started"
    claude = programs / "claude"
    claude.write_text(f"#!/bin/sh\ncat > /dev/null\necho started >> '{noted}'\n", encoding="utf-8")
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", str(programs), prepend=":")
    return noted


@pytest.fixture
def no_engine_starts(monkeypatch) -> list[list[str]]:
    """The engines that would have been started, by their command lines."""

    asked: list[list[str]] = []

    def popen(command, **_kwargs):
        asked.append(command)
        return SimpleNamespace(pid=os.getpid(), poll=lambda: None)

    monkeypatch.setattr(control, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": popen}))
    return asked


@pytest.fixture(autouse=True)
def _a_channel_takes_what_is_sent(monkeypatch) -> None:
    monkeypatch.setattr(access, "build_transport", lambda _to: SimpleNamespace(send=lambda *_: "HTTP 200"))


def only_git(started: list[list[str]]) -> bool:
    return all(command[0] == "git" for command in started)


def changed(before: dict, after: dict) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def _client(address: str) -> TestClient:
    return TestClient(signed_in_dashboard_app(address), base_url="https://testserver")


# --- What FOR-F513 found ----------------------------------------------------------------


def _planned_sprint(real: RealProject) -> None:
    real.store.save_sprint(Sprint(id="sprint-1", project_id="project-1", title="Underway", status="completed"))
    real.store.save_sprint(Sprint(id="sprint-2", project_id="project-1", title="Next", status="planned"))


def _all_done(real: RealProject) -> None:
    real.underway.status = "cancelled"
    real.store.save_task(real.underway)


FOUND = {
    "a sprint's start commits and pushes the copies": (
        _planned_sprint, "PATCH", "/sprints/sprint-2", {"status": "active"},
    ),
    "a sprint's finish makes its checkpoint": (
        _all_done, "PATCH", "/sprints/sprint-1", {"status": "completed"},
    ),
    "a cancelled task's worktree is removed": (None, "POST", "/tasks/task-underway/cancel", {}),
    "Prune worktrees removes a done task's": (None, "POST", "/projects/project-1/worktrees/prune", {}),
    "the manager's chat starts an agent in the checkout": (
        None, "POST", "/projects/project-1/meta/message", {"message": "What is next?"},
    ),
}


@pytest.mark.parametrize("found", FOUND)
def test_what_reached_the_real_project_is_refused(
    real: RealProject, make_copy, an_agent_program: Path, found: str
) -> None:
    prepare, method, path, body = FOUND[found]
    if prepare is not None:
        prepare(real)
    copy = make_copy(real.store)
    client = _client(copy)
    real.make_indexes_stale()
    before, held = real.as_it_is(), rows(copy)

    with programs_started() as started:
        answer = client.request(method, f"/api/v1{path}", json=body)

    assert not an_agent_program.exists() and only_git(started)
    assert changed(before, real.as_it_is()) == []
    assert rows(copy) == held
    assert (answer.status_code, answer.json()) == (409, {"error": SENTENCE, "code": "database_copy"})


# --- Every request that can change something --------------------------------------------


READ_ONLY = {"GET", "HEAD", "OPTIONS"}
#: Every route of the API but those that only read, as the dashboard mounts them.
ROUTES = sorted(
    f"{method} {route.path}"
    for module in ROUTERS
    for route in module.build_router(ApiContext(db_path="", manager_enabled=True)).routes
    for method in route.methods - READ_ONLY
)
#: What a worker and its step's agent ask: a copy takes no worker (FOR-411).
A_WORKERS = tuple(route for route in ROUTES if route.split(" ")[1].startswith(("/worker/", "/gateway/")))
#: What only a running engine can do, and a copy has none: said so, as where the live one is stopped.
ASKS_A_RUNNING_ENGINE = ("POST /projects/{project_id}/engine/commands", "POST /tasks/{task_id}/steer")


def _served(routes: list, prefix: str = "") -> set[str]:
    """Every route an app answers but those that only read, a router's inside it too."""

    found: set[str] = set()
    for route in routes:
        inside = getattr(route, "original_router", None) or getattr(route, "app", None)
        if getattr(route, "methods", None):
            found |= {f"{method} {prefix}{route.path}" for method in route.methods - READ_ONLY}
        elif hasattr(inside, "routes"):
            of = getattr(route, "include_context", None)
            found |= _served(inside.routes, prefix + (of.prefix if of else route.path))
        else:
            raise AssertionError(f"which requests {route!r} answers is not known here")
    return found


def test_these_are_the_requests_the_dashboard_answers(database: str) -> None:
    """One mounted beside the routers is found too, so ``ROUTES`` is every request there is."""

    assert _served(create_dashboard_app(database).routes) == {
        f"{method} {prefix}{path}" for prefix in API_PREFIXES for method, path in map(str.split, ROUTES)
    }


@pytest.mark.parametrize("route", [route for route in ROUTES if route not in A_WORKERS])
def test_a_request_on_a_copy_changes_nothing_of_the_real_project(
    database: str, real: RealProject, make_copy, an_agent_program: Path, no_engine_starts: list, route: str
) -> None:
    """The same request goes to the copy and then to the live database, which says what it does there.

    What starts a program or changes the project on the live database is
    refused on the copy, and the copy is as it was; any other is answered as
    there. A route added later is asked too, and fails here until
    ``api_requests_support.REQUESTS`` has a request the live database takes.
    """

    copy = make_copy(real.store)
    real.make_indexes_stale()
    before = real.as_it_is()
    on_the_copy = At(_client(copy), copy, real, live=False)
    request = request_for(route, on_the_copy)
    assert changed(before, real.as_it_is()) == [], "readying the request changed the project"
    held = rows(copy)

    with programs_started() as started:
        refused = on_the_copy.client.request(**request)

    assert changed(before, real.as_it_is()) == []
    assert only_git(started) and not an_agent_program.exists() and no_engine_starts == []
    was_refused = refused.status_code == 409 and refused.json()["code"] == "database_copy"
    if was_refused:
        assert refused.json()["error"] in (SENTENCE, NO_ENGINE)
        assert rows(copy) == held

    on_the_live_one = At(_client(database), database, real, live=True)
    request = request_for(route, on_the_live_one)
    real.make_indexes_fresh()
    before = real.in_substance()
    with programs_started() as started:
        done = on_the_live_one.client.request(**request)

    assert done.status_code < 400, f"REQUESTS needs a good request of {route}: {done.text}"
    reaches = changed(before, real.in_substance()) or not only_git(started) or no_engine_starts
    assert was_refused == bool(reaches), (refused.text, reaches, started)
    if route in ASKS_A_RUNNING_ENGINE:
        assert (refused.status_code, "is not running" in refused.text) == (400, True)
    elif not was_refused:
        assert refused.status_code == done.status_code, refused.text


def test_a_worker_is_refused_whatever_it_asks_of_a_copy(database: str, real: RealProject, make_copy) -> None:
    """With credentials the live database takes: a copy knows no worker, and no step of one."""

    with ForemanStore(database) as store:
        waiting = workers.add_worker(store, name="other", actor="tests").enrol_token
        box = workers.enrol_worker(store, workers.add_worker(store, name="box", actor="tests").enrol_token)
    copy = make_copy(real.store)
    client = _client(copy)
    before, held = real.as_it_is(), rows(copy)

    for route in A_WORKERS:
        method, path = route.split()
        for name in ("step_id", "hold_action", "provider", "upstream_path:path"):
            path = path.replace(f"{{{name}}}", {"hold_action": "ask", "provider": "anthropic"}.get(name, "x"))
        with programs_started() as started:
            answer = client.request(
                method, f"/api/v1{path}", json={"token": waiting}, headers={"Authorization": f"Bearer {box.credential}"}
            )
        assert answer.status_code in (401, 409), (route, answer.text)
        assert started == []
    assert changed(before, real.as_it_is()) == [] and rows(copy) == held


# --- What only reads --------------------------------------------------------------------


READS = sorted(
    route.path
    for module in ROUTERS
    for route in module.build_router(ApiContext(db_path="", manager_enabled=True)).routes
    if "GET" in route.methods and not route.path.startswith("/gateway/")
)
STREAMS = tuple(path for path in READS if path.endswith("/stream"))


def test_what_only_reads_answers_on_a_copy_and_writes_nothing(
    database: str, real: RealProject, make_copy, an_agent_program: Path
) -> None:
    on_the_live_one = At(_client(database), database, real, live=True)
    names = ready_to_read(on_the_live_one)
    copy = make_copy(real.store)
    on_the_copy = At(_client(copy), copy, real, live=False)
    from_git = set()
    for path in (path for path in READS if path not in STREAMS):
        real.make_indexes_stale()
        before = real.as_it_is()
        with programs_started() as started:
            here = on_the_copy.client.get(**to_read(path, on_the_copy, names))
        assert changed(before, real.as_it_is()) == [], path
        assert only_git(started) and not an_agent_program.exists(), (path, started)
        there = on_the_live_one.client.get(**to_read(path, on_the_live_one, names))
        assert (here.status_code, there.status_code) == (200, 200), (path, here.text, there.text)
        if started:
            from_git.add(path)
            assert here.json() == there.json(), path

    # What a review reads of a task's work comes from the real repository.
    assert from_git >= {
        "/projects/{project_id}/worktrees", "/tasks/{task_id}/changes", "/tasks/{task_id}/changes/diff",
        "/tasks/{task_id}/documents", "/tasks/{task_id}/documents/diff",
    }


@pytest.mark.parametrize("path", STREAMS)
def test_the_live_updates_of_a_copy_arrive(database: str, real: RealProject, make_copy, path: str) -> None:
    names = ready_to_read(At(_client(database), database, real, live=True))
    copy = make_copy(real.store)

    async def scenario() -> None:
        stream = Call(signed_in_dashboard_app(copy), to_read(path, None, names)["url"])
        await until(lambda: "event-1" in stream.event_ids, "the event arrived")
        await stream.leave()

    asyncio.run(scenario())


# --- No code writes a file or starts a program without asking -----------------------------


#: Calls that write in a folder, and calls that start a program.
WRITES = {"write_text", "write_bytes", "mkdir", "rmdir", "unlink", "touch", "symlink_to", "hardlink_to", "chmod"}
WRITES_OF = {
    "os": {"replace", "rename", "symlink", "link", "remove", "makedirs", "rmdir", "mkdir", "truncate"},
    "shutil": {"rmtree", "copy", "copy2", "copyfile", "copytree", "move"},
}
STARTS_OF = {
    "subprocess": {"Popen", "run", "call", "check_call", "check_output"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
    "os": {"system", "popen", "posix_spawn", "execv", "execve", "execvp", "execvpe", "fork"},
}


def _does(node: ast.AST) -> str | None:
    """What a piece of code writes or starts, as it is written; ``None`` for any other.

    A program is started as well by who is handed ``subprocess.run`` to call.
    """

    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return ast.unparse(node) if node.attr in STARTS_OF.get(node.value.id, ()) else None
    if not isinstance(node, ast.Call):
        return None
    called = node.func
    if isinstance(called, ast.Name):
        return "open" if called.id == "open" and _opens_to_write(node.args[1:2], node.keywords) else None
    if not isinstance(called, ast.Attribute):
        return None
    of = called.value.id if isinstance(called.value, ast.Name) else ""
    if called.attr in WRITES or called.attr in WRITES_OF.get(of, ()):
        return ast.unparse(called)
    if called.attr == "open" and _opens_to_write(node.args[:1], node.keywords):
        return ast.unparse(called)
    return None


def _opens_to_write(mode: list[ast.expr], keywords: list[ast.keyword]) -> bool:
    given = [*mode, *(word.value for word in keywords if word.arg == "mode")]
    return any(isinstance(each, ast.Constant) and set(str(each.value)) & set("wax+") for each in given)


def _asks_at(function: ast.AST) -> float:
    """The first line of the first statement of ``function`` that asks; after every line when none does.

    Of the statement: ``Popen(command, **popen_kwargs(...))`` asks before it starts.
    """

    statements = [each for each in ast.walk(function) if isinstance(each, ast.stmt) and each is not function]
    return min(
        (
            max(held.lineno for held in statements if held.lineno <= each.lineno <= (held.end_lineno or 0))
            for each in ast.walk(function)
            if isinstance(each, ast.Call) and ast.unparse(each.func).split(".")[-1] in ("refuse_on_a_copy", "popen_kwargs")
        ),
        default=float("inf"),
    )


def _only_named(function: ast.AST) -> set[int]:
    """The nodes of ``function`` that name a class and call nothing: annotations, and what ``isinstance`` asks about."""

    named: list[ast.AST] = []
    for each in ast.walk(function):
        named += [getattr(each, part) for part in ("annotation", "returns") if getattr(each, part, None)]
        if isinstance(each, ast.Call) and isinstance(each.func, ast.Name) and each.func.id == "isinstance":
            named += each.args
    return {id(inner) for each in named for inner in ast.walk(each)}


def _unguarded(tree: ast.Module) -> dict[str, list[str]]:
    """Each function that writes or starts something without asking first, and what it does."""

    found: dict[str, list[str]] = {}

    def look(node: ast.AST, name: str) -> None:
        for each in ast.iter_child_nodes(node):
            its_name = f"{name}.{getattr(each, 'name', '')}".lstrip(".")
            if isinstance(each, (ast.FunctionDef, ast.AsyncFunctionDef)):
                asked, named = _asks_at(each), _only_named(each)
                does = [
                    _does(part) for part in ast.walk(each)
                    if id(part) not in named and _does(part) and part.lineno < asked
                ]
                if does:
                    found[its_name] = does
            else:
                look(each, its_name if isinstance(each, ast.ClassDef) else name)

    look(tree, "")
    return found


#: The functions that do without asking, and why the repository of a project is
#: not what they write, or a copy not where they run. A file's name alone stands
#: for all of it.
NEED_NOT_ASK = {
    "foreman/worker/": "a worker's own program and folders; a server on a copy gives it no step",
    "foreman/store/postgres_container.py": "a Postgres container of Foreman's own, and its folder",
    "foreman/store/server_database.py": "the same, the server's",
    "foreman/store/review_copy.py": "the file beside a copy that says where it is",
    "foreman/domain/credentials.py": "the person's sign-in, in their own configuration",
    "foreman/domain/database_config.py": "the server's configuration",
    "foreman/domain/gateway.py": "the gateway's keys, in the server's configuration",
    "foreman/cli/service.py": "systemd's units and `systemctl`: an engine started so refuses the copy itself",
    "foreman/cli/engine.py::_log_schema_refusal": "asked before it is called (`_refused_on_a_copy`)",
    "foreman/cli/tasks/texts.py::edit_in_editor": "the person's own editor, on a temporary file",
    "foreman/api/assets.py::build_dashboard_assets": "npm, for Foreman's own pages, before anything is served",
    "foreman/api/routers/workers.py::build_router": "a worker's routes, which refuse a copy first; temporary files",
    "foreman/domain/childenv.py::run_clean": "asks `git_on_a_copy`, which lets git read",
    "foreman/engine/builtins/command.py::CommandStep._run_recorded": "removes the command's temporary report folder",
    "foreman/engine/resident/new_code.py::ask_new_code": "an engine's, which runs on no copy",
    "foreman/repo/adrs.py::_rewrite_references": "called by `settle`, which asks",
    "foreman/repo/git.py::merge_file_bytes": "three files in a temporary folder",
    "foreman/repo/scaffold.py::_ensure_directory": "called by `scaffold_repository`, which asks",
    "foreman/repo/scaffold.py::_ensure_file_if_absent": "called by `scaffold_repository`, which asks",
    "foreman/repo/scaffold.py::_ensure_gitignore_entry": "called by `scaffold_repository`, which asks",
    "foreman/repo/scaffold.py::_ensure_agents_file": "called by `scaffold_repository`, which asks",
    "foreman/repo/worktrees.py::WorktreeManager.sandbox": "removes the sandbox's own temporary folder",
    "foreman/runner/agy.py::AgyRunner.__init__": "keeps what it starts agy with; `run` and `_ask` ask",
    "foreman/runner/claude_code.py::ClaudeCodeRunner.__init__": "the same; `run` asks (`popen_kwargs`)",
    "foreman/runner/codex.py::CodexRunner.__init__": "the same; `run` asks (`popen_kwargs`)",
    "foreman/runner/command.py::restore_reports": "a temporary report folder",
    "foreman/runner/process.py::_start_group_guard": "beside a program that was started: `popen_kwargs` asked",
    "foreman/runner/process_windows.py::kill_tree": "ends a program that was started",
}


def test_what_writes_a_folder_or_starts_a_program_asks_first() -> None:
    """A writer added later is refused on a copy like the rest, or fails here until it is, or says why not."""

    found = {
        f"{path.relative_to(ROOT).as_posix()}::{name}": does
        for path in sorted((ROOT / "foreman").rglob("*.py"))
        for name, does in _unguarded(ast.parse(path.read_text(encoding="utf-8"))).items()
    }

    def excused(name: str) -> list[str]:
        return [known for known in NEED_NOT_ASK if name == known or name.startswith(known) and "::" not in known]

    assert {name: does for name, does in found.items() if not excused(name)} == {}, (
        "call refuse_on_a_copy() (foreman/domain/on_a_copy.py) before it, or say in NEED_NOT_ASK why not"
    )
    # An excuse for what is gone excuses the next one of that name.
    assert set(NEED_NOT_ASK) - {known for name in found for known in excused(name)} == set()


def test_the_scan_sees_a_writer_that_does_not_ask() -> None:
    source = '''
class A:
    def bare(self, path):
        path.write_text("x")
    def late(self, path):
        path.unlink()
        refuse_on_a_copy()
    def asks(self, path):
        refuse_on_a_copy()
        path.write_text("x")
def starts(run=subprocess.run):
    run(["claude"])
def runner(command):
    subprocess.Popen(command, **popen_kwargs(cwd="."))
def reads(path):
    path.open("rb")
'''
    assert _unguarded(ast.parse(source)) == {
        "A.bare": ["path.write_text"], "A.late": ["path.unlink"], "starts": ["subprocess.run"],
    }

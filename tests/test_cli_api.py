"""A command line that speaks the API: commands run with `foreman login` and no database address (FOR-198)."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER
from foreman.cli import main
from foreman.cli import remote as cli_remote
from foreman.data import WORKFLOWS_DIR
from foreman.domain.credentials import Credentials, credentials_path, write_credentials
from foreman.mutations import Mutations, people
from foreman.store import ForemanStore
from foreman.worker.http import ServerRefused

BASE = "/api/v1"
PASSWORD = "correct horse battery"


def _person(store: ForemanStore, login: str, *, administrator: bool = False):
    issued = people.add_person(
        store, login=login, name=login.title(), administrator=administrator, actor="tests"
    )
    people.set_password_with_link(store, issued.secret, PASSWORD)
    return store.get_person_by_login(login)


def _cli_token(store: ForemanStore, person) -> str:
    started = people.start_device_sign_in(store, client_name="remote laptop")
    people.answer_device(store, started.code.user_code, person, approve=True)
    return people.exchange_device_code(store, started.device_code).secret


def _mount_app(database: str, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Route ``foreman.cli.remote.call_server`` into an in-process FastAPI app."""

    client = TestClient(create_dashboard_app(database), base_url="https://foreman.example")

    def fake_call_server(
        server: str,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str | None = None,
        *,
        timeout: float = 30.0,
        marks: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json", CSRF_HEADER: "1", **(marks or {})}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = client.request(method, BASE + path, json=body, headers=headers)
        if response.status_code >= 400:
            try:
                answer = response.json()
            except ValueError:
                answer = {}
            raise ServerRefused(
                str(answer.get("error") or f"The server answered {response.status_code}."),
                status=response.status_code,
                code=str(answer.get("code") or ""),
            )
        return response.json() if response.content else {}

    monkeypatch.setattr(cli_remote, "call_server", fake_call_server)
    return client


@pytest.fixture(autouse=True)
def clean_remote_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run every test outside any `.foreman/` worktree with no database address or leaked tokens."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FOREMAN_DB", raising=False)
    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    monkeypatch.delenv("FOREMAN_TOKEN", raising=False)
    monkeypatch.delenv("FOREMAN_SERVER", raising=False)
    monkeypatch.delenv("FOREMAN_DASHBOARD_URL", raising=False)
    credentials_path().unlink(missing_ok=True)
    yield
    credentials_path().unlink(missing_ok=True)


def _setup_workspace(database: str, tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada", administrator=True)
        bob = _person(store, "bob")
        eve = _person(store, "eve")
        ada_mut = Mutations(store, via="tests", person=ada)
        alpha = ada_mut.register_project(
            name="Alpha",
            repo_path=str(repo),
            workflow_id="development",
            settings={"labels": {"backend": "Backend work"}},
        )
        beta = ada_mut.register_project(name="Beta", repo_path=str(repo), workflow_id="development")
        ada_mut.add_member(alpha, "bob", "member")
        sprint = ada_mut.create_sprint(alpha, title="Sprint 1", goal="Ship remote CLI")
        ada_mut.transition_sprint(sprint, "active")
        beta_sprint = ada_mut.create_sprint(beta, title="Secret Sprint", goal="Private")
        beta_task = ada_mut.add_task(beta_sprint, title="Secret Beta Task")
        ada_token = _cli_token(store, ada)
        bob_token = _cli_token(store, bob)
        eve_token = _cli_token(store, eve)
        bob_script = people.create_personal_token(store, bob, name="ci-script").secret
    return {
        "ada": ada,
        "bob": bob,
        "eve": eve,
        "alpha": alpha,
        "beta": beta,
        "sprint": sprint,
        "beta_task": beta_task,
        "ada_token": ada_token,
        "bob_token": bob_token,
        "eve_token": eve_token,
        "bob_script": bob_script,
    }


def _sign_in(token: str, login: str = "ada") -> None:
    write_credentials(Credentials(server="https://foreman.example", token=token, login=login))


# --- Core workflow commands with NO database address ---------------------------


def test_core_project_sprint_backlog_task_and_monitoring_over_api(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"], "ada")
    alpha = env["alpha"]
    sprint = env["sprint"]

    # Projects, project detail, and status
    assert main(["projects", "--json"]) == 0
    projects_json = json.loads(capsys.readouterr().out)
    assert {p["id"] for p in projects_json["projects"]} == {alpha.id, env["beta"].id}

    assert main(["project", alpha.id]) == 0
    assert f"Project: {alpha.id} | Alpha" in capsys.readouterr().out

    assert main(["status", "--json"]) == 0
    status_json = json.loads(capsys.readouterr().out)
    assert status_json["projects"] == 2
    assert status_json["active_sprints"] == 1

    # Config read, non-host-level update, and ADR-0017 host-level refusal
    assert main(["config", alpha.id]) == 0
    assert "Config" in capsys.readouterr().out

    assert main(["config", alpha.id, "--set", "parallel_tasks=2"]) == 0
    assert "Changed: parallel_tasks=2" in capsys.readouterr().out

    assert main(["config", alpha.id, "--set", "worktree_root=/tmp/nope"]) == 1
    assert "worktree_root" in capsys.readouterr().err

    # Sprint add, list, activate
    assert main(["sprint", "add", alpha.id, "--title", "Sprint 2", "--goal", "Next"]) == 0
    assert "Created sprint" in capsys.readouterr().out

    assert main(["sprint", "list", alpha.id, "--json"]) == 0
    sprints_json = json.loads(capsys.readouterr().out)
    assert len(sprints_json["sprints"]) == 2

    # Backlog add, list, accept, plan, unplan, decline
    assert main(["backlog", "add", alpha.id, "--title", "Remote filed item", "--accept"]) == 0
    out = capsys.readouterr().out
    assert "Filed task into the backlog" in out

    assert main(["backlog", "list", alpha.id, "--json"]) == 0
    backlog_json = json.loads(capsys.readouterr().out)
    assert len(backlog_json["tasks"]) == 1
    backlog_key = backlog_json["tasks"][0]["task_key"]

    assert main(["backlog", "plan", alpha.id, backlog_key, "--sprint", sprint.id]) == 0
    assert "Planned 1 task(s)" in capsys.readouterr().out

    assert main(["backlog", "unplan", backlog_key]) == 0
    assert "Moved task back to the backlog" in capsys.readouterr().out

    assert main(["backlog", "decline", backlog_key, "--reason", "Not needed"]) == 0
    assert "Declined task" in capsys.readouterr().out

    # Task add, list, show by key, timeline by key, edit, override, lifecycle
    assert main(
        ["task", "add", alpha.id, "--title", "API task", "--criteria", "Works over HTTP"]
    ) == 0
    assert "Created task" in capsys.readouterr().out

    assert main(["task", "list", alpha.id, "--json"]) == 0
    tasks_json = json.loads(capsys.readouterr().out)
    assert len(tasks_json["tasks"]) == 1
    task_key = tasks_json["tasks"][0]["key"]

    assert main(["task", "show", task_key]) == 0
    assert "API task" in capsys.readouterr().out

    assert main(["task", "timeline", task_key, "--json"]) == 0
    timeline_json = json.loads(capsys.readouterr().out)
    assert timeline_json["task"]["task_key"] == task_key

    assert main(["task", "edit", task_key, "--title", "API task renamed", "--label", "backend"]) == 0
    assert "API task renamed" in capsys.readouterr().out

    assert main(["task", "override", task_key, "--gate", "merge_approval=auto"]) == 0
    assert "merge_approval" in capsys.readouterr().out

    assert main(["task", "responsible", task_key, "bob"]) == 0
    assert "Responsible: bob" in capsys.readouterr().out

    assert main(["task", "block", task_key, "--reason", "Waiting on spec"]) == 0
    assert "Blocked task" in capsys.readouterr().out

    assert main(["task", "scope", task_key, "project"]) == 0
    assert "Scope: project" in capsys.readouterr().out

    assert main(["task", "unblock", task_key]) == 0
    assert "Unblocked task" in capsys.readouterr().out

    # Holds: pause / resume / block / unblock
    assert main(["pause", alpha.id, "--task", task_key]) == 0
    assert "Paused:" in capsys.readouterr().out

    assert main(["resume", alpha.id, "--task", task_key]) == 0
    assert "Resumed:" in capsys.readouterr().out

    assert main(["block", alpha.id, "--sprint", sprint.id, "--reason", "Freeze"]) == 0
    assert "Blocked sprint" in capsys.readouterr().out

    assert main(["unblock", alpha.id, "--sprint", sprint.id]) == 0
    assert "Unblocked sprint" in capsys.readouterr().out

    # Monitoring views: board, cost, history, outcomes, watch
    assert main(["board", alpha.id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint"]["id"] == sprint.id

    assert main(["cost", alpha.id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["project"]["id"] == alpha.id

    assert main(["history", task_key, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["task"]["task_key"] == task_key

    assert main(["outcomes", alpha.id, "--json"]) == 0
    assert "tasks" in json.loads(capsys.readouterr().out)

    assert main(["watch", alpha.id, "--idle-timeout", "0"]) == 0
    assert "Watch" in capsys.readouterr().out

    # Task done -> reopen -> cancel
    assert main(["task", "done", task_key, "--reason", "Completed by hand"]) == 0
    assert "Marked task done" in capsys.readouterr().out

    assert main(["task", "reopen", task_key]) == 0
    assert "Reopened task" in capsys.readouterr().out

    assert main(["task", "cancel", task_key]) == 0
    assert "Cancelled task" in capsys.readouterr().out


# --- Findings, notes, proposals, engine, tokens, members, users, notify, definitions, workers, resources, gateway ---


def test_secondary_cli_commands_over_api(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"], "ada")
    alpha = env["alpha"]

    # Findings
    assert main(
        ["finding", "add", alpha.id, "--title", "Race on close", "--severity", "S2", "--json"]
    ) == 0
    fkey = json.loads(capsys.readouterr().out)["finding"]["finding_key"]

    assert main(["finding", "list", alpha.id, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["findings"]) == 1

    assert main(["finding", "show", fkey, "--project", alpha.id]) == 0
    assert "Race on close" in capsys.readouterr().out

    assert main(["finding", "severity", fkey, "S1", "--project", alpha.id]) == 0
    assert "Corrected the severity" in capsys.readouterr().out

    assert main(["finding", "decline", fkey, "--reason", "Wontfix", "--project", alpha.id]) == 0
    assert "Declined finding" in capsys.readouterr().out

    assert main(["finding", "undo", fkey, "--project", alpha.id]) == 0
    assert "Undid the decision" in capsys.readouterr().out

    assert main(["finding", "accept", fkey, "--project", alpha.id]) == 0
    assert "Accepted 1 finding(s)" in capsys.readouterr().out

    assert main(["finding", "escapes", alpha.id, "--json"]) == 0
    assert "escapes" in json.loads(capsys.readouterr().out)

    # Notes
    assert main(["note", "add", alpha.id, "--text", "When migrating, stop workers first", "--json"]) == 0
    nkey = json.loads(capsys.readouterr().out)["note"]["note_key"]

    assert main(["note", "list", alpha.id, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["notes"]) == 1

    assert main(["note", "show", nkey, "--project", alpha.id]) == 0
    assert "stop workers first" in capsys.readouterr().out

    assert main(["note", "discard", nkey, "--reason", "No longer applies", "--project", alpha.id]) == 0
    assert "Discarded" in capsys.readouterr().out

    # Proposals
    doc = tmp_path / "proposal.json"
    doc.write_text(
        json.dumps(
            {
                "reason": "File a follow-up",
                "operations": [{"kind": "file_task", "title": "Proposed task"}],
            }
        ),
        encoding="utf-8",
    )
    assert main(["proposal", "create", alpha.id, "--json", str(doc), "--print-json"]) == 0
    pid = json.loads(capsys.readouterr().out)["id"]

    assert main(["proposal", "list", alpha.id, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["proposals"]) == 1

    assert main(["proposal", "show", pid]) == 0
    assert "File a follow-up" in capsys.readouterr().out

    assert main(["proposal", "decline", pid]) == 0
    assert "declined" in capsys.readouterr().out

    # Engine status & commands
    assert main(["engine", "status", alpha.id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["project_id"] == alpha.id

    # No engine running: retry is refused cleanly via API
    assert main(["engine", "retry", alpha.id]) == 1
    assert "not running" in capsys.readouterr().err.lower()

    # Worktrees
    assert main(["worktree", "list", alpha.id, "--json"]) == 0
    assert "worktrees" in json.loads(capsys.readouterr().out)

    # Project API tokens
    assert main(["token", "create", alpha.id, "--name", "ci"]) == 0
    assert "API token created" in capsys.readouterr().out

    assert main(["token", "list", alpha.id, "--json"]) == 0
    toks = json.loads(capsys.readouterr().out)["tokens"]
    assert len(toks) == 1

    assert main(["token", "revoke", alpha.id, toks[0]["id"]]) == 0
    assert "API token revoked" in capsys.readouterr().out

    # Project members
    assert main(["member", "list", alpha.id, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["members"]) == 2

    assert main(["member", "add", alpha.id, "eve"]) == 0
    assert "eve: a member of" in capsys.readouterr().out

    assert main(["member", "role", alpha.id, "eve", "owner"]) == 0
    assert "eve: now an owner of" in capsys.readouterr().out

    assert main(["member", "remove", alpha.id, "eve"]) == 0
    assert "eve: removed from" in capsys.readouterr().out

    # Users (administrator)
    assert main(["user", "list", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["people"]) == 3

    assert main(["user", "add", "grace", "--name", "Grace Hopper"]) == 0
    assert "Person added" in capsys.readouterr().out

    assert main(["user", "disable", "grace"]) == 0
    assert "grace: disabled" in capsys.readouterr().out

    assert main(["user", "enable", "grace"]) == 0
    assert "grace: enabled" in capsys.readouterr().out

    assert main(["user", "administrator", "grace"]) == 0
    assert "grace: an administrator" in capsys.readouterr().out

    assert main(["user", "administrator", "grace", "--remove"]) == 0
    assert "grace: no longer an administrator" in capsys.readouterr().out

    assert main(["user", "reset", "grace"]) == 0
    assert "Password reset for grace" in capsys.readouterr().out

    # Notifications
    assert main(
        ["notify", "add", alpha.id, "--name", "ops", "--url", "https://hooks.example.org/notify"]
    ) == 0
    assert "Notification destination added" in capsys.readouterr().out

    assert main(["notify", "list", alpha.id, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["channels"]) == 1

    assert main(["notify", "deliveries", alpha.id, "--json"]) == 0
    assert "deliveries" in json.loads(capsys.readouterr().out)

    assert main(["notify", "remove", alpha.id, "ops"]) == 0
    assert "Notification destination removed" in capsys.readouterr().out

    # Definitions
    assert main(["role", "list", alpha.id, "--json"]) == 0
    assert any(r["id"] == "developer" for r in json.loads(capsys.readouterr().out)["roles"])

    assert main(["role", "show", alpha.id, "developer"]) == 0
    assert "[role]" in capsys.readouterr().out

    assert main(["workflow", "list", alpha.id, "--json"]) == 0
    assert any(w["id"] == "development" for w in json.loads(capsys.readouterr().out)["workflows"])

    # A workflow the server warns about is saved, and the warning is printed (FOR-371)
    text = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")
    text = text.replace('id = "development"', 'id = "plain"', 1)
    text = text.replace(
        '[[transitions]]\nfrom = "test"\ntrigger = "completion:conflict"\nto = "develop"\ncarry_output = true\n', ""
    )
    (tmp_path / "plain.toml").write_text(text, encoding="utf-8")
    assert main(["workflow", "set", alpha.id, "--file", str(tmp_path / "plain.toml")]) == 0
    said = capsys.readouterr()
    assert "Saved workflow plain" in said.out
    assert "Warning: Step 'test' (_builtin:run_tests) has no route for a conflict" in said.err
    assert main(["workflow", "show", alpha.id, "plain"]) == 0
    assert "Warning: Step 'test'" in capsys.readouterr().err

    # Workers
    assert main(["worker", "add", "win-box", "--label", "windows", "--project", alpha.id]) == 0
    assert "Worker added" in capsys.readouterr().out

    # Host-level worker resources refused over API (ADR-0017)
    assert main(["worker", "add", "bad-box", "--resource", "gpu=1"]) == 1
    assert "host-level" in capsys.readouterr().err

    assert main(["worker", "list", "--json"]) == 0
    assert any(w["name"] == "win-box" for w in json.loads(capsys.readouterr().out)["workers"])

    assert main(["worker", "revoke", "win-box"]) == 0
    assert "Worker revoked" in capsys.readouterr().out

    # Resources & Gateway
    assert main(["resource", "list", "--project", alpha.id, "--json"]) == 0
    assert "resources" in json.loads(capsys.readouterr().out)

    assert main(["resource", "show", "merge", "--project", alpha.id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resource"]["name"] == "merge"

    assert main(["gateway", "status", "--json"]) == 0
    assert "providers" in json.loads(capsys.readouterr().out)

    assert main(["gateway", "usage", "--json"]) == 0
    assert "usage" in json.loads(capsys.readouterr().out)


# --- Visibility, role checks, token rules, and isolation -----------------------


def test_remote_cli_enforces_visibility_and_roles(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    _sign_in(env["bob_token"], "bob")

    # Bob is only in Alpha: never sees Beta in projects or status
    assert main(["projects", "--json"]) == 0
    assert [p["id"] for p in json.loads(capsys.readouterr().out)["projects"]] == [env["alpha"].id]

    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["projects"] == 1

    # Bob cannot read Beta's task by id or by task key
    assert main(["task", "show", env["beta_task"].task_key]) == 1
    assert "not found" in capsys.readouterr().err.lower()

    # Bob is a member, not an owner or administrator
    assert main(["member", "add", env["alpha"].id, "eve"]) == 1
    assert "owner" in capsys.readouterr().err.lower()

    assert main(["user", "list"]) == 1
    assert "administrator" in capsys.readouterr().err.lower()

    assert main(["worker", "list"]) == 1
    assert "administrator" in capsys.readouterr().err.lower()


def test_revoked_sign_in_tells_person_to_login_again(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    _sign_in("fmp_revoked_or_expired", "bob")

    assert main(["projects"]) == 1
    err = capsys.readouterr().err
    assert "foreman login" in err


def test_script_token_in_env_works_remotely_and_cannot_decide_gates(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    monkeypatch.setenv("FOREMAN_TOKEN", env["bob_script"])
    monkeypatch.setenv("FOREMAN_SERVER", "https://foreman.example")

    assert main(["projects", "--json"]) == 0
    assert [p["id"] for p in json.loads(capsys.readouterr().out)["projects"]] == [env["alpha"].id]

    # Put a task in Alpha at a human gate and verify the script token cannot approve it.
    with ForemanStore(database) as store:
        task = Mutations(store, via="tests", person=env["ada"]).add_task(
            env["sprint"], title="Needs approval"
        )
        Mutations(store, via="tests", person=env["ada"]).block_task(task, "Waiting at gate")
    capsys.readouterr()
    assert main(["approve", task.id]) == 1
    err = capsys.readouterr().err.lower()
    assert "token" in err or "not" in err


def test_worktree_and_manager_turn_never_use_credentials_file(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"], "ada")

    # Inside `.foreman/worktrees/FOR-1`: refuses to use credentials.toml
    wt = tmp_path / ".foreman" / "worktrees" / "FOR-1"
    wt.mkdir(parents=True)
    monkeypatch.chdir(wt)
    assert main(["projects"]) == 1
    assert "worktree or sandbox" in capsys.readouterr().err

    # A turn of the dashboard's manager: refuses to use credentials.toml
    monkeypatch.chdir(tmp_path)
    args = type("Args", (), {"db": None})()
    monkeypatch.setenv("FOREMAN_MANAGER_SESSION", env["alpha"].id)
    monkeypatch.setenv("FOREMAN_MANAGER_TURN", "turn-1")
    assert cli_remote.resolve_api_client(args) is None

    # A terminal a person marked themselves uses it, and says what it is with every request.
    monkeypatch.delenv("FOREMAN_MANAGER_TURN")
    assert cli_remote.resolve_api_client(args).manager_of == env["alpha"].id


@pytest.mark.parametrize(
    "command",
    [
        "db version",
        "run alpha",
        "serve alpha",
        "dashboard",
        "service install alpha --print",
        "init repo --name Alpha --spec SPEC.md",
        "changelog alpha",
        "copies alpha",
        "resource add gpu",
        "resource change gpu --made-by-me",
        "resource confirm gpu --project alpha",
        "resource max-parallel-steps codex",
        "worker change laptop",
    ],
)
def test_server_only_command_refuses_without_database_even_when_signed_in(
    command: str, database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"], "ada")

    assert main(command.split()) == 1
    err = capsys.readouterr().err
    assert "No database is set up" in err
    assert "run only there" in err
    assert "Traceback" not in err


# --- Real TCP HTTP server end-to-end (no monkeypatching of call_server) --------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_http_end_to_end_without_database_address(
    database: str, tmp_path: Path, capsys
) -> None:
    env = _setup_workspace(database, tmp_path)
    port = _free_port()
    app = create_dashboard_app(database)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "uvicorn server failed to start"

        write_credentials(
            Credentials(server=f"http://127.0.0.1:{port}", token=env["ada_token"], login="ada")
        )
        assert main(["projects", "--json"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert env["alpha"].id in {p["id"] for p in listed["projects"]}

        assert main(["backlog", "add", env["alpha"].id, "--title", "Over real TCP"]) == 0
        assert "Over real TCP" in capsys.readouterr().out

        assert main(["backlog", "list", env["alpha"].id, "--json"]) == 0
        key = json.loads(capsys.readouterr().out)["tasks"][0]["task_key"]

        assert main(["task", "show", key, "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["task"]["title"] == "Over real TCP"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

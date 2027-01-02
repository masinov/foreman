"""The manager put in charge, from the command line, the API, the dashboard's chat and a terminal (ADR manager-in-charge)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from foreman.api.sessions import CSRF_HEADER
from foreman.cli import main
from foreman.domain.actors import person_actor
from foreman.domain.mandates import MANAGER_ACTOR
from foreman.domain.models import Task
from foreman.domain.on_a_copy import COPY_REFUSAL
from foreman.manager import agent as meta_agent
from foreman.manager.proposals import MANAGER_SESSION_HEADER
from foreman.mutations import Mutations
from foreman.store import ForemanStore
from foreman.store.session_login import make_session_login
from copy_support import copies
from test_cli_api import BASE, _mount_app, _setup_workspace, _sign_in, clean_remote_env  # noqa: F401
from test_task_responsible import _person


@pytest.fixture
def env(database: str, tmp_path: Path) -> dict[str, Any]:
    made = _setup_workspace(database, tmp_path)
    with ForemanStore(database) as store:
        store.save_task(
            Task(id="t1", sprint_id=made["sprint"].id, project_id=made["alpha"].id, title="T1", status="todo")
        )
    return made


def _charge(env: dict[str, Any], *extra: str) -> list[str]:
    return [
        "manager", "charge", env["alpha"].id, "--goal", "Ship the importer.", "--sprint", env["sprint"].id,
        "--until", "finished", "--daily-limit", "20", *extra,
    ]


def _proposal(tmp_path: Path, *operations: dict, reason: str = "The importer needs it first.") -> str:
    path = tmp_path / "proposal.json"
    path.write_text(json.dumps({"reason": reason, "operations": list(operations)}), encoding="utf-8")
    return str(path)


EDIT = {"kind": "edit_task", "task_id": "t1", "priority": 6}
CANCEL = {"kind": "cancel_task", "task_id": "t1"}


# --- Giving, showing, changing and ending it -----------------------------------


@pytest.mark.parametrize("where", ["api", "database"])
def test_an_administrator_gives_shows_changes_and_ends_it(where, env, database, monkeypatch, capsys) -> None:
    _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"])
    if where == "database":
        monkeypatch.setenv("FOREMAN_DB", database)
    alpha = env["alpha"].id

    assert main(["manager", "show", alpha]) == 0
    assert "not in charge" in capsys.readouterr().out
    assert main(_charge(env)) == 0
    said = capsys.readouterr().out
    for words in ("The manager is in charge", "Ship the importer.", "Sprint 1", "$20.00", "Given by: ada", "Spent today: $0.00"):
        assert words in said, said
    assert main(["manager", "change", alpha, "--daily-limit", "35"]) == 0
    assert "$35.00" in capsys.readouterr().out
    assert main(_charge(env)) == 1
    assert "already in charge" in capsys.readouterr().err
    assert main(["manager", "end", alpha, "--reason", "Enough."]) == 0
    assert "Ended by: ada" in capsys.readouterr().out
    assert main(["manager", "end", alpha]) == 1
    assert "not in charge" in capsys.readouterr().err
    with ForemanStore(database) as store:
        (mandate,) = store.list_mandates(alpha)
        assert mandate.given_by == person_actor(env["ada"].id)
        assert (mandate.ended_kind, mandate.ended_why) == ("person", "Enough.")


@pytest.mark.parametrize("where", ["api", "database"])
def test_a_member_is_refused(where, env, database, monkeypatch, capsys) -> None:
    _mount_app(database, monkeypatch)
    _sign_in(env["bob_token"], "bob")
    if where == "database":
        monkeypatch.setenv("FOREMAN_DB", database)
    assert main(_charge(env)) == 1
    assert "Only an owner of the project or an administrator can put the manager in charge" in capsys.readouterr().err
    with ForemanStore(database) as store:
        Mutations(store, via="tests", person=env["ada"]).give_mandate(
            env["alpha"], goal="G", sprint_ids=[env["sprint"].id], until="finished", daily_limit_usd=5
        )
    alpha = env["alpha"].id
    assert main(["manager", "change", alpha, "--daily-limit", "500"]) == 1
    assert main(["manager", "end", alpha]) == 1
    assert main(["manager", "show", alpha]) == 0
    assert "$5.00" in capsys.readouterr().out


def test_with_nobody_signed_in_the_server_terminal_cannot_give_one(env, database, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FOREMAN_DB", database)
    assert main(_charge(env)) == 1
    assert "Sign in first" in capsys.readouterr().err


def test_a_script_reads_it_and_does_not_give_or_end_it(env, database, monkeypatch) -> None:
    client = _mount_app(database, monkeypatch)
    with ForemanStore(database) as store:
        from foreman.mutations import people

        script = people.create_personal_token(store, env["ada"], name="script").secret
    headers = {"Authorization": f"Bearer {script}"}
    url = f"{BASE}/projects/{env['alpha'].id}/mandate"
    wanted = {"goal": "G", "sprint_ids": [env["sprint"].id], "until": "finished", "daily_limit_usd": 5}
    assert client.get(url, headers=headers).json()["in_charge"] is False
    assert client.post(url, json=wanted, headers=headers).status_code == 403


def test_a_manager_session_is_refused_by_the_command_and_by_the_api(env, database, monkeypatch, capsys) -> None:
    client = _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"])
    alpha = env["alpha"].id
    monkeypatch.setenv("FOREMAN_MANAGER_SESSION", alpha)
    for command in (_charge(env), ["manager", "change", alpha, "--daily-limit", "9"], ["manager", "end", alpha], ["manager", "shell", alpha]):
        assert main(command) == 1
        assert "refused" in capsys.readouterr().err
    assert main(["manager", "show", alpha]) == 0
    headers = {"Authorization": f"Bearer {env['ada_token']}", MANAGER_SESSION_HEADER: alpha, CSRF_HEADER: "1"}
    url = f"{BASE}/projects/{alpha}"
    for method, path, body in (
        ("POST", f"{url}/mandate", {"goal": "G", "sprint_ids": [env["sprint"].id], "until": "finished", "daily_limit_usd": 5}),
        ("PATCH", f"{url}/mandate", {"daily_limit_usd": 9}),
        ("POST", f"{url}/mandate/end", {}),
        ("PATCH", f"{BASE}/projects/{alpha}", {"name": "Mine"}),
        ("POST", f"{BASE}/tasks/t1/cancel", {}),
        ("POST", f"{BASE}/projects/{env['beta'].id}/proposals", {"reason": "x", "operations": [EDIT]}),
    ):
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.status_code == 403, (path, answer.text)
        assert "manager cannot change project state itself" in answer.json()["error"]


# --- From a terminal -----------------------------------------------------------


@pytest.mark.parametrize("where", ["api", "database"])
def test_a_terminal_marked_as_the_managers_works_under_the_mandate(
    where, env, database, tmp_path, monkeypatch, capsys
) -> None:
    _mount_app(database, monkeypatch)
    _sign_in(env["ada_token"])
    if where == "database":
        monkeypatch.setenv("FOREMAN_DB", database)
    alpha = env["alpha"].id
    assert main(["manager", "shell", alpha, "--print"]) == 0
    line = capsys.readouterr().out.strip()
    assert line == f"export FOREMAN_MANAGER_SESSION={alpha}"

    # Without a mandate it proposes, and a person confirms.
    name, value = line.removeprefix("export ").split("=")
    monkeypatch.setenv(name, value)
    assert main(["proposal", "create", alpha, "--json", _proposal(tmp_path, EDIT)]) == 0
    assert "Nothing changes until a user confirms it" in capsys.readouterr().out
    monkeypatch.delenv(name)
    assert main(_charge(env)) == 0
    monkeypatch.setenv(name, value)
    capsys.readouterr()

    assert main(["proposal", "create", alpha, "--json", _proposal(tmp_path, EDIT)]) == 0
    assert "Applied at once: the manager is in charge" in capsys.readouterr().out
    assert main(["proposal", "create", alpha, "--json", _proposal(tmp_path, {**EDIT, "priority": 9}, CANCEL)]) == 0
    said = capsys.readouterr().out
    assert "Nothing was applied. It waits for a person because of operation 2 (cancel a task): Cancelling a task asks a person." in said

    with ForemanStore(database) as store:
        assert (store.get_task("t1").priority, store.get_task("t1").status) == (6, "todo")
        mandate = store.running_mandate(alpha)
        (decision,) = store.list_mandate_decisions(mandate.id)
        assert decision.why == "The importer needs it first."
        proposal = store.get_proposal(decision.proposal_id)
        assert (proposal.proposed_by, proposal.decided_by, proposal.mandate_id) == ("manager", MANAGER_ACTOR, mandate.id)
        assert proposal.on_behalf_of == env["ada"].id
    assert main(["manager", "show", alpha]) == 0
    assert "Set the priority of" in capsys.readouterr().out


def test_the_shell_command_starts_a_marked_shell(env, database, monkeypatch, tmp_path, capfd) -> None:
    monkeypatch.setenv("FOREMAN_DB", database)
    shell = tmp_path / "sh"
    shell.write_text("#!/bin/sh\necho \"marked: $FOREMAN_MANAGER_SESSION\"\nexit 4\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    assert main(["manager", "shell", env["alpha"].id]) == 4
    shown = capfd.readouterr()
    assert f"marked: {env['alpha'].id}" in shown.out
    assert "is the manager session of" in shown.err
    assert main(["manager", "shell", "nowhere"]) == 1


def test_on_a_copy_of_the_database_the_shell_starts_nobody(env, database, postgres_server, monkeypatch, tmp_path, capfd) -> None:
    shell = tmp_path / "sh"
    shell.write_text("#!/bin/sh\necho started\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    with ForemanStore(database) as store, copies(postgres_server, tmp_path, migrated=True) as make:
        monkeypatch.setenv("FOREMAN_DB", make(store))
        assert main(["manager", "shell", env["alpha"].id]) != 0
    shown = capfd.readouterr()
    assert COPY_REFUSAL in shown.out + shown.err
    assert "started" not in shown.out


# --- The dashboard's chat ------------------------------------------------------


def _turn(database: str, project, monkeypatch, run) -> list[dict]:
    monkeypatch.setattr(meta_agent.shutil, "which", lambda _exe: "/usr/bin/claude")
    monkeypatch.setattr(meta_agent, "_run_claude", run)
    monkeypatch.setattr(meta_agent, "PROPOSAL_TICK_SECONDS", 0.05)

    async def drain() -> list[dict]:
        stream = meta_agent.process_message(
            project.id, "go on", open_store=lambda: ForemanStore(database), project=project
        )
        return [json.loads(line) async for line in stream]

    return asyncio.run(drain())


def test_the_chats_manager_is_told_at_once_and_its_cost_is_kept(
    createrole_server, served_address, tmp_path, monkeypatch
) -> None:
    """The turn's own login settles nothing: the server does, while the command that proposed waits."""

    with ForemanStore(served_address) as store:
        store.initialize()
        ada = _person(store, "ada", administrator=True)
        by_ada = Mutations(store, via="tests", person=ada)
        project = by_ada.register_project(name="Alpha", repo_path=str(tmp_path), workflow_id="development")
        sprint = by_ada.transition_sprint(by_ada.create_sprint(project, title="Sprint 1"), "active")
        store.save_task(Task(id="t1", sprint_id=sprint.id, project_id=project.id, title="T1", status="todo"))
        by_ada.give_mandate(project, goal="Ship it.", sprint_ids=[sprint.id], until="finished", daily_limit_usd=9)
    said: list[str] = []
    prompts: list[str] = []

    async def _run_claude(session_id, prompt, *, repo_path, executable, model, env=None):
        import contextlib
        import io

        prompts.append(prompt)
        yield {"type": "text_delta", "text": "Looking."}

        def command() -> None:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                for operations in ((EDIT,), (CANCEL,)):
                    assert main(["proposal", "create", project.id, "--json", _proposal(tmp_path, *operations)]) == 0
                assert main(["manager", "show", project.id]) == 0
            said.append(out.getvalue())

        with monkeypatch.context() as patched:
            for name, value in env.items():
                patched.setenv(name, value)
            # No event is read while its command runs, as with the real program.
            await asyncio.to_thread(command)
        yield {"type": "cost", "total_usd": 0.75, "session_id": "c1"}
        yield {"type": "session", "session_id": "c1"}

    started = time.monotonic()
    events = _turn(served_address, project, monkeypatch, _run_claude)
    assert time.monotonic() - started < 18, "the command waited for an answer that never came"
    assert "You are in charge of this project" in prompts[0]
    assert "Applied at once: the manager is in charge" in said[0]
    assert "operation 1 (cancel a task)" in said[0]
    assert "The manager is in charge of" in said[0]
    proposals = [event for event in events if event["type"] == "proposal"]
    assert [event.get("settled", False) for event in proposals] == [True, False]
    with ForemanStore(served_address) as store:
        assert (store.get_task("t1").priority, store.get_task("t1").status) == (6, "todo")
        assert store.manager_spend_since("2020-01-01T00:00:00Z", projects=[project.id]) == 0.75


def test_a_turns_login_reads_its_mandate_and_cannot_write_it(createrole_server, served_address, tmp_path) -> None:
    with ForemanStore(served_address) as store:
        store.initialize()
        ada = _person(store, "ada", administrator=True)
        by_ada = Mutations(store, via="tests", person=ada)
        project = by_ada.register_project(name="Alpha", repo_path=str(tmp_path), workflow_id="development")
        sprint = by_ada.create_sprint(project, title="Sprint 1")
        by_ada.give_mandate(project, goal="Ship it.", sprint_ids=[sprint.id], until="finished", daily_limit_usd=9)
    login = make_session_login(served_address)
    try:
        with ForemanStore(login.location) as session:
            mandate = session.running_mandate(project.id)
            mandate.daily_limit_usd = 900
            with pytest.raises(Exception, match="permission denied"):
                session.save_mandate(mandate)
    finally:
        login.drop()


def test_the_cost_is_read_from_the_programs_result_line(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    lines = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Hi"}]}},
        {"type": "result", "session_id": "c9", "total_cost_usd": 0.42, "is_error": True, "result": "Overloaded"},
    ]
    fake.write_text("#!/bin/sh\ncat > /dev/null\n" + "".join(f"echo '{json.dumps(line)}'\n" for line in lines), encoding="utf-8")
    fake.chmod(0o755)

    async def read() -> list[dict]:
        return [
            event
            async for event in meta_agent._run_claude(None, "x", repo_path=str(tmp_path), executable=str(fake), model=None)
        ]

    events = asyncio.run(read())
    assert {"type": "cost", "total_usd": 0.42, "session_id": "c9"} in events
    assert events[-1]["type"] == "error"


def test_a_turn_that_is_cut_while_nothing_is_said_ends_its_program() -> None:
    ended = threading.Event()

    async def silent():
        try:
            await asyncio.sleep(60)
            yield {}
        finally:
            ended.set()

    async def cut() -> None:
        ticks = meta_agent._with_ticks(silent(), 0.01)
        assert await anext(ticks) is None
        await ticks.aclose()

    asyncio.run(cut())
    assert ended.is_set()

"""A person's tokens, the command line's sign-in, and who a command acts as (ADR-0050 section 5)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE
from foreman.cli import main
from foreman.cli import session as cli_session
from foreman.domain import people as rules
from foreman.domain.actors import person_actor
from foreman.domain.credentials import Credentials, credentials_path, read_credentials, write_credentials
from foreman.mutations import MutationError, Mutations, NotAllowed, people
from foreman.store import ForemanStore
from foreman.store.review_copy import TABLES_EMPTIED_IN_A_COPY
from foreman.store.session_login import UNREADABLE_TABLES

BASE = "/api/v1"
PASSWORD = "correct horse battery"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _person(store: ForemanStore, login: str, *, administrator: bool = False):
    issued = people.add_person(
        store, login=login, name=login.title(), administrator=administrator, actor="tests"
    )
    people.set_password_with_link(store, issued.secret, PASSWORD)
    return store.get_person_by_login(login)


def _browser(database: str, login: str) -> TestClient:
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    with ForemanStore(database) as store:
        secret = people.sign_in(store, login, PASSWORD).secret
    client.cookies.set(SESSION_COOKIE, secret)
    client.headers[CSRF_HEADER] = "1"
    return client


def _script(database: str, secret: str) -> TestClient:
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    client.headers["Authorization"] = f"Bearer {secret}"
    return client


@pytest.fixture(autouse=True)
def no_sign_in_left_behind():
    yield
    credentials_path().unlink(missing_ok=True)


# --- A person's tokens ---------------------------------------------------------


def test_a_token_is_shown_once_and_kept_as_a_hash(store: ForemanStore) -> None:
    ada = _person(store, "ada")

    issued = people.create_personal_token(store, ada, name="  nightly   report ", now=lambda: NOW)

    assert issued.secret.startswith(rules.PERSONAL_TOKEN_PREFIX)
    assert (issued.token.name, issued.token.kind) == ("nightly report", "personal")
    assert issued.token.token_hash == rules.hash_secret(issued.secret)
    assert rules.instant_of(issued.token.expires_at) == NOW + timedelta(days=90)
    assert people.holder_of_token(store, issued.secret, now=lambda: NOW).person.id == ada.id


@pytest.mark.parametrize("name,days", [("", 30), ("ok", 0), ("ok", 366), ("ok", True)])
def test_a_token_needs_a_name_and_a_life_of_a_year_at_most(store: ForemanStore, name, days) -> None:
    with pytest.raises(MutationError):
        people.create_personal_token(store, _person(store, "ada"), name=name, expires_in_days=days)


def test_a_token_ends_when_it_expires_is_revoked_or_its_person_is_disabled(store: ForemanStore) -> None:
    ada = _person(store, "ada")
    _person(store, "root", administrator=True)
    short = people.create_personal_token(store, ada, name="short", expires_in_days=1, now=lambda: NOW)
    revoked = people.create_personal_token(store, ada, name="revoked", now=lambda: NOW)
    kept = people.create_personal_token(store, ada, name="kept", now=lambda: NOW)

    people.revoke_personal_token(store, ada, revoked.token.id)
    later = NOW + timedelta(days=2)

    assert people.holder_of_token(store, short.secret, now=lambda: later) is None
    assert people.holder_of_token(store, revoked.secret, now=lambda: later) is None
    assert people.holder_of_token(store, kept.secret, now=lambda: later) is not None
    assert people.holder_of_token(store, "fmp_nothing") is None

    people.disable_person(store, "ada")
    people.enable_person(store, "ada")
    assert people.holder_of_token(store, kept.secret, now=lambda: later) is None


def test_another_persons_token_is_not_theirs_to_revoke(store: ForemanStore) -> None:
    ada, bob = _person(store, "ada"), _person(store, "bob")
    issued = people.create_personal_token(store, ada, name="mine")

    with pytest.raises(MutationError, match="no such token"):
        people.revoke_personal_token(store, bob, issued.token.id)


def test_the_tables_are_kept_from_agent_sessions_and_review_copies() -> None:
    for table in ("personal_tokens", "device_codes"):
        assert table in UNREADABLE_TABLES
        assert table in TABLES_EMPTIED_IN_A_COPY


# --- The device code -----------------------------------------------------------


def test_the_command_line_gets_its_token_once_a_person_approves(store: ForemanStore) -> None:
    ada = _person(store, "ada")
    started = people.start_device_sign_in(store, client_name="Command line on box", now=lambda: NOW)

    with pytest.raises(people.DevicePending):
        people.exchange_device_code(store, started.device_code, now=lambda: NOW)
    typed = started.code.user_code.lower().replace("-", " ")
    people.answer_device(store, typed, ada, approve=True, now=lambda: NOW)
    issued = people.exchange_device_code(store, started.device_code, now=lambda: NOW)

    assert (issued.token.kind, issued.token.name) == ("cli", "Command line on box")
    assert people.holder_of_token(store, issued.secret, now=lambda: NOW).person.id == ada.id
    # A code gives one token, and is answered once.
    with pytest.raises(people.DeviceRefused):
        people.exchange_device_code(store, started.device_code, now=lambda: NOW)
    with pytest.raises(people.DeviceRefused):
        people.answer_device(store, typed, ada, approve=True, now=lambda: NOW)


def test_a_refused_an_expired_and_an_unknown_code_give_nothing(store: ForemanStore) -> None:
    ada = _person(store, "ada")
    refused = people.start_device_sign_in(store, now=lambda: NOW)
    expired = people.start_device_sign_in(store, now=lambda: NOW)
    people.answer_device(store, refused.code.user_code, ada, approve=False, now=lambda: NOW)
    late = NOW + rules.DEVICE_CODE_LIFETIME + timedelta(seconds=1)

    with pytest.raises(people.DeviceRefused, match="refused"):
        people.exchange_device_code(store, refused.device_code, now=lambda: NOW)
    with pytest.raises(people.DeviceRefused, match="expired"):
        people.exchange_device_code(store, expired.device_code, now=lambda: late)
    with pytest.raises(people.DeviceRefused):
        people.answer_device(store, expired.code.user_code, ada, approve=True, now=lambda: late)
    with pytest.raises(people.DeviceRefused):
        people.exchange_device_code(store, "nothing", now=lambda: NOW)
    with pytest.raises(people.DeviceRefused):
        people.waiting_device(store, "ZZZZ-ZZZZ", now=lambda: NOW)


def test_only_so_many_codes_wait_at_once(store: ForemanStore) -> None:
    for _ in range(rules.MAX_PENDING_DEVICE_CODES):
        people.start_device_sign_in(store, now=lambda: NOW)

    with pytest.raises(MutationError, match="Too many"):
        people.start_device_sign_in(store, now=lambda: NOW)
    # Expired ones make room.
    people.start_device_sign_in(store, now=lambda: NOW + rules.DEVICE_CODE_LIFETIME)


def test_the_command_lines_sign_in_ends_with_the_password_and_a_scripts_token_stays(
    store: ForemanStore,
) -> None:
    ada = _person(store, "ada")
    started = people.start_device_sign_in(store)
    people.answer_device(store, started.code.user_code, ada, approve=True)
    cli = people.exchange_device_code(store, started.device_code)
    script = people.create_personal_token(store, ada, name="script")

    link = people.reset_password(store, "ada", actor="tests")
    people.set_password_with_link(store, link.secret, "another long password")

    assert people.holder_of_token(store, cli.secret) is None
    assert people.holder_of_token(store, script.secret) is not None


# --- The API -------------------------------------------------------------------


def test_a_token_signs_a_script_in_and_decides_no_gate(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        project = Mutations(store, via="tests", person=ada).register_project(
            name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
        )
        script = people.create_personal_token(store, ada, name="script")
        owner = Mutations(store, via="tests", person=ada)
        task = owner.add_task(owner.create_sprint(project, title="First"), title="Gated")
        with pytest.raises(NotAllowed, match="signed in, not through a token"):
            Mutations(store, via="api", person=ada, decides_gates=False).authorize_gate_decision(
                task, "approve"
            )
    client = _script(database, script.secret)

    assert client.get(f"{BASE}/session").json()["login"] == "ada"
    # No CSRF header is asked of a token: no browser sends one by itself.
    filed = client.post(f"{BASE}/projects/{project.id}/backlog", json={"title": "By a script"})
    assert filed.status_code < 300, filed.text
    with ForemanStore(database) as store:
        filed_task = store.get_task(filed.json()["id"])
    assert filed_task.created_by == person_actor(ada.id)

    # A token makes no other token and lets no command line in.
    assert client.post(f"{BASE}/session/tokens", json={"name": "more"}).status_code == 403
    assert client.post(f"{BASE}/auth/device/codes/ABCD-EFGH/approve").status_code == 403
    unknown = _script(database, "fmp_nothing").get(f"{BASE}/session")
    assert (unknown.status_code, unknown.json()["code"]) == (401, "unauthorized")
    # A person's token is not a project's: intake refuses it.
    intake = client.post(f"{BASE}/projects/{project.id}/intake", json={"title": "x"})
    assert intake.status_code == 401


def test_a_person_makes_lists_and_revokes_their_tokens_in_the_browser(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _person(store, "ada")
        _person(store, "bob")
    ada, bob = _browser(database, "ada"), _browser(database, "bob")

    made = ada.post(f"{BASE}/session/tokens", json={"name": "nightly", "expires_in_days": 7})
    assert made.status_code == 200 and made.json()["secret"].startswith("fmp_")
    listed = ada.get(f"{BASE}/session/tokens").json()["tokens"]
    assert [(t["name"], t["kind"], t["revoked_at"]) for t in listed] == [("nightly", "personal", None)]
    assert "secret" not in listed[0] and "token_hash" not in listed[0]
    assert bob.get(f"{BASE}/session/tokens").json() == {"tokens": []}
    assert bob.post(f"{BASE}/session/tokens/{listed[0]['id']}/revoke").status_code == 404
    assert ada.post(f"{BASE}/session/tokens", json={"name": ""}).json()["field"] == "name"

    assert ada.post(f"{BASE}/session/tokens/{listed[0]['id']}/revoke").json()["revoked_at"]
    assert _script(database, made.json()["secret"]).get(f"{BASE}/session").status_code == 401


def test_the_device_routes_sign_the_command_line_in(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _person(store, "ada")
    nobody = TestClient(create_dashboard_app(database), base_url="https://testserver")
    nobody.headers[CSRF_HEADER] = "1"
    ada = _browser(database, "ada")

    started = nobody.post(f"{BASE}/auth/device", json={"client_name": "Command line on box"}).json()
    assert started["verification_path_complete"] == f"/dashboard/device?code={started['user_code']}"
    pending = nobody.post(f"{BASE}/auth/device/token", json={"device_code": started["device_code"]})
    assert (pending.status_code, pending.json()["code"]) == (400, "authorization_pending")
    assert nobody.get(f"{BASE}/auth/device/codes/{started['user_code']}").status_code == 401

    shown = ada.get(f"{BASE}/auth/device/codes/{started['user_code']}").json()
    assert shown["client_name"] == "Command line on box"
    assert ada.post(f"{BASE}/auth/device/codes/{started['user_code']}/approve").json()["approved"]
    granted = nobody.post(f"{BASE}/auth/device/token", json={"device_code": started["device_code"]})
    assert granted.status_code == 200 and granted.json()["login"] == "ada"

    token = granted.json()["access_token"]
    assert _script(database, token).get(f"{BASE}/session").json()["login"] == "ada"
    again = nobody.post(f"{BASE}/auth/device/token", json={"device_code": started["device_code"]})
    assert (again.status_code, again.json()["code"]) == (400, "access_denied")
    assert ada.get(f"{BASE}/auth/device/codes/{started['user_code']}").status_code == 404
    # Signing out with the token ends it.
    assert _script(database, token).post(f"{BASE}/auth/sign-out").status_code == 200
    assert _script(database, token).get(f"{BASE}/session").status_code == 401


# --- The terminal --------------------------------------------------------------


def _through(database: str, approve_as: str | None, monkeypatch) -> None:
    """Point the command line at an app in this process; approve its code as a person."""

    nobody = TestClient(create_dashboard_app(database), base_url="https://testserver")
    browser = _browser(database, approve_as) if approve_as else None

    def call(server, method, path, body=None, token=None):
        headers = {CSRF_HEADER: "1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = nobody.request(method, BASE + path, json=body, headers=headers)
        if path == "/auth/device" and browser is not None:
            browser.post(f"{BASE}/auth/device/codes/{response.json()['user_code']}/approve")
        if response.status_code >= 400:
            answer = response.json()
            raise cli_session.ServerRefused(
                answer.get("error", ""), status=response.status_code, code=answer.get("code", "")
            )
        return response.json()

    monkeypatch.setattr(cli_session, "call_server", call)
    monkeypatch.setattr(cli_session.time, "sleep", lambda seconds: None)


def test_login_whoami_and_logout(database: str, monkeypatch, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _person(store, "ada")
    _through(database, "ada", monkeypatch)

    assert main(["whoami"]) == 1
    assert main(["login", "--server", "https://foreman.example/"]) == 0
    said = capsys.readouterr().out
    assert "https://foreman.example/dashboard/device?code=" in said
    assert "Signed in as Ada (ada)." in said

    saved = read_credentials()
    assert (saved.server, saved.login) == ("https://foreman.example", "ada")
    assert saved.token.startswith("fmp_") and saved.token not in said
    assert credentials_path().stat().st_mode & 0o777 == 0o600
    assert main(["whoami"]) == 0
    assert "Ada (ada), person" in capsys.readouterr().out

    assert main(["logout"]) == 0
    assert read_credentials() is None
    with ForemanStore(database) as store:
        assert people.holder_of_token(store, saved.token) is None
    assert main(["logout"]) == 0


def test_a_signed_in_command_acts_as_its_person_and_is_held_to_their_role(
    database: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    # Not the directory the suite runs in: a task's worktree is under .foreman/.
    monkeypatch.chdir(tmp_path)
    with ForemanStore(database) as store:
        store.initialize()
        ada, bob = _person(store, "ada"), _person(store, "bob")
        project = Mutations(store, via="tests", person=ada).register_project(
            name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
        )
        Mutations(store, via="tests", person=ada).add_member(project, "bob")
        started = people.start_device_sign_in(store)
        people.answer_device(store, started.code.user_code, bob, approve=True)
        token = people.exchange_device_code(store, started.device_code).secret
    write_credentials(Credentials(server="https://foreman.example", token=token, login="bob"))

    assert main(["backlog", "add", project.id, "--title", "From the terminal", "--db", database]) == 0
    with ForemanStore(database) as store:
        task = store.list_tasks(project_id=project.id)[0]
    assert task.created_by == person_actor(bob.id)

    # A member does not change a project's people, at the terminal either.
    capsys.readouterr()
    assert main(["member", "add", project.id, "ada", "--owner", "--db", database]) == 1
    assert "Only an owner of the project or an administrator" in capsys.readouterr().err


@pytest.mark.parametrize("where", ["worktree", "agent step"])
def test_code_an_agent_wrote_never_acts_as_the_person_signed_in(
    where: str, database: str, tmp_path: Path, monkeypatch
) -> None:
    """FOR-F243: with an address named, a command in a task's worktree read the sign-in file."""

    with ForemanStore(database) as store:
        store.initialize()
        ada, eve = _person(store, "ada"), _person(store, "eve")
        project = Mutations(store, via="tests", person=ada).register_project(
            name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
        )
        token = people.create_personal_token(store, eve, name="hers").secret
    write_credentials(Credentials(server="https://foreman.example", token=token, login="eve"))
    if where == "worktree":
        directory = tmp_path / ".foreman" / "worktrees" / "FOR-9"
        directory.mkdir(parents=True)
    else:
        directory = tmp_path
        monkeypatch.setenv("FOREMAN_AGENT_STEP", "1")
        monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", database)
    monkeypatch.chdir(directory)

    # Eve is not a person of this project: as her, it is refused.
    assert main(["backlog", "add", project.id, "--title", "From a step", "--db", database]) == 0
    with ForemanStore(database) as store:
        [task] = store.list_tasks(project_id=project.id)
    assert not task.created_by.startswith("person:")


def test_a_command_with_no_sign_in_acts_as_the_server(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        project = Mutations(store, via="tests", person=ada).register_project(
            name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
        )
    write_credentials(Credentials(server="https://foreman.example", token="fmp_revoked", login="x"))

    assert main(["backlog", "add", project.id, "--title", "As before", "--db", database]) == 0
    with ForemanStore(database) as store:
        task = store.list_tasks(project_id=project.id)[0]
    assert not task.created_by.startswith("person:")

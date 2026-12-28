"""A project's owners and members, and what each may see and do (ADR-0050 section 2)."""

from __future__ import annotations

import inspect

import pytest
from starlette.routing import Route
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE
from foreman.cli import main
from foreman.mutations import MutationError, Mutations, NotAllowed, authority, people
from foreman.services import Services
from foreman.services.visibility import SCOPES, UNSCOPED
from foreman.store import ForemanStore

BASE = "/api/v1"
PASSWORD = "correct horse battery"


def _person(store: ForemanStore, login: str, *, administrator: bool = False):
    issued = people.add_person(
        store, login=login, name=login.title(), administrator=administrator, actor="tests"
    )
    people.set_password_with_link(store, issued.secret, PASSWORD)
    return store.get_person_by_login(login)


def _project(store: ForemanStore, name: str = "Alpha", *, by=None):
    return Mutations(store, via="tests", person=by).register_project(
        name=name, repo_path=f"/tmp/{name.lower()}", workflow_id="development"
    )


def _as(store: ForemanStore, person) -> Mutations:
    return Mutations(store, via="dashboard", person=person)


def _client(database: str, login: str) -> TestClient:
    """A browser signed in as ``login``."""

    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    with ForemanStore(database) as store:
        secret = people.sign_in(store, login, PASSWORD).secret
    client.cookies.set(SESSION_COOKIE, secret)
    client.headers[CSRF_HEADER] = "1"
    return client


# --- The table --------------------------------------------------------------


def test_every_operation_says_who_may_make_it() -> None:
    operations = {
        name
        for name, member in inspect.getmembers(Mutations, inspect.isfunction)
        if not name.startswith("_")
    }
    # Reads of what a change did, not changes.
    reads = {"acting_as_person", "reported", "sighted", "task_keys", "warning"} & operations

    assert operations - reads == set(authority.REQUIRED)


def test_a_role_allows_what_it_and_the_ones_below_it_may() -> None:
    assert authority.allows("member", authority.MEMBER)
    assert not authority.allows("member", authority.OWNER)
    assert authority.allows("owner", authority.OWNER)
    assert not authority.allows("owner", authority.ADMINISTRATOR)
    assert authority.allows("administrator", authority.OWNER)
    assert not authority.allows(None, authority.MEMBER)
    assert authority.allows(None, authority.ANYONE)


# --- Who owns a project ------------------------------------------------------


def test_whoever_creates_a_project_owns_it(store: ForemanStore) -> None:
    ada = _person(store, "ada")

    project = _project(store, by=ada)

    assert store.get_project_member(project.id, ada.id).role == "owner"


def test_a_project_made_at_the_terminal_is_the_first_administrators(store: ForemanStore) -> None:
    root = _person(store, "root", administrator=True)
    _person(store, "second", administrator=True)

    project = _project(store)

    assert [(m.role, p.login) for m, p in store.list_project_members(project.id)] == [
        ("owner", root.login)
    ]


def test_the_first_administrator_owns_the_projects_that_existed(store: ForemanStore) -> None:
    project = _project(store)
    assert store.list_project_members(project.id) == []

    root = _person(store, "root", administrator=True)
    later = _person(store, "later", administrator=True)

    assert store.get_project_member(project.id, root.id).role == "owner"
    assert store.get_project_member(project.id, later.id) is None


# --- Members ----------------------------------------------------------------


def test_an_owner_adds_changes_and_removes_a_person(store: ForemanStore) -> None:
    ada, bob = _person(store, "ada"), _person(store, "bob")
    project = _project(store, by=ada)
    owner = _as(store, ada)

    assert owner.add_member(project, "BOB").role == "member"
    assert owner.set_member_role(project, bob.id, "owner").role == "owner"
    owner.remove_member(project, bob.id)

    assert store.get_project_member(project.id, bob.id) is None


def test_a_member_does_not_manage_people(store: ForemanStore) -> None:
    ada, bob = _person(store, "ada"), _person(store, "bob")
    _person(store, "cy")
    project = _project(store, by=ada)
    _as(store, ada).add_member(project, "bob")

    with pytest.raises(NotAllowed, match="Only an owner of the project or an administrator"):
        _as(store, bob).add_member(project, "cy")
    with pytest.raises(NotAllowed):
        _as(store, bob).remove_member(project, ada.id)


def test_the_last_owner_stays(store: ForemanStore) -> None:
    ada, bob = _person(store, "ada"), _person(store, "bob")
    project = _project(store, by=ada)
    owner = _as(store, ada)
    owner.add_member(project, "bob")

    with pytest.raises(MutationError, match="the only owner"):
        owner.set_member_role(project, ada.id, "member")
    with pytest.raises(MutationError, match="the only owner"):
        owner.remove_member(project, ada.id)
    with pytest.raises(MutationError, match="the only owner of Alpha"):
        people.disable_person(store, "ada")

    owner.set_member_role(project, bob.id, "owner")
    owner.remove_member(project, ada.id)
    assert store.count_project_owners(project.id) == 1


def test_adding_is_refused_for_no_such_login_twice_and_a_bad_role(store: ForemanStore) -> None:
    ada = _person(store, "ada")
    _person(store, "bob")
    project = _project(store, by=ada)
    owner = _as(store, ada)

    with pytest.raises(MutationError, match="no person with the login"):
        owner.add_member(project, "nobody")
    with pytest.raises(MutationError, match="owner or its member"):
        owner.add_member(project, "bob", "boss")
    owner.add_member(project, "bob")
    with pytest.raises(MutationError, match="already in Alpha"):
        owner.add_member(project, "bob")


# --- What a member, an owner and a stranger may change ------------------------


def test_a_member_works_on_tasks_and_does_not_change_settings(store: ForemanStore) -> None:
    ada, bob = _person(store, "ada"), _person(store, "bob")
    project = _project(store, by=ada)
    _as(store, ada).add_member(project, "bob")
    member = _as(store, bob)

    sprint = member.create_sprint(project, title="First")
    task = member.add_task(sprint, title="Do it")
    member.edit_task(task, {"title": "Do it well"})

    with pytest.raises(NotAllowed, match="change the project's settings"):
        member.change_project(project, settings={"labels": ["x"]}, host_level=False)
    _as(store, ada).change_project(project, fields={"default_branch": "trunk"}, host_level=False)


def test_a_stranger_changes_nothing_and_an_administrator_everything(store: ForemanStore) -> None:
    ada, eve = _person(store, "ada"), _person(store, "eve")
    root = _person(store, "root", administrator=True)
    project = _project(store, by=ada)

    with pytest.raises(NotAllowed, match="not a person of this project"):
        _as(store, eve).create_sprint(project, title="Mine now")
    with pytest.raises(NotAllowed, match="not a person of this project"):
        _as(store, eve).change_project(project, fields={}, host_level=False)

    _as(store, root).create_sprint(project, title="Ours")
    _as(store, root).add_member(project, "eve", "owner")


def test_every_project_at_once_is_an_administrators(store: ForemanStore) -> None:
    ada = _person(store, "ada")
    root = _person(store, "root", administrator=True)
    _project(store, by=ada)

    with pytest.raises(NotAllowed, match="Only an administrator"):
        _as(store, ada).block_all("stop everything")

    _as(store, root).block_all("stop everything")
    _as(store, root).unblock_all()


def test_a_change_with_no_person_is_the_servers_own(store: ForemanStore) -> None:
    project = _project(store)

    Mutations(store, via="engine").create_sprint(project, title="By the engine")


# --- What each sees ----------------------------------------------------------


def test_a_person_sees_their_projects_and_an_administrator_all(store: ForemanStore) -> None:
    ada, bob = _person(store, "ada"), _person(store, "bob")
    root = _person(store, "root", administrator=True)
    alpha, beta = _project(store, "Alpha", by=ada), _project(store, "Beta", by=bob)
    _as(store, bob).add_member(beta, "ada")

    def seen(person):
        api = Services(store, person=person)
        return {p["id"]: p["your_role"] for p in api.projects.list_projects()["projects"]}

    assert seen(ada) == {alpha.id: "owner", beta.id: "member"}
    assert seen(bob) == {beta.id: "owner"}
    assert seen(root) == {alpha.id: "administrator", beta.id: "administrator"}
    assert [p["id"] for p in Services(store, person=bob).workspace.get_workspace()["projects"]] == [
        beta.id
    ]


def test_every_route_names_the_project_it_is_about_or_is_listed_here(database: str) -> None:
    # Routes about no one project. Each shows only the reader's projects, is
    # an administrator's, or holds nothing of a project.
    about_no_project = {
        "/auth/sign-in", "/auth/sign-out", "/auth/password-links/{secret}", "/session",
        "/people", "/people/{person_id}/reset-password", "/people/{person_id}/disable",
        "/people/{person_id}/enable", "/people/{person_id}/administrator",
        "/projects", "/workspace", "/needs-you", "/milestones", "/tokens",
        "/activity", "/machines", "/spend",
        "/reports/status", "/reports/projects",
        "/notification-channels",
        "/workspace/pause", "/workspace/stop", "/workspace/resume", "/workspace/block",
        "/workspace/unblock",
        "/machine", "/runners", "/roles", "/workflows", "/definitions",
        "/roles/{definition_id}", "/workflows/{definition_id}",
        "/auth/device", "/auth/device/token", "/auth/device/codes/{user_code}",
        "/auth/device/codes/{user_code}/approve", "/auth/device/codes/{user_code}/deny",
        "/session/tokens", "/session/tokens/{personal_token_id}/revoke",
        # The worker protocol: a worker's own secrets open it, never a person;
        # worker management is an administrator's.
        "/workers", "/workers/{worker_name}/revoke",
        "/worker/enrol", "/worker/poll", "/worker/self-update", "/worker/steps/{step_id}/acquire",
        "/worker/steps/{step_id}/renew", "/worker/steps/{step_id}/events",
        "/worker/steps/{step_id}/finish", "/worker/steps/{step_id}/repository",
        "/worker/steps/{step_id}/commits", "/worker/steps/{step_id}/holds/{hold_action}",
        # The model gateway: an administrator's page, and the relay a step's
        # gateway credential opens.
        "/gateway", "/gateway-usage", "/gateway/{provider}/{upstream_path:path}",
        # The whole registry of resources: an administrator's.
        "/resources", "/resources/{resource_name}",
    }  # fmt: skip
    app = create_dashboard_app(database)
    # FastAPI keeps an included router as one entry; its routes are inside.
    routes = [
        route
        for entry in app.routes
        for route in getattr(getattr(entry, "original_router", None), "routes", [])
        if isinstance(route, Route)
    ]
    assert len(routes) > 100

    unknown, unlisted = set(), set()
    for route in routes:
        path = route.path
        names = set(route.param_convertors)
        unknown |= {(path, name) for name in names - SCOPES.keys() - UNSCOPED}
        if not names & SCOPES.keys() and path not in about_no_project:
            unlisted.add(path)

    assert unknown == set()
    assert unlisted == set()


def test_a_stranger_is_told_a_project_and_what_is_in_it_do_not_exist(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        _person(store, "eve")
        project = _project(store, by=ada)
        sprint = _as(store, ada).create_sprint(project, title="First")
        task = _as(store, ada).add_task(sprint, title="Do it")
    eve, owner = _client(database, "eve"), _client(database, "ada")

    for path in (
        f"/projects/{project.id}",
        f"/projects/{project.id}/members",
        f"/projects/{project.id}/backlog",
        f"/sprints/{sprint.id}",
        f"/tasks/{task.id}",
        f"/tasks/{task.id}/runs",
    ):
        assert owner.get(BASE + path).status_code == 200, path
        refused = eve.get(BASE + path)
        assert (refused.status_code, refused.json()["code"]) == (404, "not_found"), path
    assert eve.post(f"{BASE}/tasks/{task.id}/cancel", json={}).status_code == 404
    assert eve.get(f"{BASE}/projects").json() == {"projects": []}
    assert eve.get(f"{BASE}/workspace").json()["projects"] == []
    # A record that does not exist is not found the same way.
    assert eve.get(f"{BASE}/tasks/task-nope").status_code == 404


def test_the_api_holds_a_member_to_the_table(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        _person(store, "bob")
        _person(store, "cy")
        project = _project(store, by=ada)
        _as(store, ada).add_member(project, "bob")
    bob, owner = _client(database, "bob"), _client(database, "ada")
    members = f"{BASE}/projects/{project.id}/members"

    listing = bob.get(members).json()
    assert [(m["login"], m["role"]) for m in listing["members"]] == [("ada", "owner"), ("bob", "member")]
    assert (listing["your_role"], listing["can_manage"]) == ("member", False)

    for refused in (
        bob.post(members, json={"login": "cy"}),
        bob.patch(f"{BASE}/projects/{project.id}/settings", json={"default_branch": "trunk"}),
        bob.post(f"{BASE}/projects/{project.id}/tokens", json={"name": "ci"}),
        bob.post(f"{BASE}/workspace/block", json={"reason": "no"}),
        bob.delete(f"{BASE}/projects/{project.id}/roles/developer"),
        bob.delete(f"{BASE}/roles/developer"),
        owner.delete(f"{BASE}/roles/developer"),
    ):
        assert (refused.status_code, refused.json()["code"]) == (403, "not_permitted"), refused.text
    assert bob.post(f"{BASE}/projects/{project.id}/sprints", json={"title": "Mine"}).status_code < 300

    added = owner.post(members, json={"login": "cy", "role": "owner"})
    assert added.status_code == 200 and added.json()["can_manage"] is True
    cy = next(m for m in added.json()["members"] if m["login"] == "cy")
    assert owner.patch(f"{members}/{cy['person_id']}", json={"role": "member"}).status_code == 200
    assert owner.delete(f"{members}/{cy['person_id']}").status_code == 200
    unknown = owner.post(members, json={"login": "nobody"})
    assert (unknown.status_code, unknown.json().get("field")) == (400, "login")


def test_a_project_created_in_the_dashboard_is_its_creators(database: str, tmp_path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _person(store, "ada")
        _person(store, "root", administrator=True)
    (tmp_path / ".git").mkdir()
    ada = _client(database, "ada")

    created = ada.post(
        f"{BASE}/projects",
        json={"name": "Gamma", "repo_path": str(tmp_path), "workflow_id": "development"},
    )

    assert created.status_code < 300, created.text
    assert created.json()["your_role"] == "owner"
    assert [p["id"] for p in ada.get(f"{BASE}/projects").json()["projects"]] == [created.json()["id"]]


# --- The terminal -------------------------------------------------------------


def test_the_terminal_lists_adds_and_removes_members(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _person(store, "ada")
        _person(store, "bob")
        project = _project(store)

    assert main(["member", "add", project.id, "ada", "--owner", "--db", database]) == 0
    assert main(["member", "add", project.id, "bob", "--db", database]) == 0
    assert main(["member", "role", project.id, "bob", "owner", "--db", database]) == 0
    assert main(["member", "remove", project.id, "ada", "--db", database]) == 0
    capsys.readouterr()
    assert main(["member", "list", project.id, "--db", database]) == 0
    assert "- bob | Bob | owner" in capsys.readouterr().out
    assert main(["member", "remove", project.id, "bob", "--db", database]) == 1
    assert "the only owner" in capsys.readouterr().err

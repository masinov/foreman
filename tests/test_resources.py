"""The registry of resources: at the server, a project or a worker (ADR-0051 decision 9)."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE
from foreman.cli import main
from foreman.domain.resources import RESOURCE_LEASE_TYPE, parse_resource_assignment, ResourceError
from foreman.mutations import MutationError, Mutations, NotAllowed, people, workers
from foreman.mutations import resources
from foreman.services import resources as resource_reads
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


def _client(database: str, login: str) -> TestClient:
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    with ForemanStore(database) as store:
        secret = people.sign_in(store, login, PASSWORD).secret
    client.cookies.set(SESSION_COOKIE, secret)
    client.headers[CSRF_HEADER] = "1"
    return client


def _hold(store: ForemanStore, resource_id: str, project_id: str, holder: str = "run-1"):
    return store.acquire_lease(
        project_id=project_id,
        resource_type=RESOURCE_LEASE_TYPE,
        resource_id=resource_id,
        holder_id=holder,
        lease_token="token",
    )


# --- The terminal -----------------------------------------------------------


def test_resources_at_the_three_places_are_added_listed_and_removed(
    database: str, capsys
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _project(store)

    assert main(["worker", "add", "box", "--resource", "screen=1", "--db", database]) == 0
    assert "Resources: screen=1" in capsys.readouterr().out
    assert main([
        "resource", "add", "staging", "--holders", "2", "--description", "The staging environment",
        "--where", "https://staging.example", "--secret-ref", "env:STAGING_TOKEN", "--db", database,
    ]) == 0  # fmt: skip
    assert "Who decides its use: Foreman, 2 holder(s) at once" in capsys.readouterr().out
    assert main([
        "resource", "add", "bucket", "--project", project.id, "--where", "s3://alpha", "--db", database,
    ]) == 0  # fmt: skip
    assert main([
        "resource", "add", "cluster", "--manager", "slurm at hpc-1", "--db", database,
    ]) == 0  # fmt: skip
    assert main(["resource", "use", "staging", "--project", project.id, "--db", database]) == 0
    capsys.readouterr()

    assert main(["resource", "list", "--db", database]) == 0
    out = capsys.readouterr().out
    assert (
        "- cluster | the server | decided by a manager outside: slurm at hpc-1 | used by: no project"
        in out
    )
    assert (
        "- staging | the server | Foreman counts it: 2 holders at once, held by none | "
        f"used by: {project.id} | The staging environment" in out
    )
    assert f"- bucket | project {project.id} | recorded only" in out
    assert "- screen | worker box | Foreman counts it: 1 holder at once, held by none" in out

    assert main(["resource", "list", "--db", database, "--json"]) == 0
    listing = json.loads(capsys.readouterr().out)
    by_name = {item["name"]: item for item in listing["resources"]}
    # And the project's merge, which every project has (ADR-0051 decision 4).
    assert set(by_name) == {"staging", "cluster", "bucket", "screen", "merge"}
    assert by_name["merge"]["built_in"] is True and by_name["merge"]["holders"] == 1
    assert by_name["staging"]["holders"] == 2
    assert by_name["staging"]["held_by"] == []
    assert by_name["staging"]["secret_ref"] == "env:STAGING_TOKEN"
    assert by_name["screen"]["worker_name"] == "box"
    assert by_name["bucket"]["decided_by"] == "nobody"

    assert main(["resource", "list", "--project", project.id, "--db", database, "--json"]) == 0
    of_project = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in of_project["resources"]] == ["bucket", "merge"]
    assert [item["name"] for item in of_project["uses"]] == ["staging"]
    assert "used_by_projects" not in of_project["uses"][0]

    assert main(["resource", "show", "staging", "--db", database]) == 0
    shown = capsys.readouterr().out
    assert "Its secret is kept at: env:STAGING_TOKEN" in shown
    assert "Where it is: https://staging.example" in shown
    assert main(["resource", "show", "screen", "--worker", "box", "--db", database, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resource"]["holders"] == 1

    for removal in (
        ["staging"],
        ["cluster"],
        ["bucket", "--project", project.id],
        ["screen", "--worker", "box"],
    ):
        assert main(["resource", "remove", *removal, "--db", database]) == 0, removal
    assert main(["resource", "list", "--db", database]) == 0
    # What is left is the project's merge, which it keeps.
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "Resources",
        f"- merge | project {project.id} | Foreman counts it: 1 holder at once, held by none | "
        "The project's merge: one merge at a time (built in)"
    ]
    assert main(["resource", "show", "staging", "--db", database]) == 1
    assert "There is no resource named staging at the server." in capsys.readouterr().err


def test_a_worker_s_resources_go_when_the_worker_is_removed(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
    assert main([
        "worker", "add", "box", "--resource", "screen=1", "--resource", "gpu=2", "--db", database,
    ]) == 0  # fmt: skip
    assert main(["worker", "change", "box", "--resource", "gpu=4", "--drop-resource", "screen",
                 "--db", database]) == 0  # fmt: skip
    assert "Resources: gpu=4" in capsys.readouterr().out
    assert main(["worker", "list", "--db", database]) == 0
    assert "resources: gpu=4" in capsys.readouterr().out

    assert main(["worker", "revoke", "box", "--db", database]) == 0
    with ForemanStore(database) as store:
        assert store.list_resources() == []


def test_a_refused_resource_adds_no_worker(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
    assert main(["resource", "add", "screen", "--db", database]) == 0
    assert main(["worker", "add", "box", "--resource", "screen=1", "--db", database]) == 1
    assert "is the name of a server's resource" in capsys.readouterr().err
    assert main(["worker", "add", "box", "--resource", "gpu=0", "--db", database]) == 1
    with ForemanStore(database) as store:
        assert store.get_worker_by_name("box") is None


def test_a_project_cannot_remove_a_server_resource(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _project(store)
        resources.add_resource(store, "staging", holders=1, host_level=True)
        resources.use_server_resource(store, "staging", project.id)

        with pytest.raises(NotAllowed, match="a project cannot remove it"):
            resources.remove_resource(store, "staging", project_id=project.id, host_level=True)
        assert store.find_resource("staging") is not None

    assert main(["resource", "remove", "staging", "--project", project.id, "--db", database]) == 1
    err = capsys.readouterr().err
    assert "staging is a resource of the server: a project cannot remove it" in err
    assert f"foreman resource use staging --project {project.id} --off" in err
    assert main(["resource", "use", "staging", "--project", project.id, "--off", "--db", database]) == 0
    assert "no longer uses" in capsys.readouterr().out
    with ForemanStore(database) as store:
        assert store.find_resource("staging") is not None
        assert store.server_resources_of_project(project.id) == []


# --- Who may change what ----------------------------------------------------


def test_a_server_resource_is_host_level_and_an_administrator_s(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        root = _person(store, "root", administrator=True)
        project = _project(store, by=ada)

        # Not from a surface other than the server's terminal, even for an administrator.
        with pytest.raises(NotAllowed, match="host-level"):
            resources.add_resource(store, "staging", person=root)
        # At the terminal, a person signed in must be an administrator.
        with pytest.raises(NotAllowed, match="administrator"):
            resources.add_resource(store, "staging", person=ada, host_level=True)
        resources.add_resource(store, "staging", person=root, host_level=True)
        with pytest.raises(NotAllowed, match="administrator"):
            resources.remove_resource(store, "staging", person=ada, host_level=True)

        # A project's owner changes the project's own, and chooses the server's it uses.
        resources.add_resource(store, "bucket", project_id=project.id, person=ada)
        resources.use_server_resource(store, "staging", project.id, person=ada)
        bob = _person(store, "bob")
        Mutations(store, via="tests", person=ada).add_member(project, "bob")
        with pytest.raises(NotAllowed):
            resources.add_resource(store, "other", project_id=project.id, person=bob)
        with pytest.raises(NotAllowed):
            resources.use_server_resource(store, "staging", project.id, person=bob, use=False)


def test_names_and_fields_are_checked(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _project(store)
        with pytest.raises(MutationError, match="not a resource's name"):
            resources.add_resource(store, "Bad Name", host_level=True)
        with pytest.raises(MutationError, match="not both"):
            resources.add_resource(store, "x", holders=1, manager="slurm", host_level=True)
        with pytest.raises(MutationError, match="by reference only"):
            resources.add_resource(store, "x", secret_ref="sk-live-a-real-secret", host_level=True)
        with pytest.raises(MutationError, match="from 1 to"):
            resources.add_resource(store, "x", holders=0, host_level=True)
        resources.add_resource(store, "bucket", project_id=project.id)
        with pytest.raises(MutationError, match="already has a resource named bucket"):
            resources.add_resource(store, "bucket", project_id=project.id)
        with pytest.raises(MutationError, match="already the name of a resource of project"):
            resources.add_resource(store, "bucket", host_level=True)
        with pytest.raises(MutationError, match="There is no project"):
            resources.add_resource(store, "y", project_id="nope")
    assert parse_resource_assignment("Screen=3") == ("screen", 3)
    assert parse_resource_assignment("gpu") == ("gpu", 1)
    with pytest.raises(ResourceError):
        parse_resource_assignment("gpu=many")


def test_a_held_resource_lists_its_holders_and_is_not_removed(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        alpha = _project(store, "Alpha")
        beta = _project(store, "Beta")
        staging = resources.add_resource(store, "staging", holders=1, host_level=True)
        resources.use_server_resource(store, "staging", alpha.id)
        resources.use_server_resource(store, "staging", beta.id)
        assert _hold(store, staging.id, beta.id) is not None

        everything = resource_reads.list_resources(store)["resources"][0]
        assert everything["used_by_projects"] == sorted([alpha.id, beta.id])
        assert [h["holder_id"] for h in everything["held_by"]] == ["run-1"]
        # A reader of one project is not told which other project holds it.
        of_alpha = resource_reads.list_resources(store, project_id=alpha.id)["uses"][0]
        assert of_alpha["held_by"][0]["another_project"] is True
        assert of_alpha["held_by"][0]["project_id"] is None
        of_beta = resource_reads.show_resource(store, "staging", project_id=beta.id)["resource"]
        assert of_beta["held_by"][0]["holder_id"] == "run-1"

        with pytest.raises(MutationError, match="held now"):
            resources.remove_resource(store, "staging", host_level=True)


# --- The API reads the same service ------------------------------------------


def test_the_api_reads_what_the_cli_reads(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        _person(store, "eve")
        _person(store, "root", administrator=True)
        project = _project(store, by=ada)
        resources.add_resource(store, "staging", holders=1, host_level=True)
        resources.add_resource(store, "bucket", project_id=project.id, secret_ref="env:BUCKET")
        resources.use_server_resource(store, "staging", project.id)
        added = workers.add_worker(store, name="box", resources=[("screen", 1)])
        assert added.worker.name == "box"

    root, owner, eve = _client(database, "root"), _client(database, "ada"), _client(database, "eve")

    assert main(["resource", "list", "--db", database, "--json"]) == 0
    from_cli = json.loads(capsys.readouterr().out)
    assert root.get(f"{BASE}/resources").json() == from_cli
    assert owner.get(f"{BASE}/resources").status_code == 403

    assert main(["resource", "list", "--project", project.id, "--db", database, "--json"]) == 0
    from_cli = json.loads(capsys.readouterr().out)
    assert owner.get(f"{BASE}/projects/{project.id}/resources").json() == from_cli
    assert main(["resource", "show", "staging", "--project", project.id, "--db", database, "--json"]) == 0
    from_cli = json.loads(capsys.readouterr().out)
    assert owner.get(f"{BASE}/projects/{project.id}/resources/staging").json() == from_cli
    assert owner.get(f"{BASE}/projects/{project.id}/resources/nothing").status_code == 404
    # A person not in the project is told it does not exist.
    assert eve.get(f"{BASE}/projects/{project.id}/resources").status_code == 404

"""Who is responsible for a task (ADR-0050 section 3)."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from foreman.domain.transitions import move_task
from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE
from foreman.cli import main
from foreman.domain.findings import Finding
from foreman.mutations import MutationError, Mutations, NotAllowed, people
from foreman.services import Services
from foreman.store import ForemanStore

BASE = "/api/v1"
PASSWORD = "correct horse battery"


def _person(store: ForemanStore, login: str, *, administrator: bool = False):
    issued = people.add_person(
        store, login=login, name=login.title(), administrator=administrator, actor="tests"
    )
    people.set_password_with_link(store, issued.secret, PASSWORD)
    return store.get_person_by_login(login)


def _as(store: ForemanStore, person) -> Mutations:
    return Mutations(store, via="dashboard", person=person)


def _team(store: ForemanStore):
    """A project of ``olga`` (owner) with ``mia`` and ``max`` (members)."""

    olga, mia, max_ = _person(store, "olga"), _person(store, "mia"), _person(store, "max")
    project = _as(store, olga).register_project(
        name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
    )
    for member in (mia, max_):
        _as(store, olga).add_member(project, member.login, "member")
    return project, olga, mia, max_


def _at_the_merge_gate(store: ForemanStore, task):
    task = store.get_task(task.id)
    task.status = "blocked"
    move_task(task, "merge_approval", made_by="step", outcome="test", again=True)
    return store.save_task(task)


def _client(database: str, login: str) -> TestClient:
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    with ForemanStore(database) as store:
        secret = people.sign_in(store, login, PASSWORD).secret
    client.cookies.set(SESSION_COOKIE, secret)
    client.headers[CSRF_HEADER] = "1"
    return client


# --- Who it is when a task is made ---------------------------------------------


def test_a_person_who_files_work_is_its_responsible_unless_they_say_otherwise(
    store: ForemanStore,
) -> None:
    project, olga, mia, max_ = _team(store)

    own = _as(store, mia).file_task(project, title="Mine").task
    nobodys = _as(store, mia).file_task(project, title="The owners'", responsible=None).task
    anothers = _as(store, mia).file_task(project, title="For Max", responsible=max_.id).task
    sprint = _as(store, olga).create_sprint(project, title="First")
    in_sprint = _as(store, mia).add_task(sprint, title="In a sprint")

    assert own.responsible_id == mia.id
    assert nobodys.responsible_id is None
    assert anothers.responsible_id == max_.id
    assert in_sprint.responsible_id == mia.id
    assert store.get_task(own.id).responsible_id == mia.id


def test_the_responsible_person_is_someone_of_the_project_who_can_sign_in(
    store: ForemanStore,
) -> None:
    project, olga, mia, _ = _team(store)
    stranger = _person(store, "sam")

    with pytest.raises(MutationError, match="an owner or a member of the project"):
        _as(store, olga).file_task(project, title="For a stranger", responsible=stranger.id)
    with pytest.raises(MutationError, match="an owner or a member of the project"):
        _as(store, olga).file_task(project, title="For nobody known", responsible="no-such")


def test_work_nobody_signed_in_files_names_nobody(store: ForemanStore) -> None:
    project, *_ = _team(store)

    task = Mutations(store, via="cli").file_task(project, title="From the terminal").task

    assert task.responsible_id is None


def test_a_save_from_an_older_copy_does_not_undo_a_change_of_the_responsible(
    store: ForemanStore,
) -> None:
    project, olga, mia, _ = _team(store)
    task = _as(store, mia).file_task(project, title="Mine").task
    older = store.get_task(task.id)

    _as(store, olga).set_responsible(task, olga.id)
    older.title = "Renamed by the engine"
    store.save_task(older)

    assert store.get_task(task.id).responsible_id == olga.id


# --- Derived work ----------------------------------------------------------------


def test_an_agents_follow_up_is_its_source_tasks_persons(store: ForemanStore) -> None:
    project, olga, mia, _ = _team(store)
    source = _as(store, mia).file_task(project, title="Source", accept=True).task
    agent = Mutations(
        store, via="engine", actor="agent:developer", role="developer", on_behalf_of=mia.id
    )

    filed, _ = agent.file_task_by_signal(
        project, source, signal_digest="d1", limit=5, title="A follow-up"
    )

    assert filed is not None
    assert filed.task.responsible_id == mia.id
    events = store.list_recent_events(project_id=project.id, limit=20)
    filing = next(e for e in events if e.task_id == filed.task.id)
    assert filing.payload["on_behalf_of"] == mia.id


def test_a_follow_up_of_a_task_whose_person_left_is_the_owners(store: ForemanStore) -> None:
    project, olga, mia, _ = _team(store)
    source = _as(store, mia).file_task(project, title="Source", accept=True).task
    stale = store.get_task(source.id)
    _as(store, olga).remove_member(project, mia.id)

    filed, _ = Mutations(store, via="engine", role="developer").file_task_by_signal(
        project, stale, signal_digest="d2", limit=5, title="A later follow-up"
    )

    assert filed is not None and filed.task.responsible_id is None


def test_a_fix_task_is_the_person_of_the_task_its_findings_came_from(
    store: ForemanStore,
) -> None:
    project, olga, mia, max_ = _team(store)
    mias = _as(store, mia).file_task(project, title="Mia's", accept=True).task
    maxs = _as(store, max_).file_task(project, title="Max's", accept=True).task

    def finding(title: str, found_in) -> Finding:
        return _as(store, olga).report_finding(
            project,
            title=title,
            severity="S2",
            detail="It breaks.",
            source="person",
            reported_by="tests",
            found_task=found_in,
        ).finding

    of_one = _as(store, olga).accept_findings([finding("One defect", mias)]).task
    of_two = _as(store, olga).accept_findings(
        [finding("Second defect", mias), finding("Third defect", maxs)]
    ).task
    by_hand = _as(store, olga).accept_findings([finding("Seen by hand", None)]).task

    assert of_one.responsible_id == mia.id
    assert of_two.responsible_id is None
    assert by_hand.responsible_id == olga.id


# --- Changing it -----------------------------------------------------------------


def test_an_owner_names_anyone_and_a_member_only_gives_up_their_own(
    store: ForemanStore,
) -> None:
    project, olga, mia, max_ = _team(store)
    task = _as(store, mia).file_task(project, title="Mine").task

    with pytest.raises(NotAllowed, match="name a task's responsible person"):
        _as(store, max_).set_responsible(task, max_.id)
    with pytest.raises(NotAllowed):
        _as(store, max_).set_responsible(task, None)
    assert _as(store, olga).set_responsible(task, max_.id).responsible_id == max_.id
    assert _as(store, max_).set_responsible(task, None).responsible_id is None
    with pytest.raises(NotAllowed):
        _as(store, mia).set_responsible(task, mia.id)

    changes = [
        event
        for event in store.list_recent_events(project_id=project.id, limit=50)
        if event.event_type == "task.responsible_changed"
    ]
    assert len(changes) == 2


def test_a_person_who_leaves_or_is_disabled_leaves_their_open_tasks_to_the_owners(
    store: ForemanStore,
) -> None:
    project, olga, mia, max_ = _team(store)
    _person(store, "root", administrator=True)
    open_task = _as(store, mia).file_task(project, title="Open").task
    done_task = _as(store, mia).file_task(project, title="Done").task
    finished = store.get_task(done_task.id)
    finished.status = "done"
    store.save_task(finished)
    maxs = _as(store, max_).file_task(project, title="Max's").task

    _as(store, olga).remove_member(project, mia.id)
    people.disable_person(store, "max")

    assert store.get_task(open_task.id).responsible_id is None
    assert store.get_task(done_task.id).responsible_id == mia.id
    assert store.get_task(maxs.id).responsible_id is None


# --- The merge's approval ---------------------------------------------------------


def test_a_member_approves_the_merge_of_their_own_task_and_an_owner_anyones(
    store: ForemanStore,
) -> None:
    project, olga, mia, max_ = _team(store)
    sprint = _as(store, olga).create_sprint(project, title="First")
    mias = _at_the_merge_gate(store, _as(store, mia).add_task(sprint, title="Mia's"))
    owners = _at_the_merge_gate(
        store, _as(store, mia).add_task(sprint, title="The owners'", responsible=None)
    )

    assert _as(store, mia).authorize_gate_decision(mias, "approve") is not None
    with pytest.raises(NotAllowed, match="a task that is not yours"):
        _as(store, max_).authorize_gate_decision(mias, "approve")
    with pytest.raises(NotAllowed, match="a task that is not yours"):
        _as(store, mia).authorize_gate_decision(owners, "approve")
    assert _as(store, olga).authorize_gate_decision(mias, "approve") is not None
    assert _as(store, olga).authorize_gate_decision(owners, "approve") is not None
    # Sending it back is any member's.
    assert _as(store, max_).authorize_gate_decision(mias, "deny") is not None


def test_the_approval_reads_who_is_responsible_now(store: ForemanStore) -> None:
    project, olga, mia, _ = _team(store)
    sprint = _as(store, olga).create_sprint(project, title="First")
    task = _at_the_merge_gate(store, _as(store, mia).add_task(sprint, title="Mia's"))
    _as(store, olga).set_responsible(task, olga.id)

    with pytest.raises(NotAllowed):
        _as(store, mia).authorize_gate_decision(task, "approve")


# --- Another system's token --------------------------------------------------------


def test_intake_names_nobody_unless_its_token_names_a_person_of_the_project(
    database: str,
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, olga, mia, _ = _team(store)
        _, plain = store.create_api_token(project_id=project.id, name="tracker")
        _, mias = store.create_api_token(
            project_id=project.id, name="mia-tracker", responsible_id=mia.id
        )
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")

    def file(secret: str, title: str) -> dict:
        response = client.post(
            f"{BASE}/projects/{project.id}/intake",
            json={"title": title},
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert response.status_code < 300, response.text
        return response.json()

    assert file(plain, "From a tracker")["responsible"] is None
    assert file(mias, "For Mia")["responsible"]["login"] == "mia"
    with ForemanStore(database) as store:
        Mutations(store, via="tests", person=olga).remove_member(project, mia.id)
    assert file(mias, "After Mia left")["responsible"] is None


def test_an_owner_makes_a_token_that_names_a_person(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, *_ = _team(store)
        _person(store, "sam")
    olga = _client(database, "olga")

    made = olga.post(
        f"{BASE}/projects/{project.id}/tokens", json={"name": "tracker", "responsible": "mia"}
    )
    refused = olga.post(
        f"{BASE}/projects/{project.id}/tokens", json={"name": "other", "responsible": "sam"}
    )

    assert made.status_code < 300, made.text
    assert made.json()["responsible"]["login"] == "mia"
    assert (refused.status_code, refused.json().get("field")) == (400, "responsible")
    listed = olga.get(f"{BASE}/tokens").json()["tokens"]
    assert [token["responsible"]["login"] for token in listed] == ["mia"]


# --- The API and the terminal -------------------------------------------------------


def test_the_api_files_shows_and_changes_the_responsible_person(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, olga, mia, max_ = _team(store)
        sprint = _as(store, olga).create_sprint(project, title="First")
    as_mia, as_olga = _client(database, "mia"), _client(database, "olga")

    own = as_mia.post(f"{BASE}/projects/{project.id}/backlog", json={"title": "Mine"}).json()
    nobodys = as_mia.post(
        f"{BASE}/projects/{project.id}/backlog", json={"title": "Owners'", "responsible": None}
    ).json()
    for_max = as_mia.post(
        f"{BASE}/sprints/{sprint.id}/tasks", json={"title": "For Max", "responsible": "max"}
    ).json()
    unknown = as_mia.post(
        f"{BASE}/projects/{project.id}/backlog", json={"title": "x", "responsible": "nobody-here"}
    )

    assert own["responsible"] == {"id": mia.id, "login": "mia", "name": "Mia"}
    assert nobodys["responsible"] is None
    assert as_mia.get(f"{BASE}/tasks/{for_max['id']}").json()["responsible"]["login"] == "max"
    assert (unknown.status_code, unknown.json().get("field")) == (400, "responsible")
    rows = as_mia.get(f"{BASE}/projects/{project.id}/backlog").json()["tasks"]
    assert {row["title"]: (row["responsible"] or {}).get("login") for row in rows} == {
        "Mine": "mia",
        "Owners'": None,
    }

    taken = as_mia.put(f"{BASE}/tasks/{nobodys['id']}/responsible", json={"responsible": "mia"})
    named = as_olga.put(f"{BASE}/tasks/{nobodys['id']}/responsible", json={"responsible": "mia"})
    given_up = as_mia.put(f"{BASE}/tasks/{nobodys['id']}/responsible", json={"responsible": None})

    assert (taken.status_code, taken.json()["code"]) == (403, "not_permitted")
    assert named.json()["responsible"]["login"] == "mia"
    assert given_up.status_code == 200 and given_up.json()["responsible"] is None


def test_the_terminal_names_the_responsible_person(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, olga, mia, _ = _team(store)

    assert main(
        ["backlog", "add", project.id, "--title", "For Mia", "--responsible", "mia", "--db", database]
    ) == 0
    with ForemanStore(database) as store:
        task = store.list_tasks(project_id=project.id)[0]
        assert task.responsible_id == mia.id
    capsys.readouterr()

    assert main(["task", "responsible", task.id, "--nobody", "--db", database]) == 0
    assert "nobody (the owners)" in capsys.readouterr().out
    assert main(["task", "responsible", task.id, "olga", "--db", database]) == 0
    assert "Responsible: olga" in capsys.readouterr().out
    assert main(["task", "show", task.id, "--db", database]) == 0
    assert "Responsible: olga" in capsys.readouterr().out
    assert main(["task", "responsible", task.id, "nobody-here", "--db", database]) == 1
    assert "There is no person" in capsys.readouterr().err
    assert main(
        ["token", "create", project.id, "--name", "t", "--responsible", "mia", "--db", database]
    ) == 0
    with ForemanStore(database) as store:
        assert store.list_api_tokens(project.id)[0].responsible_id == mia.id
        assert Services(store).tasks.get_task(task.id)["responsible"]["login"] == "olga"


def test_letting_a_task_merge_past_a_check_needs_what_its_approval_needs(
    store: ForemanStore, tmp_path
) -> None:
    """A waiver is an override (ADR-0053 decision 2): it needs the authority
    the decision it replaces needs, the task's responsible person or an owner
    (ADR-0050), signed in. Another member and a script's token are refused.
    (Before ADR-0053 it was an owner's alone, FOR-F60.)"""

    import subprocess

    repo = tmp_path / "alpha"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "init"],
        check=True,
    )
    project, olga, mia, max_ = _team(store)
    project.repo_path = str(repo)
    project = store.save_project(project)
    sprint = _as(store, olga).create_sprint(project, title="First")
    mias = _at_the_merge_gate(store, _as(store, mia).add_task(sprint, title="Mia's"))
    subprocess.run(["git", "-C", str(repo), "branch", mias.branch_name or "feat/mias"], check=True)
    if not mias.branch_name:
        mias.branch_name = "feat/mias"
        mias = store.save_task(mias)

    with pytest.raises(NotAllowed):
        _as(store, max_).waive_merge(mias, waiver_type="no_code_delta", reason="r")
    token = Mutations(store, via="api", person=olga, decides_gates=False)
    with pytest.raises(NotAllowed, match="signed in"):
        token.waive_merge(mias, waiver_type="no_code_delta", reason="r")
    assert store.pass_overs(mias.id) == []

    own = _as(store, mia).waive_merge(mias, waiver_type="no_code_delta", reason="r")
    assert own.owner_id == mias.id and own.made_by == "override"
    owners = _as(store, olga).waive_merge(mias, waiver_type="docs_only_impl_task", reason="r")
    assert owners.owner_id == mias.id
    assert sorted(p.check for p in store.pass_overs(mias.id)) == ["docs_only_impl_task", "no_code_delta"]

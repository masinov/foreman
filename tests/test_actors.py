"""Who a record names, and how a surface shows them (ADR-0050 section 4)."""

from __future__ import annotations

from starlette.testclient import TestClient

from foreman.domain.actors import person_actor, person_id_of, token_actor
from foreman.manager.proposals import Proposals
from foreman.mutations import Mutations
from foreman.services import Services
from foreman.services.actors import show_actors
from foreman.store import ForemanStore
from sign_in_support import TEST_LOGIN, signed_in_dashboard_app

BASE = "/api/v1"


def _project(store: ForemanStore):
    return Mutations(store, via="tests").register_project(
        name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
    )


def test_an_actor_names_a_person_by_id() -> None:
    assert person_actor("person-1") == "person:person-1"
    assert person_id_of("person:person-1") == "person-1"
    assert person_id_of("agent:developer") is None
    assert person_id_of(None) is None


def test_a_payload_shows_people_by_login_and_tokens_by_name(database: str) -> None:
    signed_in_dashboard_app(database)
    with ForemanStore(database) as store:
        person = store.get_person_by_login(TEST_LOGIN)
        project = _project(store)
        token, _secret = store.create_api_token(project_id=project.id, name="tracker", created_by="tests")

        shown = show_actors(
            store,
            {
                "created_by": person_actor(person.id),
                "events": [{"by": token_actor(token.id)}, {"by": "agent:developer"}],
                "gone": "person:person-nobody",
                "text": "a person: someone",
                "count": 3,
            },
        )

    assert shown == {
        "created_by": TEST_LOGIN,
        "events": [{"by": "api:tracker"}, {"by": "agent:developer"}],
        "gone": "person:person-nobody",
        "text": "a person: someone",
        "count": 3,
    }


def test_the_signed_in_person_is_recorded_whatever_the_request_says(database: str) -> None:
    client = TestClient(signed_in_dashboard_app(database), base_url="https://testserver")
    with ForemanStore(database) as store:
        project = _project(store)
        person = store.get_person_by_login(TEST_LOGIN)

    filed = client.post(
        f"{BASE}/projects/{project.id}/backlog",
        json={"title": "Do it", "requested_by": "someone-else"},
    )
    assert filed.status_code < 300, filed.text
    task_id = filed.json()["task"]["id"] if "task" in filed.json() else filed.json()["id"]

    with ForemanStore(database) as store:
        task = store.get_task(task_id)
        events = [e for e in store.list_events(task_id=task_id) if "by" in e.payload]
    assert task.created_by == person_actor(person.id)
    assert events and {e.payload["by"] for e in events} == {person_actor(person.id)}
    assert client.get(f"{BASE}/tasks/{task_id}").json()["created_by"] == TEST_LOGIN


def test_the_manager_proposes_on_behalf_of_whose_message_it_answers(database: str) -> None:
    signed_in_dashboard_app(database)
    with ForemanStore(database) as store:
        project = _project(store)
        person = store.get_person_by_login(TEST_LOGIN)
        message_id, _reply = store.start_meta_reply(
            project.id, text="Plan the next sprint", actor=person_actor(person.id)
        )

        proposal = Proposals(store, via="cli", actor="manager").create(
            project,
            reason="A sprint for the next work.",
            operations=[{"kind": "create_sprint", "title": "Next"}],
            proposed_by="manager",
            turn_id=message_id,
        )
        by_hand = Proposals(store, via="cli", actor="someone").create(
            project,
            reason="Another.",
            operations=[{"kind": "create_sprint", "title": "Later"}],
            proposed_by="someone",
        )
        turns, _more = store.list_meta_turns(project.id)
        shown = show_actors(store, Services(store).proposals.get_proposal(proposal.id))

    assert proposal.on_behalf_of == person.id
    assert by_hand.on_behalf_of is None
    assert [turn["by"] for turn in turns] == [person_actor(person.id), None]
    assert shown["on_behalf_of"] == TEST_LOGIN


def test_an_event_names_who_a_change_was_made_for(store: ForemanStore) -> None:
    project = _project(store)
    changes = Mutations(store, via="engine", actor="agent:developer", on_behalf_of="person-1")
    sprint = changes.create_sprint(project, title="First")
    task = changes.add_task(sprint, title="Do it")

    changes.block_task(task, "Waiting.")

    payloads = [event.payload for event in store.list_events(task_id=task.id)]
    assert payloads and all(
        (payload["by"], payload["on_behalf_of"]) == ("agent:developer", "person-1")
        for payload in payloads
        if "by" in payload
    )

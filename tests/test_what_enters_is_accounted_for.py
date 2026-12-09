"""What the composer cannot account for is refused where it enters (FOR-298).

Two ways in: a role's template, when the role is loaded or saved, and a
worker's report, at the route it posts its step's events to. A template with
a placeholder ``compose`` cannot fill is refused there, naming it, by the
check the composer itself makes (``domain/given.placeholders``); a step on
such a role already stored ends as an error with its run on record. A worker
may report one thing about what a step was given, a message it added after
the text handed over: anything else is refused at the route, and an accepted
one is the worker's word (``step.added``, ``worker_said``, by the worker),
which changes neither the run's kept text nor ``step.given``.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

import test_workers as worker_tests
from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from foreman.api.app import create_dashboard_app
from foreman.definitions.layers import DefinitionError, save_role
from foreman.definitions.roles import RoleLoadError, default_roles_dir, load_role_text, render_prompt_parts
from foreman.domain.facts import ENGINE_RAN, WORKER_SAID
from foreman.domain.given import (
    MESSAGE,
    STEP_ADDED,
    STEP_GIVEN,
    STEP_SENT,
    AssembledPrompt,
    PromptPart,
    TEMPLATE,
    FIELD,
    UnaccountedText,
    compose,
    placeholders,
)
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import workers
from foreman.runner.base import GIVEN_PART_EVENT, AgentEvent, InfrastructureError
from foreman.store import ForemanStore

BASE = "/api/v1"

#: A placeholder of each kind the composer cannot fill.
UNFILLABLE = {
    "an index": "{task_title[0]}",
    "an attribute": "{task_title.upper}",
    "a nested spec": "{task_title:{task_id}}",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _developer_text(template: str) -> str:
    """The shipped developer role's TOML, its template ending with ``template``."""

    text = (default_roles_dir() / "developer.toml").read_text(encoding="utf-8")
    shipped = tomllib.loads(text)["prompt"]["template"]
    assert '"""' not in template
    return text.replace(shipped, shipped + "\n" + template + "\n", 1)


# --- A role's template: refused when loaded or saved --------------------------------------------


@pytest.mark.parametrize("kind", list(UNFILLABLE))
def test_one_check_refuses_the_placeholder_for_the_composer_and_for_the_role(kind: str) -> None:
    placeholder = UNFILLABLE[kind]
    template = f"Do it: {placeholder}\n"
    # The composer refuses it, naming it...
    with pytest.raises(UnaccountedText) as composed:
        compose([PromptPart("template", template, place=TEMPLATE), PromptPart("task_title", "T", place=FIELD)])
    # ...by the same check, with the same words, the loader refuses the role with.
    with pytest.raises(UnaccountedText) as checked:
        placeholders(template)
    assert str(composed.value) == str(checked.value)
    assert placeholder.split(":")[0].rstrip("}") in str(checked.value)
    with pytest.raises(RoleLoadError) as loaded:
        load_role_text(_developer_text(placeholder), "developer.toml")
    assert str(checked.value) in str(loaded.value)


def test_a_name_alone_in_braces_and_a_literal_brace_are_filled() -> None:
    template = "Task {task_title}, {{literal}}, again {task_title}.\n"
    assert placeholders(template) == ("task_title",)
    assert compose(
        [PromptPart("template", template, place=TEMPLATE), PromptPart("task_title", "T", place=FIELD)]
    ) == "Task T, {literal}, again T.\n"
    for refused in ("{task_title!r}", "{task_title:>9}", "{}", "{0}", "a { b"):
        with pytest.raises(UnaccountedText):
            placeholders(refused)


@pytest.mark.parametrize("kind", list(UNFILLABLE))
def test_saving_a_role_whose_template_the_composer_cannot_fill_is_refused(store: ForemanStore, kind: str) -> None:
    store.initialize()
    placeholder = UNFILLABLE[kind]
    with pytest.raises(DefinitionError, match="cannot be filled") as refused:
        save_role(store, None, _developer_text(placeholder), changed_by="tests")
    assert placeholder.split(":")[0].rstrip("}") in str(refused.value)
    # Nothing was kept.
    from foreman.definitions.layers import project_definitions

    assert project_definitions(store, None).roles["developer"].prompt_template == (
        load_role_text((default_roles_dir() / "developer.toml").read_text(encoding="utf-8"), "d").prompt_template
    )


def test_the_shipped_roles_load_and_render_by_the_check() -> None:
    from foreman.definitions.roles import load_roles

    for role in load_roles(default_roles_dir()).values():
        assert role.template_variables == placeholders(role.prompt_template)
        rendered, parts = render_prompt_parts(role, {})
        prompt = AssembledPrompt.of(
            PromptPart(name, text, place=TEMPLATE if number == 0 else FIELD)
            for number, (name, text) in enumerate(parts)
        )
        prompt.accounts_for(rendered)


class AStoredRoleTheComposerCannotFill(OrchestratorTestCase):
    """A role stored before its template was checked: its step ends as an error, with its run on record."""

    def test_its_step_ends_as_an_error_with_its_run_on_record(self) -> None:
        for kind, placeholder in UNFILLABLE.items():
            repo_path, db_path = self.create_workspace()
            self.initialize_repo(repo_path)
            with self.subTest(kind=kind), ForemanStore(db_path) as store:
                store.initialize()
                project, _, task = self.seed_project(store, repo_path=repo_path)
                roles = dict(self.roles)
                developer = roles["developer"]
                # As a role loaded by an older version would be: no check made.
                roles["developer"] = replace(
                    developer, prompt_template=developer.prompt_template + "\n" + placeholder + "\n"
                )
                harness = ScriptedNativeRunner({})
                ForemanOrchestrator(
                    store,
                    roles=roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": harness},
                    runner_sleep=lambda _seconds: None,
                ).run_project(project.id)

                # Nothing was handed over...
                self.assertEqual(harness.call_count, 0)
                # ...and the step's run is on record, ended as an error that names the placeholder.
                [run] = [run for run in store.list_runs(task_id=task.id) if run.workflow_step == "develop"]
                self.assertEqual((run.status, run.outcome), ("failed", "error"))
                self.assertIn(placeholder.split(":")[0].rstrip("}"), run.outcome_detail or "")
                self.assertIn("cannot be made", run.outcome_detail or "")
                kinds = [event.event_type for event in store.list_events(run_id=run.id)]
                self.assertIn("agent.error", kinds)
                self.assertEqual([f for f in store.facts(task.id) if f.name == STEP_GIVEN], [])
                # The task is not left in progress with no run.
                self.assertNotEqual(store.get_task(task.id).status, "in_progress")


# --- A worker's report: refused at the route, or recorded as the worker's word --------------------


def _acquired(database: str):
    """A step queued for a worker and taken through the route: the client, its path, token and fencing."""

    with ForemanStore(database) as store:
        store.initialize()
        project, task = worker_tests._project_and_task(store)
        worker, credential = worker_tests._enrolled(store)
        following = worker_tests._queue(store, project, task)
        [step] = store.queued_worker_steps(worker.id)
        step_id = step.id
    client = TestClient(create_dashboard_app(database), base_url="https://testserver")
    taken = client.post(
        f"{BASE}/worker/steps/{step_id}/acquire", headers={"Authorization": f"Bearer {credential}"}
    )
    assert taken.status_code == 200, taken.text
    body = taken.json()
    return client, f"{BASE}/worker/steps/{step_id}/events", body["step_token"], body["fencing"], following


def _post(client, path: str, token: str, fencing: int, *events: tuple[str, dict]):
    return client.post(
        path,
        json={
            "fencing": fencing,
            "events": [
                {"seq": seq, "event_type": event_type, "payload": payload}
                for seq, (event_type, payload) in enumerate(events, start=1)
            ],
        },
        headers={"Authorization": f"Bearer {token}"},
    )


NOTE = {"name": "conflict_note", "text": "Note from the worker's machine: a.txt has markers.", "place": MESSAGE, "by": "worker"}


@pytest.mark.parametrize(
    "event_type, payload, said",
    [
        (GIVEN_PART_EVENT, {**NOTE, "place": "section"}, "not a part placed as 'section'"),
        (GIVEN_PART_EVENT, {**NOTE, "place": "template"}, "not a part placed as 'template'"),
        (GIVEN_PART_EVENT, {**NOTE, "place": "field"}, "not a part placed as 'field'"),
        (GIVEN_PART_EVENT, {**NOTE, "by": "foreman"}, "added by 'foreman' is not its to report"),
        (GIVEN_PART_EVENT, {**NOTE, "by": "a person"}, "added by 'a person' is not its to report"),
        (GIVEN_PART_EVENT, {**NOTE, "digest": "0" * 64}, "not digest"),
        (GIVEN_PART_EVENT, {**NOTE, "text": ""}, "has a name and a text"),
        ("agent.infra_error", {"error": "cut", "next_sends": "resume_message"}, "the server says it"),
        ("agent.prompt", {"text": "Something else."}, "the server says it"),
        ("agent.worker_acquired", {"worker": "someone-else"}, "the server says it"),
        ("engine.merge", {"sha": "abc"}, "agent.*, signal.*, command.* only"),
        ("workflow.step_started", {"step": "develop"}, "agent.*, signal.*, command.* only"),
    ],
)
def test_the_route_refuses_what_a_worker_may_not_report(database: str, event_type, payload, said) -> None:
    client, path, token, fencing, following = _acquired(database)
    try:
        # With an event it may post before it, the whole batch is refused.
        answer = _post(client, path, token, fencing, ("agent.message", {"text": "hi"}), (event_type, payload))
        assert answer.status_code == 400, answer.text
        assert said in answer.json()["error"]
        with ForemanStore(database) as store:
            assert store._connection.execute("SELECT count(*) FROM worker_step_events").fetchone()[0] == 0
    finally:
        following.close()


def test_the_route_takes_a_message_a_worker_added_after_the_text(database: str) -> None:
    client, path, token, fencing, following = _acquired(database)
    try:
        # Its place and its author may go unsaid: a message, by the worker.
        bare = {key: value for key, value in NOTE.items() if key not in ("place", "by")}
        answer = _post(client, path, token, fencing, (GIVEN_PART_EVENT, NOTE), (GIVEN_PART_EVENT, bare))
        assert answer.status_code == 200, answer.text
        assert answer.json()["acknowledged"] == 2
    finally:
        following.close()


class TheWorkersWord(OrchestratorTestCase):
    """A task whose agent steps run on a worker, through the worker program and the route."""

    def test_a_message_a_worker_added_is_its_word_and_changes_neither_the_run_s_text_nor_step_given(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            store.save_project(project)
            _, credential = worker_tests._enrolled(store)

            def noted_then_developed(config):
                # What a worker's checkout reports when it added a note (``worker/program.py``).
                yield AgentEvent(GIVEN_PART_EVENT, dict(NOTE))
                yield from self._native_developer_success(config)

            harness = ScriptedNativeRunner(
                {
                    # The server's own retry: its choice of text is the engine's.
                    1: InfrastructureError("transient backend failure"),
                    2: noted_then_developed,
                    3: lambda config: self._native_reviewer_approve(config),
                }
            )
            stop, thread = worker_tests._start_worker(str(db_path), credential, harness)
            try:
                ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                ).run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)
            self.assertEqual(store.get_task(task.id).status, "done")

            facts = store.facts(task.id)
            given = next(f for f in facts if f.name == STEP_GIVEN and f.step == "develop")
            run = next(r for r in store.list_runs(task_id=task.id) if r.id == given.run_id)
            # What the worker's harness was started with is the text the server handed over.
            self.assertEqual(harness.captures[1].prompt, run.prompt_text)

            # The worker's word: its own level, by the worker, about the attempt it took.
            [added] = [f for f in facts if f.name == STEP_ADDED]
            self.assertEqual((added.level, added.actor, added.run_id), (WORKER_SAID, "worker:box", run.id))
            self.assertEqual(added.value["attempt"], 2)
            self.assertEqual(
                added.value["added"],
                [{"name": NOTE["name"], "place": MESSAGE, "digest": _sha(NOTE["text"]), "size": len(NOTE["text"].encode())}],
            )
            self.assertEqual(added.value["digest"], _sha(compose([PromptPart("p", run.prompt_text), PromptPart("n", NOTE["text"])])))
            self.assertEqual(added.subject.artefact, added.value["digest"])

            # The engine's own retry sent the prompt again: nothing of the engine's to record
            # (``step.sent`` is the engine's alone), and the worker's note is not made the engine's.
            self.assertEqual([f for f in facts if f.name == STEP_SENT], [])
            self.assertEqual(harness.captures[0].prompt, harness.captures[1].prompt)

            # The run keeps the text the server handed over, which step.given is of; its parts are the engine's.
            self.assertEqual(_sha(run.prompt_text), given.value["digest"])
            self.assertNotIn(NOTE["text"], run.prompt_text)
            self.assertNotIn(NOTE["name"], [part["name"] for part in given.value["parts"]])
            self.assertEqual(given.level, ENGINE_RAN)


def test_a_part_on_a_stream_no_worker_took_is_not_read() -> None:
    from foreman.engine.step_given import SentLog

    sent = SentLog()
    prompt = AssembledPrompt.of([PromptPart("prompt", "Do it.")])
    sent.handed_over(prompt, None)
    sent.take(GIVEN_PART_EVENT, dict(NOTE))
    assert not sent.to_record()
    sent.take("agent.worker_acquired", {"worker": "box"})
    sent.take(GIVEN_PART_EVENT, {**NOTE, "place": "section"})
    sent.take(GIVEN_PART_EVENT, {**NOTE, "by": "foreman"})
    assert not sent.to_record()
    sent.take(GIVEN_PART_EVENT, dict(NOTE))
    [attempt] = sent.worker_added()
    assert attempt.worker == "box" and not sent.engine_sent_otherwise()

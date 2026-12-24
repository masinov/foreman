"""An agent's step reports a resource it made outside its working copy (ADR agents-report-resources, FOR-367)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from foreman.cli import main
from foreman.definitions.needs import usable_resources, workflow_need_errors
from foreman.definitions.roles import RESOURCE_SIGNAL_NOTE, default_roles_dir, load_roles, signal_format_doc
from foreman.domain.resources import DECIDED_BY_NOBODY
from foreman.domain.settings import ProjectSettings
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.mutations import MutationError, Mutations, NotAllowed, resources, workers
from foreman.runner.base import AgentEvent
from foreman.runner.claude_code import ClaudeCodeRunner
from foreman.runner.codex import CodexRunner
from foreman.runner.signals import extract_signal_events
from foreman.services import resources as resource_reads
from foreman.store import ForemanStore
from tests.test_resources import BASE, _client, _person, _project, _task
from tests.test_runner_agy import INIT, _config as agy_config, _runner as agy_runner, _step
from tests.test_step_resources import _workflow
from tests.test_workers import _enrolled, _start_worker

REPORT = {
    "name": "demo-db",
    "where": "db.example, database demo",
    "remove_how": "dropdb -h db.example demo",
    "secret_ref": "env:DEMO_PASSWORD",
}


def _line(**fields: object) -> str:
    return "FOREMAN_SIGNAL: " + json.dumps({"type": "resource", **REPORT, **fields})


def _read(text: str) -> AgentEvent:
    _, (event,) = extract_signal_events(text)
    return event


class _Step:
    """A step of a task, whose agent sends signals."""

    def __init__(self, store: ForemanStore, project, key: str = "ALP-1") -> None:
        self.store, self.project = store, store.get_project(project.id)
        self.engine = ForemanOrchestrator(store)
        self.task = store.get_task(f"t-{key}") or _task(store, project, key, "develop")

    def send(self, step: str = "develop", role: str = "developer", **fields: object) -> None:
        self.send_event(_read(_line(**fields)), step=step, role=role)

    def send_event(self, event: AgentEvent, step: str = "develop", role: str = "developer") -> None:
        run = self.engine.records.create_running_run(
            self.task, role_id=role, workflow_step=step, agent_backend="claude_code"
        )
        self.engine.signals.persist_agent_event(
            run, self.task, self.project, role, AgentEventRecord(event.event_type, payload=event.payload)
        )

    def recorded(self, name: str = "demo-db"):
        return self.store.find_resource(name, project_id=self.project.id)

    def events(self, event_type: str) -> list[dict]:
        return [e.payload for e in self.store.list_events(task_id=self.task.id) if e.event_type == event_type]


@pytest.fixture
def step(database: str):
    with ForemanStore(database) as store:
        store.initialize()
        yield _Step(store, _project(store))


# --- The signal, from every backend -----------------------------------------


def _from_claude_code(text: str) -> list[AgentEvent]:
    line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    return list(ClaudeCodeRunner()._parse_stream_line(line, working_dir=Path("/tmp")))


def _from_codex(text: str) -> list[AgentEvent]:
    return list(
        CodexRunner()._parse_item_event(
            "item/completed", {"type": "agentMessage", "id": "i", "text": text},
            message_buffers={}, working_dir=Path("/tmp"),
        )
    )  # fmt: skip


def _from_agy(text: str) -> list[AgentEvent]:
    runner, _, _ = agy_runner([
        INIT,
        _step(1, "DONE", "agent_response", text_delta=text),
        {"event": "result", "result": {"status": "SUCCESS", "response": text}},
    ])  # fmt: skip
    return list(runner.run(agy_config()))


@pytest.mark.parametrize("backend", [_from_claude_code, _from_codex, _from_agy])
def test_every_backend_reads_the_same_signal(backend) -> None:
    events = [event for event in backend(f"Made it.\n{_line()}\n") if event.event_type.startswith("signal.")]
    assert [(event.event_type, event.payload) for event in events] == [("signal.resource", REPORT)]


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"name": None}, "'name'"),
        ({"where": "  "}, "'where'"),
        ({"remove_how": None}, "'remove_how'"),
        ({"name": "Two words"}, "not a resource's name"),
        ({"name": ["a"]}, "must be text"),
        ({"where": "x" * 2001}, "the limit is 2000"),
        ({"secret_ref": "hunter2"}, "by reference only"),
        ({"secret_ref": "password:hunter2"}, "by reference only"),
        ({"secret_ref": "secret:hunter2"}, "by reference only"),
        ({"secret_ref": "postgresql://ana:hunter2@db/x"}, "by reference only"),
        ({"where": "postgresql://ana:hunter2@db/x"}, "Where it is holds a secret"),
        ({"remove_how": "PGPASSWORD=hunter2 dropdb demo"}, "holds a secret written out (what follows `PGPASSWORD`)"),
        ({"name": "sk-hunter2hunter2hunter2"}, "'name' holds a secret"),
        ({"password": "hunter2"}, "holds a secret"),
    ],
)
def test_a_malformed_report_or_one_with_a_secret_is_refused_without_the_secret(fields, why) -> None:
    event = _read(_line(**fields))
    assert (event.event_type, event.payload["signal"]) == ("signal.invalid", "resource")
    assert why in event.payload["reason"]
    assert "hunter2" not in json.dumps(event.payload)


@pytest.mark.parametrize(
    "fields",
    [{"secret_ref": "hunter2"}, {"where": "postgresql://ana:hunter2@db/x"}, {"remove_how": "rm --token hunter2"}],
)
def test_the_engine_checks_again_what_a_worker_sends(step, fields) -> None:
    step.send_event(AgentEvent("signal.resource", payload={**REPORT, **fields}))
    [kept] = step.events("signal.invalid")
    assert kept["signal"] == "resource" and "by reference only" in kept["reason"]
    assert step.recorded() is None
    events = step.store._connection.execute("SELECT string_agg(payload_json::text, '') FROM events").fetchone()[0]
    assert "hunter2" not in events


def test_text_that_is_not_json_keeps_nothing_of_a_report() -> None:
    event = _read('FOREMAN_SIGNAL: {"type": "resource", "secret_ref": "hunter2"')
    assert event.payload == {"signal": "resource", "reason": "invalid JSON"}


# --- What is recorded -------------------------------------------------------


def test_a_report_is_recorded_only_made_by_the_task_and_not_confirmed(step) -> None:
    step.send(name="Demo-DB")
    made = step.recorded()
    assert (made.location, made.remove_how, made.secret_ref) == tuple(
        REPORT[key] for key in ("where", "remove_how", "secret_ref")
    )
    assert (made.decided_by, made.holders, made.manager) == (DECIDED_BY_NOBODY, None, "")
    assert made.made_by_task.task_key == "ALP-1"
    assert (made.reported_by, made.confirmed_at, made.waits_confirmation) == ("agent:developer", None, True)
    [said] = step.events("engine.resource_reported")
    assert said["name"] == "demo-db"
    # Neither the task nor anything else is stopped.
    assert step.store.get_task(step.task.id).status == step.task.status


def test_the_same_report_again_changes_nothing_also_once_corrected_or_removed(step) -> None:
    step.send()
    step.send()
    # From another step of the task too, by another role.
    step.send(step="plan", role="planner")
    at = {"project_id": step.project.id}
    resources.change_resource(step.store, "demo-db", location="elsewhere", actor="ana", **at)
    step.send()
    assert step.recorded().location == "elsewhere"
    resources.remove_resource(step.store, "demo-db", **at)
    step.send()
    assert step.recorded() is None
    assert len(step.events("engine.resource_reported")) == 1
    assert step.events("signal.rejected") == []


def test_a_name_in_use_is_refused_once_with_the_reason(step) -> None:
    store = step.store
    resources.add_resource(store, "bucket", project_id=step.project.id)
    resources.add_resource(store, "staging", host_level=True)
    workers.add_worker(store, name="box", resources=[("gpu", 1)])
    for name in ("bucket", "staging", "gpu", "merge", "steps.codex"):
        step.send(name=name)
        step.send(name=name)
    assert [event["signal"] for event in step.events("signal.rejected")] == ["resource"] * 5
    reasons = [event["reason"] for event in step.events("signal.rejected")]
    assert reasons[0] == "The project already has a resource named bucket."
    assert not any(r.waits_confirmation for r in store.list_resources())
    # What this task reported is in use as well, when the report says something else.
    step.send()
    step.send(where="elsewhere")
    assert "already has a resource named demo-db" in step.events("signal.rejected")[-1]["reason"]
    assert step.recorded().location == REPORT["where"]
    # Another project's name is free here, and says nothing of the other.
    beta = _Step(store, _project(store, "Beta"), "BET-1")
    beta.send()
    assert beta.recorded() is not None


def test_a_role_that_may_not_send_it_records_nothing(step) -> None:
    step.send(role="code_reviewer")
    assert step.recorded() is None
    assert "may not emit resource" in step.events("signal.rejected")[0]["reason"]


def test_a_task_reports_at_most_its_limit(step) -> None:
    step.project = replace(step.project, settings={**step.project.settings, "max_filings_per_task": 2})
    for name in ("one", "two", "three", "one"):
        step.send(name=name)
    assert [step.recorded(name) is not None for name in ("one", "two", "three")] == [True, True, False]
    [refused] = step.events("signal.rejected")
    assert "max_filings_per_task = 2" in refused["reason"]
    # Its findings and tasks have their own count.
    assert step.store.agent_filings_count(step.project.id, "ALP-1") == 0


def test_an_error_in_recording_it_does_not_stop_the_step(step, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("disk")

    monkeypatch.setattr("foreman.engine.signals.report_resource", broken)
    step.send()
    assert "Could not be recorded" in step.events("signal.rejected")[0]["reason"]


# --- An owner decides -------------------------------------------------------


def test_no_step_may_name_it_until_an_owner_confirms_it(step) -> None:
    store, project = step.store, step.project
    step.send(name="staging")
    settings = ProjectSettings.from_raw(project.settings)

    def errors() -> list[str]:
        return workflow_need_errors(store, project, _workflow(), settings)

    [refused] = errors()
    assert f"foreman resource confirm staging --project {project.id}" in refused
    assert not usable_resources(store, project, settings).knows("staging")

    confirmed = resources.confirm_resource(store, "staging", project_id=project.id, actor="ana")
    assert (confirmed.confirmed_by, confirmed.waits_confirmation) == ("ana", False)
    assert confirmed.location == REPORT["where"] and confirmed.changed_at is None
    assert errors() == []
    with pytest.raises(MutationError, match="does not wait to be confirmed"):
        resources.confirm_resource(store, "staging", project_id=project.id, actor="bob")


def test_a_reported_name_does_not_hide_a_workers_resource_until_confirmed(step) -> None:
    step.send(name="gpu")
    workers.add_worker(step.store, name="box", resources=[("gpu", 1)])
    usable = usable_resources(step.store, step.project, ProjectSettings.from_raw(step.project.settings))
    assert "gpu" in usable.of_workers and "gpu" not in usable.single


def test_only_an_owner_of_the_project_decides(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada, bob = _person(store, "ada"), _person(store, "bob")
        alpha = _project(store, by=ada)
        Mutations(store, via="tests", person=ada).add_member(alpha, "bob")
        _Step(store, alpha).send()
        at = {"project_id": alpha.id}
        for decide in (
            lambda who: resources.confirm_resource(store, "demo-db", person=who, **at),
            lambda who: resources.change_resource(store, "demo-db", person=who, location="x", **at),
            lambda who: resources.remove_resource(store, "demo-db", person=who, **at),
        ):
            with pytest.raises(NotAllowed, match="owner"):
                decide(bob)
        assert store.find_resource("demo-db", **at).waits_confirmation
        resources.confirm_resource(store, "demo-db", person=ada, actor=f"person:{ada.id}", **at)
    listing = _client(database, "bob").get(f"{BASE}/projects/{alpha.id}/resources").json()
    [shown] = [r for r in listing["resources"] if r["name"] == "demo-db"]
    assert (shown["reported_by"], shown["waits_confirmation"], shown["confirmed_by"]) == ("agent:developer", False, "ada")


def test_the_terminal_lists_what_waits_and_confirms_corrects_or_removes_it(
    database: str, capsys, monkeypatch
) -> None:
    monkeypatch.setattr("foreman.cli.resources.acting_name", lambda store: "ana")
    with ForemanStore(database) as store:
        store.initialize()
        alpha = _project(store)
        step = _Step(store, alpha)
        for name in ("one", "two", "three"):
            step.send(name=name)
    at = ["--project", alpha.id, "--db", database]

    def run(*arguments: str) -> str:
        capsys.readouterr()
        assert main(["resource", *arguments]) == 0
        return capsys.readouterr().out

    for listing in (run("list", *at), run("list", "--db", database)):
        assert f"- one | project {alpha.id} | recorded only | reported by an agent, not yet confirmed | " in listing
        assert "Waiting for an owner to confirm: 3" in listing
        assert f"- foreman resource confirm one --project {alpha.id}" in listing
    assert "Reported by agent:developer, not yet confirmed" in run("show", "one", *at)
    assert main(["task", "show", "ALP-1", "--db", database]) == 0
    assert "Resource it made: one at the project | reported by an agent, not yet confirmed" in capsys.readouterr().out

    assert "Resource confirmed" in run("confirm", "one", *at)
    assert "Reported by agent:developer, confirmed by ana at " in run("show", "one", *at)
    # A correction is an owner's word on the record: it confirms it.
    run("change", "two", "--where", "db2.example", "--secret-ref", "vault:kv/two", *at)
    two = json.loads(run("show", "two", *at, "--json"))["resource"]
    assert (two["location"], two["secret_ref"], two["remove_how"]) == ("db2.example", "vault:kv/two", REPORT["remove_how"])
    assert (two["waits_confirmation"], two["confirmed_by"], two["changed_by"]) == (False, "ana", "ana")
    run("remove", "three", *at)
    listing = run("list", *at)
    assert "three" not in listing and "Waiting for an owner" not in listing
    assert main(["resource", "change", "two", "--where", "postgresql://ana:hunter2@db/x", *at]) == 1
    assert "hunter2" not in capsys.readouterr().err


def test_a_resource_a_person_records_does_not_wait(step) -> None:
    resources.add_resource(step.store, "bucket", project_id=step.project.id, actor="ana")
    shown = resource_reads.show_resource(step.store, "bucket", project_id=step.project.id)["resource"]
    assert (shown["reported_by"], shown["waits_confirmation"]) == (None, False)


# --- The instructions -------------------------------------------------------


def test_the_developer_is_told_when_to_report_one() -> None:
    roles = load_roles(default_roles_dir())
    told = " ".join(signal_format_doc(roles["developer"].signals).split())
    assert " ".join(RESOURCE_SIGNAL_NOTE.split()) in told
    for words in ("still there when your step ends", "never the secret itself", "remove within the step is not reported"):
        assert words in told
    assert RESOURCE_SIGNAL_NOTE not in signal_format_doc(roles["code_reviewer"].signals)


# --- A whole task, on the server and on a worker ----------------------------


class ReportedInATaskTests(OrchestratorTestCase):
    def _run(self, *, on_a_worker: bool) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            harness = ScriptedNativeRunner({
                1: lambda config: (
                    *_from_claude_code(f"{_line()}\n{_line(name='bad', secret_ref='hunter2')}"),
                    *self._native_developer_success(config),
                ),
                2: lambda config: self._native_reviewer_approve(config),
            })  # fmt: skip
            stop = None
            if on_a_worker:
                project.settings["steps_run_on"] = "worker"
                _, credential = _enrolled(store)
                stop, thread = _start_worker(str(db_path), credential, harness)
            store.save_project(project)
            try:
                result = ForemanOrchestrator(
                    store, roles=self.roles, workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({}) if on_a_worker else harness},
                    runner_sleep=lambda _seconds: None,
                ).run_project(project.id)  # fmt: skip
            finally:
                if stop is not None:
                    stop.set()
                    thread.join(timeout=15)
            # It waits for an owner, and the task merged.
            self.assertEqual(result.stop_reason, "sprint_resolved")
            self.assertEqual(store.get_task(task.id).status, "done")
            made = store.find_resource("demo-db", project_id=project.id)
            self.assertTrue(made.waits_confirmation)
            self.assertEqual(made.made_by_task.task_id, task.id)
            self.assertIsNone(store.find_resource("bad", project_id=project.id))
            [refused] = [e for e in store.list_events(task_id=task.id) if e.event_type == "signal.invalid"]
            self.assertIn("by reference only", refused.payload["reason"])

    def test_on_the_server(self) -> None:
        self._run(on_a_worker=False)

    def test_on_a_worker(self) -> None:
        self._run(on_a_worker=True)

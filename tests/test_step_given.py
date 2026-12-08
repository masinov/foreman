"""What a step was given is on record: the named parts of its prompt, each with its digest (FOR-274)."""

from __future__ import annotations

import hashlib
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

import prompt_scenarios as scenarios
import test_workflow_gates as gates_tests
from test_facts import _reviewer_runs_its_tests_then_approves
from test_task_responsible import _client, _person
from test_workers import _enrolled, _start_worker
from engine_support import OrchestratorTestCase, ScriptedNativeRunner
from foreman.cli import main
from foreman.domain.facts import ENGINE_ACTOR, ENGINE_RAN, Fact
from foreman.domain.given import STEP_GIVEN, TEMPLATE, AssembledPrompt, PromptPart, Source, given_value
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.runner.base import AgentEvent, AgentRunConfig, InfrastructureError
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _given(store: ForemanStore, task_id: str) -> list[Fact]:
    return [fact for fact in store.facts(task_id) if fact.name == STEP_GIVEN]


def _assembled(name: str, tmp_path: Path) -> tuple[AssembledPrompt, scenarios.Scenario]:
    scenario = next(s for s in scenarios.SCENARIOS if s.name == name)
    given = scenarios.inputs(scenario, tmp_path / name)
    return (
        given["prompts"].assemble(
            given["role"], given["project"], given["task"], given["carried"],
            context_projection=given["projection"], freezes=given["freezes"],
        ),
        scenario,
    )


# --- The prompt's text is unchanged -----------------------------------------------------------


@pytest.mark.parametrize("scenario", scenarios.SCENARIOS, ids=lambda s: s.name)
def test_the_prompt_is_the_text_it_was_before_its_parts_were_named(scenario, tmp_path: Path) -> None:
    given = scenarios.inputs(scenario, tmp_path / "repo")
    args = (given["role"], given["project"], given["task"], given["carried"])
    kwargs = {"context_projection": given["projection"], "freezes": given["freezes"]}
    before = scenarios.before_text(scenario)
    assert given["prompts"].assemble(*args, **kwargs).text == before
    assert given["prompts"].build(*args, **kwargs) == before


# --- The parts, in order, with their digests and records ----------------------------------------


def test_the_parts_are_named_in_the_order_the_prompt_reads_them_with_their_records(tmp_path: Path) -> None:
    prompt, scenario = _assembled("developer-feedback-documents-plan", tmp_path)
    names = [part.name for part in prompt.parts]
    assert names[0] == "template"
    assert names[-1] == "task_documents"
    assert len(names) == len(set(names))
    # The order the prompt reads them in: each part's text is found after the one before.
    at = 0
    for part in prompt.parts[1:]:
        if part.text:
            found = prompt.text.find(part.text, at)
            assert found >= 0, part.name
            at = found
    for earlier, later in (("task_title", "acceptance_criteria"), ("plan", "previous_feedback"),
                           ("previous_feedback", "record_format")):
        assert names.index(earlier) < names.index(later)

    records = {part.name: [s.as_dict() for s in part.sources] for part in prompt.parts if part.sources}
    assert records == {
        "template": [{"kind": "role", "id": "developer"}],
        "plan": [{"kind": "run", "id": "run-plan"}],
        "previous_feedback": [{"kind": "run", "id": "run-review"}],
        "task_documents": [{"kind": "document", "id": "docs/adr/ADR-0001.md#Decision@" + "a" * 40}],
    }
    entries = {entry["name"]: entry for entry in prompt.entries()}
    feedback = "The reviewer asks for a test of the order."
    assert entries["previous_feedback"] == {
        "name": "previous_feedback", "place": "field", "digest": _sha(feedback), "size": len(feedback),
        "records": [{"kind": "run", "id": "run-review"}],
    }
    assert entries["branch_name"] == {"name": "branch_name", "place": "field", "digest": _sha(""), "size": 0}
    assert entries["template"]["place"] == "template"
    assert entries["task_documents"]["place"] == "section"
    assert prompt.describe()["digest"] == _sha(scenarios.before_text(scenario))


def test_the_same_part_has_the_same_digest_and_a_changed_one_another(tmp_path: Path) -> None:
    first, _ = _assembled("developer-first", tmp_path)
    second, _ = _assembled("developer-feedback-documents-plan", tmp_path)
    one = {entry["name"]: entry["digest"] for entry in first.entries()}
    two = {entry["name"]: entry["digest"] for entry in second.entries()}
    for same in ("task_title", "acceptance_criteria", "sprint_context", "repo_instructions", "record_format"):
        assert one[same] == two[same], same
    # The feedback carried, and the template the plan was placed in, changed between the two.
    assert one["previous_feedback"] != two["previous_feedback"]
    assert one["template"] != two["template"]
    assert "plan" not in one and "plan" in two


def test_a_section_added_after_is_a_part_of_its_own_and_a_message_alone_is_the_whole() -> None:
    prompt = AssembledPrompt.of([PromptPart("template", "Do it.\n", place=TEMPLATE)])
    with_notes = prompt.section("guidance", "## Guidance\n- faster", [Source("note", "event-1")])
    assert [part.name for part in with_notes.parts] == ["template", "guidance"]
    assert with_notes.parts[1].text == "## Guidance\n- faster"
    assert with_notes.text == "Do it.\n\n## Guidance\n- faster\n"
    assert with_notes.section("guidance", "") is with_notes
    resumed = AssembledPrompt().message("retry_instruction", "Return your record.")
    assert [(part.name, part.text) for part in resumed.parts] == [("retry_instruction", "Return your record.")]
    assert resumed.text == "Return your record."
    value = given_value(with_notes, resumes_session=False)
    assert value["digest"] == _sha(with_notes.text)
    assert value["parts"][1]["records"] == [{"kind": "note", "id": "event-1"}]
    assert value["files"] == []


# --- Written when the prompt is handed over -----------------------------------------------------


class _Recorder:
    """A runner that keeps the prompt each step was started with."""

    def __init__(self, behaviours) -> None:
        self.inner = gates_tests._ScriptedRunner(behaviours)
        self.prompts: list[str] = []

    def run(self, config: AgentRunConfig):
        self.prompts.append(config.prompt)
        yield from self.inner.run(config)


def _check_fact_of_run(test, store: ForemanStore, fact: Fact, received: str, repo: Path) -> None:
    run = next(run for run in store.list_runs(task_id=fact.owner_id) if run.id == fact.run_id)
    test.assertEqual((fact.level, fact.actor), (ENGINE_RAN, ENGINE_ACTOR))
    test.assertEqual(fact.step, run.workflow_step)
    test.assertEqual(fact.visit, 1)
    # What the agent received is what the run keeps, and the fact's digest is of it.
    test.assertEqual(received, run.prompt_text)
    test.assertEqual(fact.value["digest"], _sha(received))
    test.assertEqual(fact.value["size"], len(received.encode("utf-8")))
    test.assertEqual(fact.subject.artefact, _sha(received))
    test.assertTrue(fact.subject.commit)
    names = [part["name"] for part in fact.value["parts"]]
    test.assertEqual(names[0], "template")
    test.assertIn("task_title", names)
    test.assertEqual(fact.value["parts"][0]["records"], [{"kind": "role", "id": run.role_id}])
    for part in fact.value["parts"]:
        test.assertEqual(set(part) - {"records"}, {"name", "place", "digest", "size"})
    # The files written for it to read, with their digests as they were written.
    paths = [given["path"] for given in fact.value["files"]]
    test.assertTrue(any(path.endswith(".foreman/context.md") for path in paths), paths)
    test.assertTrue(any(path.endswith(".foreman/status.md") for path in paths), paths)
    for given in fact.value["files"]:
        test.assertEqual(len(given["digest"]), 64)


class HandedOverOnTheServer(unittest.TestCase):
    # The merge gate's tests' repository and task, not their tests.
    _workspace = gates_tests.MergeGateFlowTests._workspace
    _seed = gates_tests.MergeGateFlowTests._seed
    _developer = gates_tests.MergeGateFlowTests._developer

    def test_every_agent_step_writes_what_it_was_given_when_its_prompt_is_handed_over(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder([self._developer(repo), _reviewer_runs_its_tests_then_approves])
            ForemanOrchestrator(store, agent_runners={"claude_code": runner}).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")

            given = _given(store, task.id)
            self.assertEqual([fact.step for fact in given], ["develop", "review"])
            for fact, received in zip(given, runner.prompts, strict=True):
                _check_fact_of_run(self, store, fact, received, repo)
            develop, review = given
            # The reviewer was given the developer's report: its run is named.
            develop_run_id = develop.run_id
            report = next(p for p in review.value["parts"] if p["name"] == "developer_report")
            self.assertEqual(report["records"], [{"kind": "run", "id": develop_run_id}])
            # Written before the step ended: before the step's own facts in the ledger.
            names = [fact.name for fact in store.facts(task.id)]
            self.assertLess(names.index("step.given"), names.index("step.changes"))

            # task show --json carries, for each run, what it was given.
            history = _show_json(str(db_path), task.id)
            by_run = {run["id"]: run["given"] for run in history["runs"]}
            self.assertEqual(by_run[develop.run_id], develop.value)
            self.assertEqual(by_run[review.run_id], review.value)
            builtins = [run for run in history["runs"] if run["role_id"].startswith("_builtin:")]
            self.assertTrue(builtins)
            self.assertTrue(all(run["given"] is None for run in builtins))

    def test_a_step_that_is_lost_still_has_what_it_was_given(self) -> None:
        repo, db_path = self._workspace()

        def lost(config: AgentRunConfig):
            yield AgentEvent("agent.started", payload={"command": "fake"})
            raise EngineShutdown("the engine was stopped")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder([lost])
            with self.assertRaises(EngineShutdown):
                ForemanOrchestrator(store, agent_runners={"claude_code": runner}).run_project(project.id)
            [run] = [run for run in store.list_runs(task_id=task.id) if run.workflow_step == "develop"]
            self.assertEqual(run.status, "killed")
            [fact] = _given(store, task.id)
            self.assertEqual(fact.run_id, run.id)
            self.assertEqual(fact.value["digest"], _sha(runner.prompts[0]))


    def test_a_corrective_retry_records_what_it_was_given_with_its_session(self) -> None:
        repo, db_path = self._workspace()

        def no_decision(config: AgentRunConfig):
            yield AgentEvent("agent.started", payload={"command": "fake"})
            yield AgentEvent("agent.message", payload={"text": "Looks fine to me.", "phase": "result"})
            yield AgentEvent("agent.completed", payload={"session_id": "review-session"})

        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder([self._developer(repo), no_decision, _reviewer_runs_its_tests_then_approves])
            ForemanOrchestrator(store, agent_runners={"claude_code": runner}).run_project(project.id)

            given = _given(store, task.id)
            self.assertEqual([fact.step for fact in given], ["develop", "review", "review"])
            first, retry = given[1], given[2]
            self.assertNotEqual(first.run_id, retry.run_id)
            self.assertEqual(retry.value["digest"], _sha(runner.prompts[2]))
            # The retry resumes the review's session: it is sent the correction alone,
            # and would start with the whole prompt and the correction if refused.
            self.assertTrue(retry.value["resumes_session"])
            self.assertEqual([part["name"] for part in retry.value["parts"]], ["retry_instruction"])
            fallback = retry.value["fallback"]
            self.assertEqual(fallback["parts"][-1]["name"], "retry_instruction")
            self.assertEqual(
                [part["digest"] for part in fallback["parts"][:-1]],
                [part["digest"] for part in first.value["parts"]],
            )


def _show_json(database: str, task_id: str) -> dict:
    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "show", task_id, "--json", "--db", database]) == 0
    return json.loads(out.getvalue())


# --- On a worker ---------------------------------------------------------------------------------


class HandedOverToAWorker(OrchestratorTestCase):
    def test_a_step_queued_for_a_worker_writes_what_it_was_given(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        received: list[str] = []

        def keep(handler):
            def run(config):
                received.append(config.prompt)
                return handler(config)

            return run

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["default_model"] = "claude-sonnet-4-6"
            project.settings["steps_run_on"] = "worker"
            store.save_project(project)
            _, credential = _enrolled(store)
            harness = ScriptedNativeRunner(
                {
                    # The first try is lost to the link: the step is queued again,
                    # and its run still has one record of what it was given.
                    1: InfrastructureError("transient backend failure"),
                    2: keep(lambda config: self._native_developer_success(config)),
                    3: keep(lambda config: self._native_reviewer_approve(config)),
                }
            )
            stop, thread = _start_worker(str(db_path), credential, harness)
            try:
                result = ForemanOrchestrator(
                    store,
                    roles=self.roles,
                    workflows=self.workflows,
                    agent_runners={"claude_code": ScriptedNativeRunner({})},
                    runner_sleep=lambda _seconds: None,
                ).run_project(project.id)
            finally:
                stop.set()
                thread.join(timeout=15)

            self.assertEqual(result.stop_reason, "sprint_resolved")
            given = _given(store, task.id)
            self.assertEqual([fact.step for fact in given], ["develop", "review"])
            for fact, prompt in zip(given, received, strict=True):
                _check_fact_of_run(self, store, fact, prompt, repo_path)

        response = _api_task(str(db_path), task.id)
        runs = {run["id"]: run for run in response["runs"]}
        for fact in given:
            self.assertEqual(runs[fact.run_id]["given"], fact.value)


def _api_task(database: str, task_id: str) -> dict:
    """The task as ``GET /api/v1/tasks/<id>`` gives it to the server's administrator."""

    with ForemanStore(database) as store:
        if store.get_person_by_login("olga") is None:
            _person(store, "olga", administrator=True)
    response = _client(database, "olga").get(f"/api/v1/tasks/{task_id}")
    assert response.status_code == 200, response.text
    return response.json()

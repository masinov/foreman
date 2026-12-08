"""What a step was given is what the agent got (FOR-296).

The text an agent is sent is built from named parts by one function
(``domain/given.compose``), and the record is of that text: a note the engine
adds is a part, a text the parts do not make is refused, what the runner or a
worker adds after the hand-over is reported back and written with the run
(``step.sent``), and the run keeps the text the digests are of.
"""

from __future__ import annotations

import hashlib
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import prompt_scenarios as scenarios
import test_workflow_gates as gates_tests
from test_facts import _reviewer_runs_its_tests_then_approves
from foreman.definitions.question import answer_message
from foreman.definitions.roles import DEFAULT_RUN_SCOPE
from foreman.domain.given import (
    FIELD,
    MESSAGE,
    SECTION,
    STEP_GIVEN,
    STEP_SENT,
    TEMPLATE,
    AssembledPrompt,
    PromptPart,
    UnaccountedText,
    compose,
    digest,
    given_value,
    rebuild,
)
from foreman.domain.guidance import GuidanceNote, guidance_section, prompt_with_guidance
from foreman.engine.agent_step import CODEX_POSTGRES_NOTE, NO_REVIEW_DATABASE_NOTE, AgentStepRunner
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.output_contract import retry_correction, with_retry_instruction
from foreman.engine.step_given import RESUME_PART, Handover, step_given_writer
from foreman.runner.base import (
    GIVEN_PART_EVENT,
    RESUME_AFTER_INFRA_ERROR_PROMPT,
    AgentEvent,
    AgentRunConfig,
    InfrastructureError,
)
from foreman.store import ForemanStore
from foreman.worker.checkouts import CONFLICT_NOTE_PART

DB_REASON = "neither docker nor podman"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _texts(*prompts: AssembledPrompt | None) -> dict[str, str]:
    """The text of every part of ``prompts``, by its digest: what the record's digests name."""

    return {digest(part.text): part.text for prompt in prompts if prompt for part in prompt.parts}


# --- One function builds the text, and the parts account for it ---------------------------------


class _Backend:
    """A backend that keeps what it was started with, and ends at once."""

    def __init__(self) -> None:
        self.configs: list[AgentRunConfig] = []

    def run(self, config: AgentRunConfig):
        self.configs.append(config)
        yield AgentEvent("agent.started", payload={"command": "fake"})
        yield AgentEvent("agent.message", payload={"text": "Done.\nTASK_COMPLETE", "phase": "result"})
        yield AgentEvent("agent.completed", payload={"session_id": "s"})


def _step_runner(backend: _Backend, records=None) -> AgentStepRunner:
    runner = AgentStepRunner(
        agent_executor=None, agent_runners={"claude_code": backend, "codex": backend}, leases=None,
        records=records, runner_sleep=lambda _seconds: None,
        utc_now=lambda: datetime.now(timezone.utc), heartbeat_seconds=0, poll_commands=lambda _id: None,
    )
    runner.sweep_stale_postgres = lambda: 0
    return runner


class _Box:
    def __init__(self, path: Path) -> None:
        self.path, self.policy = path, None

    def check(self):
        return None


@contextmanager
def _note_set_up(note: str, tmp_path: Path, role, project):
    """The role and project of a step given ``note`` (``postgres_note``, ``database_note`` or none)."""

    if note == "postgres_note":
        # A project that gives its steps a Postgres, and a backend that cannot reach it.
        role = replace(role, run_scope=DEFAULT_RUN_SCOPE, agent=replace(role.agent, backend="codex"))
        project.settings["agent_test_postgres"] = True
        yield role, project
        return
    if note != "database_note":
        yield replace(role, run_scope=DEFAULT_RUN_SCOPE), project
        return
    # A sandboxed review whose database copy could not be made.
    role = replace(role, run_scope="sandbox")
    project.settings["sandbox_database_copy"] = True
    box = tmp_path / "box"
    box.mkdir(exist_ok=True)

    @contextmanager
    def sandbox(_task):
        yield _Box(box)

    with mock.patch("foreman.engine.agent_step.WorktreeManager") as manager, mock.patch.object(
        AgentStepRunner, "_give_database_copy", return_value=None
    ), mock.patch("foreman.engine.agent_step.copy_failure", return_value=DB_REASON):
        manager.return_value.sandbox = sandbox
        yield role, project


def _variant(prompt: AssembledPrompt, role, variant: str) -> AssembledPrompt:
    """The scenario's prompt as the engine adds to it for ``variant``, by the engine's own functions."""

    if variant == "guidance":
        notes = [GuidanceNote("event-1", "Keep the queue small.\nAnd fast.", "2026-12-08T10:00:00Z")]
        return prompt.section("guidance", guidance_section(notes))
    if variant == "answer":
        return prompt.message("answer", answer_message({"question": "Which order?"}, {"answer": "First in, first out."}))
    if variant == "retry_instruction":
        return prompt.message("retry_instruction", retry_correction(role, "missing_completion_marker") or "")
    return prompt


def _hand_over(tmp_path: Path, scenario, variant: str, *, note: str = "", fallback: bool = False):
    """Run one step of ``scenario`` with ``variant`` and ``note``; the backend, and the handover written."""

    given = scenarios.inputs(scenario, tmp_path / "repo")
    assembled = given["prompts"].assemble(
        given["role"], given["project"], given["task"], given["carried"],
        context_projection=given["projection"], freezes=given["freezes"],
    )
    prompt = _variant(assembled, given["role"], variant)
    whole = prompt.message("answer", "The whole prompt's answer.") if fallback else None
    written: list[Handover] = []
    backend = _Backend()
    with _note_set_up(note, tmp_path, given["role"], given["project"]) as (role, project):
        _step_runner(backend).execute(
            role=role, project=project, task=given["task"], workflow_step="develop",
            prompt=prompt.text, fallback_prompt=whole.text if whole else None,
            session_id=None, carried_output=given["carried"], model="m",
            handover=Handover(prompt=prompt, fallback=whole, write=written.append),
        )
    return backend, written, prompt, whole


VARIANTS = ("plain", "guidance", "answer", "retry_instruction")


@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("scenario", scenarios.SCENARIOS, ids=lambda s: s.name)
def test_the_text_rebuilt_from_the_recorded_parts_is_the_text_handed_to_the_backend(
    scenario, variant, tmp_path: Path
) -> None:
    backend, written, prompt, _ = _hand_over(tmp_path, scenario, variant)
    [handover] = written
    [config] = backend.configs
    value = given_value(handover.prompt)
    assert rebuild(value, _texts(handover.prompt)) == config.prompt
    assert value["digest"] == _sha(config.prompt)
    if variant == "plain":
        # The prompt is the one it was before its parts were named.
        assert config.prompt == scenarios.before_text(scenario)
    else:
        assert value["parts"][-1]["name"] == variant
        assert config.prompt == prompt.text


@pytest.mark.parametrize("note", ["postgres_note", "database_note"])
def test_a_note_the_engine_adds_is_a_part_of_its_own_in_the_prompt_and_in_the_fallback(note, tmp_path: Path) -> None:
    """FOR-F130: the Postgres note and the database note each have a test."""

    scenario = scenarios.SCENARIOS[0]
    backend, written, prompt, whole = _hand_over(tmp_path, scenario, "plain", note=note, fallback=True)
    [handover] = written
    [config] = backend.configs
    text = CODEX_POSTGRES_NOTE if note == "postgres_note" else NO_REVIEW_DATABASE_NOTE.format(reason=DB_REASON)
    for kept, before, sent in ((handover.prompt, prompt, config.prompt), (handover.fallback, whole, config.fallback_prompt)):
        assert kept.parts[:-1] == before.parts
        assert (kept.parts[-1].name, kept.parts[-1].text, kept.parts[-1].place) == (note, text, MESSAGE)
        assert sent == f"{before.text}\n\n{text}"
    value = given_value(handover.prompt, fallback=handover.fallback)
    texts = _texts(handover.prompt, handover.fallback)
    assert rebuild(value, texts) == config.prompt
    assert rebuild(value["fallback"], texts) == config.fallback_prompt


def test_a_text_changed_without_a_part_is_refused_and_nothing_is_handed_over(tmp_path: Path) -> None:
    prompt = AssembledPrompt.of([PromptPart("template", "Do {what}.\n", place=TEMPLATE), PromptPart("what", "it", place=FIELD)])
    assert prompt.text == "Do it.\n"
    for prompt_text, fallback_text in (
        (prompt.text + "\n\nAnd one thing more.", None),  # added beside the parts
        (prompt.text, "A fallback that has no parts."),
    ):
        backend, written = _Backend(), []
        result = _step_runner(backend).execute(
            role=SimpleNamespace(agent=SimpleNamespace(backend="claude_code"), run_scope=DEFAULT_RUN_SCOPE),
            project=scenarios._project(tmp_path), task=scenarios._task(), workflow_step="develop",
            prompt=prompt_text, fallback_prompt=fallback_text, session_id=None, carried_output=None, model="m",
            handover=Handover(prompt=prompt, fallback=None, write=written.append),
        )
        assert (result.outcome, result.failure_type) == ("error", "preflight")
        assert "without a part" in result.detail or "no parts" in result.detail
        assert result.events[0].payload["unaccounted_text"] is True
        assert backend.configs == [] and written == []

    # A record whose parts do not make its digest, or whose part's text is not known, is refused too.
    value = given_value(prompt)
    with pytest.raises(UnaccountedText):
        rebuild({**value, "digest": _sha("another text")}, _texts(prompt))
    with pytest.raises(UnaccountedText):
        rebuild(value, {})
    # And parts that make no text: a field with no template, a template not first.
    with pytest.raises(UnaccountedText):
        compose([PromptPart("what", "it", place=FIELD)])
    with pytest.raises(UnaccountedText):
        compose([PromptPart("a", "x"), PromptPart("template", "y", place=TEMPLATE)])


def test_the_same_text_has_the_same_digest_wherever_it_is_placed() -> None:
    """FOR-F140 item 1: the separators are the function's, not the part's."""

    changes = "### Changes to frozen files\n- tests/test_queue.py"
    as_field = AssembledPrompt.of(
        [PromptPart("template", "Read.\n{frozen_changes}\n", place=TEMPLATE), PromptPart("frozen_changes", changes, place=FIELD)]
    )
    as_section = AssembledPrompt.of([PromptPart("template", "Read.\n", place=TEMPLATE)]).section("frozen_changes", changes)
    after_no_newline = AssembledPrompt.of([PromptPart("template", "Read.", place=TEMPLATE)]).section("frozen_changes", changes)
    digests = {
        prompt.entries()[-1]["digest"] for prompt in (as_field, as_section, after_no_newline)
    }
    assert digests == {_sha(changes)}
    # And the text is what the functions that placed it before made.
    notes = [GuidanceNote("e", "faster", "2026-12-08T10:00:00Z")]
    assert AssembledPrompt.of([PromptPart("template", "Do it.\n", place=TEMPLATE)]).section(
        "guidance", guidance_section(notes)
    ).text == prompt_with_guidance("Do it.\n", notes)
    role = scenarios.load_roles(scenarios.BEFORE / "roles")["developer"]
    assert AssembledPrompt.of([PromptPart("template", "Do it.\n", place=TEMPLATE)]).message(
        "retry_instruction", retry_correction(role, "missing_completion_marker") or ""
    ).text == with_retry_instruction("Do it.\n", role, "missing_completion_marker")
    assert {entry["place"] for entry in as_section.entries()} == {TEMPLATE, SECTION}


# --- On record: written with the run, kept when the run's events are pruned ---------------------


class _Recorder:
    """A runner that keeps the prompt each attempt was started with."""

    def __init__(self, behaviours) -> None:
        self.inner = gates_tests._ScriptedRunner(behaviours)
        self.configs: list[AgentRunConfig] = []

    def run(self, config: AgentRunConfig):
        self.configs.append(config)
        yield from self.inner.run(config)


def _facts(store: ForemanStore, task_id: str, name: str) -> list:
    return [fact for fact in store.facts(task_id) if fact.name == name]


def _run_of(store: ForemanStore, fact):
    return next(run for run in store.list_runs(task_id=fact.owner_id) if run.id == fact.run_id)


def _prune_everything(store: ForemanStore, project_id: str) -> None:
    """Prune every run's events and prompts there are to prune; the facts stay."""

    store.prune_old_events(project_id=project_id, older_than="2999-01-01T00:00:00Z")
    left = {event.event_type for event in store.list_events(project_id=project_id)}
    assert not left & {"agent.infra_error", GIVEN_PART_EVENT, "agent.prompt"}, left


class SentAfterTheHandOver(unittest.TestCase):
    _workspace = gates_tests.MergeGateFlowTests._workspace
    _seed = gates_tests.MergeGateFlowTests._seed
    _developer = gates_tests.MergeGateFlowTests._developer

    def test_an_in_run_retry_s_message_is_on_record_and_kept_when_events_are_pruned(self) -> None:
        repo, db_path = self._workspace()

        def cut_off(config: AgentRunConfig):
            yield AgentEvent("agent.started", payload={"command": "fake"})
            yield AgentEvent("agent.session", payload={"session_id": "dev-session"})
            raise InfrastructureError("the link was cut")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder([cut_off, self._developer(repo), _reviewer_runs_its_tests_then_approves])
            ForemanOrchestrator(
                store, agent_runners={"claude_code": runner}, runner_sleep=lambda _seconds: None
            ).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")
            # The second attempt resumed the session with the runner's own message.
            self.assertEqual(runner.configs[1].prompt, RESUME_AFTER_INFRA_ERROR_PROMPT)

            _prune_everything(store, project.id)
            given = next(f for f in _facts(store, task.id, STEP_GIVEN) if f.step == "develop")
            [sent] = _facts(store, task.id, STEP_SENT)
            self.assertEqual(sent.run_id, given.run_id)
            first, second = sent.value["attempts"]
            self.assertEqual((first["attempt"], first["sends"], first["added"]), (1, "prompt", []))
            self.assertEqual(first["digest"], given.value["digest"])
            self.assertEqual(first["digest"], _sha(runner.configs[0].prompt))
            self.assertEqual((second["attempt"], second["sends"], second["added"]), (2, "resume_message", []))
            self.assertEqual(second["digest"], _sha(runner.configs[1].prompt))
            # The message is a part of the function's: its text is in the code, and rebuilds the digest.
            self.assertEqual(
                compose([PromptPart(RESUME_PART, RESUME_AFTER_INFRA_ERROR_PROMPT)]), runner.configs[1].prompt
            )
            # The run keeps the text the first attempt was sent, which step.given is of.
            self.assertEqual(_sha(_run_of(store, given).prompt_text), given.value["digest"])
            self.assertEqual(sent.subject.artefact, given.value["digest"])

    def test_a_switch_to_the_fallback_is_on_record_and_the_run_keeps_the_fallback_s_text(self) -> None:
        repo, db_path = self._workspace()

        def no_decision(config: AgentRunConfig):
            yield AgentEvent("agent.started", payload={"command": "fake"})
            yield AgentEvent("agent.message", payload={"text": "Looks fine to me.", "phase": "result"})
            yield AgentEvent("agent.completed", payload={"session_id": "review-session"})

        def session_refused(config: AgentRunConfig):
            assert config.session_id == "review-session"
            raise InfrastructureError("No conversation found with session ID: review-session")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder(
                [self._developer(repo), no_decision, session_refused, _reviewer_runs_its_tests_then_approves]
            )
            ForemanOrchestrator(
                store, agent_runners={"claude_code": runner}, runner_sleep=lambda _seconds: None
            ).run_project(project.id)

            _prune_everything(store, project.id)
            retry = _facts(store, task.id, STEP_GIVEN)[-1]
            self.assertTrue(retry.value["resumes_session"])
            [sent] = _facts(store, task.id, STEP_SENT)
            self.assertEqual(sent.run_id, retry.run_id)
            first, second = sent.value["attempts"]
            self.assertEqual(first["sends"], "prompt")
            self.assertEqual(first["digest"], retry.value["digest"])
            # The backend refused the session: the step started afresh with the whole prompt.
            self.assertEqual(second["sends"], "fallback")
            self.assertEqual(second["digest"], retry.value["fallback"]["digest"])
            self.assertEqual(second["digest"], _sha(runner.configs[3].prompt))
            # The run keeps both texts, each the one its digest is of.
            run = _run_of(store, retry)
            self.assertEqual(_sha(run.prompt_text), retry.value["digest"])
            self.assertEqual(_sha(run.fallback_text), retry.value["fallback"]["digest"])
            self.assertEqual(run.fallback_text, runner.configs[3].prompt)

    def test_a_worker_s_note_is_a_part_on_record_and_the_run_keeps_the_text_it_was_sent(self) -> None:
        repo, db_path = self._workspace()
        note = "Note from the worker's machine: shared.txt carries conflict markers."
        developer = self._developer(repo)

        def noted_by_the_worker(config: AgentRunConfig):
            # What a worker reports when its checkout added a note (``worker/program.py``).
            yield AgentEvent(
                GIVEN_PART_EVENT, {"name": CONFLICT_NOTE_PART, "text": note, "place": MESSAGE, "by": "worker"}
            )
            yield from developer(config)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder([noted_by_the_worker, _reviewer_runs_its_tests_then_approves])
            ForemanOrchestrator(store, agent_runners={"claude_code": runner}).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")

            _prune_everything(store, project.id)
            given = next(f for f in _facts(store, task.id, STEP_GIVEN) if f.step == "develop")
            [sent] = _facts(store, task.id, STEP_SENT)
            [attempt] = sent.value["attempts"]
            [added] = attempt["added"]
            self.assertEqual(
                added,
                {"name": CONFLICT_NOTE_PART, "place": MESSAGE, "digest": _sha(note),
                 "size": len(note.encode()), "by": "worker"},
            )
            # The text sent is the handed-over prompt and the note, by the one function;
            # the run keeps it, and step.sent's digest is of it.
            run = _run_of(store, given)
            handed = runner.configs[0].prompt
            self.assertEqual(_sha(handed), given.value["digest"])
            self.assertEqual(run.prompt_text, compose([PromptPart("prompt", handed), PromptPart(CONFLICT_NOTE_PART, note)]))
            self.assertEqual(_sha(run.prompt_text), attempt["digest"])
            self.assertEqual(sent.subject.artefact, attempt["digest"])

    def test_a_run_given_a_plain_prompt_has_no_record_of_what_was_sent(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            runner = _Recorder([self._developer(repo), _reviewer_runs_its_tests_then_approves])
            ForemanOrchestrator(store, agent_runners={"claude_code": runner}).run_project(project.id)
            self.assertEqual(_facts(store, task.id, STEP_SENT), [])
            for given in _facts(store, task.id, STEP_GIVEN):
                run = _run_of(store, given)
                self.assertEqual(_sha(run.prompt_text), given.value["digest"])
                self.assertIsNone(run.fallback_text)


@pytest.mark.parametrize("note", ["postgres_note", "database_note"])
def test_the_text_a_run_with_a_note_keeps_is_the_one_step_given_is_of(note, tmp_path: Path) -> None:
    """The run's text is stored with the record, after the note: the whole digest is of it."""

    repo = tmp_path / "repo"
    repo.mkdir()
    with ForemanStore(tmp_path / "foreman.db") as store:
        store.initialize()
        project, task = gates_tests.MergeGateFlowTests._seed(None, store, repo)
        run = store.save_run(_running_run(task))
        scenario = scenarios.SCENARIOS[0]
        given = scenarios.inputs(scenario, tmp_path / "scenario")
        prompt = given["prompts"].assemble(
            given["role"], given["project"], given["task"], given["carried"],
            context_projection=given["projection"], freezes=given["freezes"],
        )
        whole = prompt.message("answer", "The whole prompt's answer.")
        write_given, write_sent = step_given_writer(
            store, task, run, step="develop", visit=1, files=[], resumes_session=True, commit=None
        )
        backend = _Backend()
        with _note_set_up(note, tmp_path, given["role"], project) as (role, project):
            _step_runner(backend).execute(
                role=role, project=project, task=task, workflow_step="develop",
                prompt=prompt.text, fallback_prompt=whole.text, session_id=None, carried_output=None, model="m",
                handover=Handover(prompt=prompt, fallback=whole, write=write_given, write_sent=write_sent),
            )
        [fact] = _facts(store, task.id, STEP_GIVEN)
        kept = next(r for r in store.list_runs(task_id=task.id) if r.id == run.id)
        [config] = backend.configs
        assert kept.prompt_text == config.prompt and note.split("_")[0] in fact.value["parts"][-1]["name"]
        assert _sha(kept.prompt_text) == fact.value["digest"]
        assert _sha(kept.fallback_text) == fact.value["fallback"]["digest"]
        assert kept.fallback_text == config.fallback_prompt


def _running_run(task):
    from foreman.domain.models import Run, utc_now_text

    now = utc_now_text()
    return Run(
        id="run-noted", task_id=task.id, project_id=task.project_id, role_id="developer",
        workflow_step="develop", agent_backend="claude_code", status="running",
        prompt_text="what the run was opened with", started_at=now, created_at=now,
    )


# --- The worker reports what it added --------------------------------------------------------------


def test_a_worker_reports_the_part_its_checkout_added_to_the_text() -> None:
    from foreman.worker.program import Worker

    note = PromptPart(CONFLICT_NOTE_PART, "Note from the worker's machine: a.txt has markers.")

    class Checkout:
        added: tuple = ()

        def configure(self, config):
            self.added = (note,)
            return replace(config, prompt=compose([PromptPart("prompt", config.prompt), note]))

    class Channel:
        def __init__(self) -> None:
            self.events: list[AgentEvent] = []

        def add(self, event):
            self.events.append(event)

        def hold(self, *_args, **_kwargs):
            return {}

    backend, channel = _Backend(), Channel()
    worker = Worker("http://server.invalid", "credential", runners={"claude_code": backend})
    config = AgentRunConfig(
        backend="claude_code", model="m", prompt="Do it.", working_dir=Path("."), session_id=None,
        permission_mode="default",
    )
    from foreman.runner import wire

    worker._run_harness(wire.config_to_wire(config), channel, checkout=Checkout())
    [reported] = [event for event in channel.events if event.event_type == GIVEN_PART_EVENT]
    assert reported.payload == {"name": note.name, "text": note.text, "place": MESSAGE, "by": "worker"}
    assert backend.configs[0].prompt == "Do it.\n\n" + note.text

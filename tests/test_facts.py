"""Every recorded fact says who established it and what it is about (ADR-0053 decision 3)."""

from __future__ import annotations

import json
import re
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

import test_workflow_gates as gates_tests
from engine_support import SCRIPTED_TESTS, reviewed
from test_task_responsible import _client
from test_transitions import _under_way
from foreman.cli import main
from foreman.domain.blocks import Block, resuming
from foreman.domain.facts import (
    AGENT_SAID,
    ENGINE_RAN,
    ENGINE_SAW,
    LEVELS,
    PERSON_SAID,
    REGISTRY,
    Fact,
    FactError,
    Subject,
    make_fact,
    record_fact,
)
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.step_facts import confirmed_commands
from foreman.engine.verdict import RanCommand
from foreman.mutations import Mutations
from foreman.runner.base import AgentEvent
from foreman.store import ForemanStore
from foreman.store.facts import FactStore

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "guide" / "the-ledger-of-facts.md"
PACKAGE = ROOT / "foreman"

TESTS_RESULT = {"command": "true", "exit_code": 0, "timed_out": False}


def _facts(store: ForemanStore, task_id: str, name: str | None = None) -> list[Fact]:
    return [fact for fact in store.facts(task_id) if name is None or fact.name == name]


# --- The table and the registry --------------------------------------------------------------


def test_the_table_has_the_fields_named_and_the_levels_are_a_closed_list(store: ForemanStore) -> None:
    columns = {
        row["column_name"]
        for row in store._connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'facts'"
        ).fetchall()
    }
    assert {
        "instance_id", "step", "visit", "run_id", "name", "value_json", "level", "actor",
        "subject_json", "at",
    } <= columns
    assert LEVELS == ("engine_ran", "engine_saw", "worker_said", "agent_said", "person_said")
    with pytest.raises(Exception):
        with store._connection:
            store._connection.execute(
                "INSERT INTO facts (id, project_id, owner_kind, owner_id, name, level, actor, at) "
                "VALUES ('f', 'p', 'task', 't', 'tests.result', 'believed', 'x', now())"
            )


def test_every_entry_has_a_shape_and_levels_of_the_list() -> None:
    assert set(REGISTRY) == {
        "tests.result", "tests.passed_later", "tests.plan_checks", "tests.plan_checks_before", "command.result", "step.given", "step.sent", "step.added", "step.changes", "review.verdict", "review.criteria", "review.tests",
        "review.command", "report.claims", "gate.decision", "merge.guard", "merge.landed", "merge.corrected", "block.started",
        "block.ended", "sprint.tag", "sprint.commit", "tasks.created",
    }
    for entry in REGISTRY.values():
        assert entry.levels and set(entry.levels) <= set(LEVELS), entry.name
        assert entry.meaning and entry.written
    assert REGISTRY["tests.result"].levels == (ENGINE_RAN,)


def test_a_fact_with_a_level_its_entry_does_not_allow_is_refused(store: ForemanStore) -> None:
    _, _, task = _under_way(store, at="test")
    # The tests' result is the engine's: never an agent's word.
    for level in (AGENT_SAID, ENGINE_SAW, PERSON_SAID):
        with pytest.raises(FactError, match="cannot be written as"):
            record_fact(task, "tests.result", TESTS_RESULT, level=level, actor="developer", step="test")
    with pytest.raises(FactError, match="cannot be written as"):
        record_fact(task, "gate.decision", {"decision": "approve"}, level=ENGINE_RAN, actor="foreman")
    assert task.pending_facts == []

    # Made by hand, past make_fact: the store refuses it too, and writes nothing.
    forged = Fact(
        id="fact-forged", project_id=task.project_id, owner_kind="task", owner_id=task.id,
        name="tests.result", value=TESTS_RESULT, level=AGENT_SAID, actor="developer", at="2026-12-08T00:00:00Z",
    )
    with pytest.raises(FactError):
        store.record_facts([forged])
    assert store.facts(task.id) == []


def test_a_name_not_in_the_registry_a_wrong_shape_or_no_actor_is_refused(store: ForemanStore) -> None:
    _, _, task = _under_way(store, at="test")
    with pytest.raises(FactError, match="No fact is named"):
        record_fact(task, "tests.vibes", {}, level=ENGINE_RAN, actor="foreman")
    with pytest.raises(FactError, match="'exit_code' is missing"):
        record_fact(task, "tests.result", {"command": "true", "timed_out": False}, level=ENGINE_RAN, actor="x")
    with pytest.raises(FactError, match="'exit_code' is bool"):
        record_fact(task, "tests.result", {**TESTS_RESULT, "exit_code": True}, level=ENGINE_RAN, actor="x")
    with pytest.raises(FactError, match="not a field"):
        record_fact(task, "tests.result", {**TESTS_RESULT, "passed": True}, level=ENGINE_RAN, actor="x")
    with pytest.raises(FactError, match="'task_base' is int"):
        record_fact(task, "tests.result", {**TESTS_RESULT, "task_base": 123}, level=ENGINE_RAN, actor="x")
    with pytest.raises(FactError, match="'task_base' is int"):
        record_fact(task, "command.result", {**TESTS_RESULT, "task_base": 123}, level=ENGINE_RAN, actor="x")
    with pytest.raises(FactError, match="names who established it"):
        record_fact(task, "tests.result", TESTS_RESULT, level=ENGINE_RAN, actor=" ")
    for name in ("tests.result", "command.result"):
        assert "task_base" in REGISTRY[name].shape.optional
        fact = make_fact(
            project_id="p", owner_id="t", name=name, value={**TESTS_RESULT, "task_base": "abc123"},
            level=ENGINE_RAN, actor="_builtin:command",
        )
        assert fact.value["task_base"] == "abc123"


def test_a_queued_fact_is_written_with_the_task_and_holds_its_subject(store: ForemanStore) -> None:
    _, _, task = _under_way(store, at="test")
    record_fact(
        task, "tests.result", TESTS_RESULT, level=ENGINE_RAN, actor="_builtin:run_tests",
        step="test", run_id="run-1", subject=Subject(commit="abc", artefact="sha256:1", job="job-7"),
    )
    store.save_task(task)

    assert task.pending_facts == []
    [fact] = store.facts(task.id)
    assert (fact.name, fact.level, fact.actor, fact.step, fact.run_id, fact.value) == (
        "tests.result", ENGINE_RAN, "_builtin:run_tests", "test", "run-1", TESTS_RESULT
    )
    assert fact.subject.as_dict() == {"commit": "abc", "artefact": "sha256:1", "job": "job-7"}
    # A commit's sha alone is a commit: the common case.
    assert make_fact(
        project_id="p", owner_id="t", name="tests.result", value=TESTS_RESULT, level=ENGINE_RAN,
        actor="x", subject="def",
    ).subject == Subject(commit="def")


def test_the_guide_lists_every_fact_with_its_levels() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    for entry in REGISTRY.values():
        row = next((line for line in text.splitlines() if line.startswith(f"| `{entry.name}`")), None)
        assert row is not None, entry.name
        listed = set(re.findall(r"`(engine_ran|engine_saw|worker_said|agent_said|person_said)`", row))
        assert listed == set(entry.levels), entry.name


def test_no_code_deletes_or_changes_a_fact() -> None:
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(DELETE\s+FROM|UPDATE|TRUNCATE)\s+(TABLE\s+)?facts\b", text, re.I), path


# --- What each kind of step writes when it ends ------------------------------------------------


def _reviewer_runs_its_tests_then_approves(config):
    """A reviewer whose test command's exit the runner records, then an approval listing it."""

    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent("agent.command", payload={"command": SCRIPTED_TESTS, "cwd": "/review", "id": "c1"})
    yield AgentEvent("agent.command_result", payload={"id": "c1", "exit_code": 0, "failed": False})
    yield AgentEvent(
        "agent.message", payload={"text": reviewed("Tests passed and the diff is sound.\n\nAPPROVE"), "phase": "result"}
    )
    yield AgentEvent("agent.completed", payload={"session_id": "s"})


class StepFacts(gates_tests.MergeGateFlowTests):
    """A task run end to end through the development workflow, read back from the ledger."""

    def _run(self, store: ForemanStore, repo: Path, *, settings: dict | None = None):
        project, task = self._seed(store, repo, settings=settings)
        orchestrator = ForemanOrchestrator(
            store,
            agent_runners={
                "claude_code": gates_tests._ScriptedRunner(
                    [self._developer(repo), _reviewer_runs_its_tests_then_approves]
                )
            },
        )
        orchestrator.run_project(project.id)
        return project, task, orchestrator

    def test_each_step_writes_its_facts_with_the_level_it_must_have(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, _ = self._run(store, repo)
            self.assertEqual(store.get_task(task.id).status, "done")
            facts = store.facts(task.id)
            runs = {run.id: run for run in store.list_runs(task_id=task.id)}
            levels = {(fact.step, fact.name, fact.level) for fact in facts}
            self.assertEqual(
                levels,
                {
                    ("develop", "step.given", ENGINE_RAN),
                    ("review", "step.given", ENGINE_RAN),
                    ("develop", "step.changes", ENGINE_SAW),
                    ("develop", "report.claims", AGENT_SAID),
                    ("test", "tests.result", ENGINE_RAN),
                    ("review", "review.verdict", AGENT_SAID),
                    ("review", "review.criteria", AGENT_SAID),
                    ("review", "review.tests", AGENT_SAID),
                    ("review", "review.command", ENGINE_SAW),
                    ("merge", "merge.guard", ENGINE_RAN),
                    ("merge", "merge.landed", ENGINE_RAN),
                },
            )
            # The gate a setting answered (merge_approval=auto) is no person's word.
            self.assertEqual(_facts(store, task.id, "gate.decision"), [])

            instance = store.workflow_instance("task", task.id)
            moves = store.transitions(task.id)
            for fact in facts:
                self.assertEqual(fact.instance_id, instance.id)
                self.assertEqual(fact.visit, 1)
                self.assertEqual(runs[fact.run_id].workflow_step, fact.step)
                # Written with the record of the run the step's move names.
                move = next(m for m in moves if m.from_step == fact.step)
                self.assertEqual(move.run_id, fact.run_id)

            [changes] = _facts(store, task.id, "step.changes")
            develop_run = runs[changes.run_id]
            self.assertEqual(changes.value["to_sha"], develop_run.commit_sha)
            self.assertEqual(changes.subject, Subject(commit=develop_run.commit_sha))
            self.assertEqual([f["path"] for f in changes.value["files"]], ["feature.py"])
            self.assertEqual(changes.actor, "developer")

            [tests] = _facts(store, task.id, "tests.result")
            self.assertEqual(
                {k: tests.value[k] for k in ("command", "exit_code", "timed_out")},
                {"command": "true", "exit_code": 0, "timed_out": False},
            )
            self.assertIn("counts", tests.value)
            self.assertEqual(tests.subject.commit, changes.value["to_sha"])
            self.assertEqual(tests.actor, "_builtin:run_tests")

            [verdict] = _facts(store, task.id, "review.verdict")
            self.assertEqual(verdict.value["outcome"], "approve")
            self.assertEqual(verdict.value["review_kind"], "code")
            self.assertEqual(verdict.subject.commit, changes.value["to_sha"])
            [command] = _facts(store, task.id, "review.command")
            self.assertEqual(
                command.value,
                {"command": SCRIPTED_TESTS, "cited_as": "tests", "exit_code": 0, "failed": False},
            )
            [said] = _facts(store, task.id, "review.tests")
            self.assertEqual([(t["command"], t["result"]) for t in said.value], [(SCRIPTED_TESTS, "passed")])
            [criteria] = _facts(store, task.id, "review.criteria")
            self.assertEqual([c["status"] for c in criteria.value], ["judgement"])

            [merged] = _facts(store, task.id, "merge.landed")
            self.assertEqual(merged.subject.commit, merged.value["sha"])
            self.assertEqual(merged.value["target"], "main")
            self.assertTrue(merged.value["target_before"])
            self.assertEqual([c["subject"] for c in merged.value["commits"]], ["feat: implement the feature"])

    def test_the_ledger_agrees_with_the_evidence_the_guard_built_value_for_value(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, orchestrator = self._run(store, repo)
            done = store.get_task(task.id)
            evidence = done.completion_evidence
            self.assertIsNotNone(evidence)
            [tests] = _facts(store, task.id, "tests.result")
            self.assertEqual(evidence.test_command, tests.value["command"])
            self.assertEqual(evidence.test_exit_code, tests.value["exit_code"])
            self.assertEqual(evidence.builtin_test_passed, tests.value["exit_code"] == 0)
            self.assertEqual(evidence.tested_sha, tests.subject.commit)
            self.assertEqual(evidence.test_duration_seconds, tests.value["duration_seconds"])
            reviews = {
                fact.value["review_kind"]: fact for fact in _facts(store, task.id, "review.verdict")
            }
            self.assertEqual(evidence.review_outcome, reviews["code"].value["outcome"])
            self.assertEqual(evidence.reviewed_sha, reviews["code"].subject.commit)
            self.assertEqual(evidence.security_review_outcome, "")
            self.assertNotIn("security", reviews)

            # And the evidence built now from the same records says the same.
            rebuilt = orchestrator.evidence.build(done, store.get_project(done.project_id))
            for field in ("test_command", "test_exit_code", "tested_sha", "test_duration_seconds",
                          "review_outcome", "reviewed_sha", "security_review_outcome"):
                self.assertEqual(getattr(rebuilt, field), getattr(evidence, field), field)

    def test_pruning_old_runs_and_events_leaves_the_facts(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, _ = self._run(store, repo)
            before = store.facts(task.id)
            self.assertTrue(before)
            with store._connection:
                store._connection.execute("UPDATE runs SET completed_at = '2000-01-01', created_at = '2000-01-01'")
                store._connection.execute("UPDATE events SET timestamp = '2000-01-01'")
            self.assertGreater(store.prune_old_events(project_id=task.project_id, older_than="2001-01-01"), 0)
            self.assertGreater(store.prune_old_runs(project_id=task.project_id, older_than="2001-01-01"), 0)
            self.assertEqual(store.list_runs(task_id=task.id), [])
            self.assertEqual(store.facts(task.id), before)

    def test_a_persons_decision_at_a_gate_is_theirs_and_ends_the_gates_block(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, _ = self._paused_at_merge_gate(store, repo)
            [waits] = _facts(store, task.id, "block.started")
            self.assertEqual(
                (waits.value["kind"], waits.level, waits.actor, waits.step), ("gate", ENGINE_RAN, "foreman", "merge_approval")
            )

            Mutations(store, via="cli", actor="olga").decide_gate(store.get_task(task.id), "approve", "looked at it")

            [decision] = _facts(store, task.id, "gate.decision")
            stored = store.get_human_gate_decision(task.id, "merge_approval")
            self.assertEqual(
                (decision.level, decision.actor, decision.step, decision.run_id, decision.subject.commit),
                (PERSON_SAID, "olga", "merge_approval", stored.run_id, stored.branch_sha),
            )
            self.assertEqual(decision.value, {"decision": "approve", "note": "looked at it", "policy": "merge_approval"})
            [ended] = _facts(store, task.id, "block.ended")
            self.assertEqual(
                (ended.value["kind"], ended.level, ended.actor, ended.value["how"]), ("gate", PERSON_SAID, "olga", "approve")
            )


# --- A block and its end -------------------------------------------------------------------------


def test_a_persons_block_and_unblock_are_theirs(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    people = Mutations(store, via="cli", actor="olga")

    people.block_task(task, "Wait for the API.")
    Mutations(store, via="cli", actor="mia").unblock_task(store.get_task(task.id))

    started, ended = _facts(store, task.id)
    assert (started.name, started.level, started.actor, started.step) == ("block.started", PERSON_SAID, "olga", "review")
    assert started.value["kind"] == "person"
    assert started.value["reason"] == "Wait for the API."
    assert (ended.name, ended.level, ended.actor) == ("block.ended", PERSON_SAID, "mia")
    assert ended.value == {"kind": "person", "status": "todo", "how": "unblock"}


def test_an_engines_block_is_the_engines_and_an_agents_blocker_is_the_agents(store: ForemanStore) -> None:
    _, _, task = _under_way(store, at="test")
    task.status = "blocked"
    task.blocked_reason = "The worker was lost."
    task.block = resuming("step_lost", "test")
    store.save_task(task)

    [lost] = _facts(store, task.id)
    assert (lost.name, lost.level, lost.actor, lost.step) == ("block.started", ENGINE_RAN, "foreman", "test")
    assert lost.value["resume_at"] == "test"
    # Another write of the same block is no new block.
    store.save_task(store.get_task(task.id))
    assert len(_facts(store, task.id)) == 1

    Mutations(store, via="cli", actor="mia").unblock_task(store.get_task(task.id))
    agent = store.get_task(task.id)
    agent.status = "blocked"
    agent.assigned_role = "developer"
    agent.block = Block(kind="agent_blocker", step="test")
    store.update_task_engine_state(agent)
    blocker = _facts(store, task.id, "block.started")[-1]
    assert (blocker.level, blocker.actor, blocker.value["kind"]) == (AGENT_SAID, "developer", "agent_blocker")


def test_a_block_that_waited_for_the_step_is_the_person_who_asked(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    store.request_task_block(task.id, reason="Hold on.", by="olga")
    assert store.apply_requested_block(task.id) == "Hold on."

    [started] = _facts(store, task.id)
    assert (started.name, started.level, started.actor, started.value["kind"]) == (
        "block.started", PERSON_SAID, "olga", "person"
    )


def test_a_cancelled_task_writes_no_queued_fact(store: ForemanStore) -> None:
    _, _, task = _under_way(store, at="test")
    Mutations(store, via="cli", actor="olga").cancel_task(store.get_task(task.id))
    record_fact(task, "tests.result", TESTS_RESULT, level=ENGINE_RAN, actor="_builtin:run_tests", step="test")
    assert store.update_task_engine_state(task) is False
    assert _facts(store, task.id, "tests.result") == []
    assert task.pending_facts == []


def test_the_database_refuses_to_delete_or_change_a_fact(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    Mutations(store, via="cli", actor="olga").block_task(task, "Stop.")
    for statement in (
        "DELETE FROM facts WHERE owner_id = %s",
        "UPDATE facts SET actor = 'x' WHERE owner_id = %s",
    ):
        with pytest.raises(Exception, match="ledger"):
            with store._connection:
                store._connection.execute(statement, (task.id,))
    assert len(store.facts(task.id)) == 1


def test_deleting_a_sprint_leaves_its_tasks_facts(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    Mutations(store, via="cli", actor="olga").block_task(task, "Stop.")
    before = store.facts(task.id)

    store.delete_sprint(task.sprint_id)

    assert store.facts(task.id) == before


# --- The commands the review check confirms -----------------------------------------------------


def test_confirmed_commands_are_those_cited_and_seen_with_their_exits() -> None:
    verdict = {
        "criteria": [
            {"criterion": "It greps.", "ran": ["grep -n foo docs/a.md", "make lint"]},
        ],
        "tests": [
            {"command": "pytest tests/test_a.py", "result": "passed"},
            {"command": "pytest tests/test_never.py", "result": "passed"},
        ],
    }
    ran = [
        RanCommand("grep -n foo docs/a.md", 1, True, "1"),
        RanCommand("pytest tests/test_a.py", 1, True, "2"),
        RanCommand("pytest tests/test_a.py", 0, False, "3"),
    ]
    assert confirmed_commands(verdict, ran) == [
        {"command": "grep -n foo docs/a.md", "cited_as": "ran", "exit_code": 1, "failed": True},
        # The last run of a test decides, as the review check reads it.
        {"command": "pytest tests/test_a.py", "cited_as": "tests", "exit_code": 0, "failed": False},
    ]


# --- Read back ------------------------------------------------------------------------------------


def test_the_timeline_lists_the_facts_by_visit_and_task_show_points_to_it(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _, _, task = _under_way(store, at="test")
        record_fact(
            task, "tests.result", TESTS_RESULT, level=ENGINE_RAN, actor="_builtin:run_tests",
            step="test", visit=1, subject="abc123",
        )
        store.save_task(task)
        Mutations(store, via="cli", actor="olga").block_task(store.get_task(task.id), "Stop.")
        facts = store.facts(task.id)

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task.id, "--json", "--db", database]) == 0
    timeline = json.loads(out.getvalue())
    visit = next(entry for entry in timeline["entries"] if entry["kind"] == "visit")
    assert (visit["step"], visit["visit"]) == ("test", 1)
    assert [fact["id"] for fact in visit["engine"]] == [facts[0].id]
    assert visit["engine"][0]["level"] == ENGINE_RAN
    assert visit["engine"][0]["subject"] == {"commit": "abc123"}
    block = next(entry for entry in timeline["entries"] if entry["kind"] == "block")
    assert block["started"]["actor"] == "olga"

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task.id, "--db", database]) == 0
    assert "tests.result [engine_ran by _builtin:run_tests] about commit abc123" in out.getvalue()

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "show", task.id, "--db", database]) == 0
    assert f"Timeline: foreman task timeline {task.task_key or task.id}" in out.getvalue()

    response = _client(database, "olga").get(f"/api/v1/tasks/{task.id}/timeline")
    assert response.status_code == 200, response.text
    assert response.json()["entries"] == timeline["entries"]
    assert "facts" not in _client(database, "olga").get(f"/api/v1/tasks/{task.id}").json()


def test_facts_are_written_only_with_the_records_they_record() -> None:
    writers = {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if re.search(r"\b(write_facts|record_facts|save_event_with_facts|save_run_with_facts)\(", path.read_text(encoding="utf-8"))
    }
    # With the task (a block, a gate's decision), with the event or the run
    # the engine records a step's work on (FOR-F119), with a hand merge's
    # event (FOR-F113), and what a step was given when its prompt is handed
    # over (FOR-274); with a sprint's move (a person's decision to finish,
    # FOR-279).
    assert writers == {
        "store/facts.py", "store/tasks.py", "store/holds.py", "history/records.py",
        "mutations/merges.py", "engine/step_given.py", "store/workflow_instances.py",
    }
    assert FactStore.write_facts.__doc__

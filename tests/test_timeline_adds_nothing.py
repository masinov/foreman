"""The timeline adds nothing to the record (FOR-302; FOR-F189, FOR-F190, FOR-F191).

A visit is the records of one step and one number: a gate a person decides
writes its move and then its ``gate.decision``, and reads as one visit.
Every run of the task on record is shown once, in a visit or apart with what
it is. A sentence is printed only when the record says it.
"""

from __future__ import annotations

import json
import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO

import test_workflow_gates as gates_tests
from engine_support import DEV_REPORT
from test_timeline_runs import _at, _fact, _given, _move, _task

from foreman.cli import main
from foreman.cli.tasks.timeline import describe_timeline
from foreman.domain.facts import PERSON_SAID
from foreman.domain.transitions import OVERRIDE
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.runner.base import AgentEvent, AgentRunConfig
from foreman.services import Services
from foreman.store import ForemanStore


def _timeline(store: ForemanStore, task_id: str) -> dict:
    return Services(store).reports.timeline(task_id)


def _visits(timeline: dict, step: str | None = None) -> list[dict]:
    return [
        entry
        for entry in timeline["entries"]
        if entry["kind"] == "visit" and (step is None or entry["step"] == step)
    ]


def _text(timeline: dict) -> str:
    return "\n".join(describe_timeline(timeline))


def _shown_runs(timeline: dict) -> Counter:
    """How many times each run is shown in the timeline's data: in a visit's runs, or apart."""

    shown = Counter(run["id"] for visit in _visits(timeline) for run in visit["runs"] if run["id"])
    shown.update(run["id"] for run in timeline["runs_apart"])
    return shown


def _step_started(store: ForemanStore, run_id: str) -> str:
    [event] = [e for e in store.list_events(run_id=run_id) if e.event_type == "workflow.step_started"]
    return event.timestamp


class _Gate(unittest.TestCase):
    _workspace = gates_tests.MergeGateFlowTests._workspace
    _developer = gates_tests.MergeGateFlowTests._developer
    _seed = gates_tests.MergeGateFlowTests._seed
    _paused_at_merge_gate = gates_tests.MergeGateFlowTests._paused_at_merge_gate


class AGateAPersonDecides(_Gate):
    def _decided(self, outcome: str) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, _ = self._paused_at_merge_gate(store, repo)
            [entered] = [r for r in store.list_runs(task_id=task.id) if r.workflow_step == "merge_approval"]

            Mutations(store, via="cli", actor="olga").decide_gate(store.get_task(task.id), outcome, "looked at it")

            timeline = _timeline(store, task.id)
            [gate] = _visits(timeline, "merge_approval")
            # One visit: the decision and the move, under its one number.
            self.assertEqual(gate["visit"], 1)
            self.assertFalse(gate["shares_number"])
            [decision] = [fact for fact in gate["said"] if fact["name"] == "gate.decision"]
            self.assertEqual((decision["actor"], decision["value"]["decision"]), ("olga", outcome))
            self.assertEqual(gate["move_out"]["outcome"], outcome)
            self.assertEqual(gate["move_out"]["run_id"], decision["run_id"])
            # It starts when the gate was entered: the run that waited for the person.
            self.assertEqual(gate["runs"][0]["id"], entered.id)
            self.assertEqual(gate["started_at"], _step_started(store, entered.id))
            self.assertEqual(gate["start_read_from"], "step_started")
            [block] = [entry for entry in timeline["entries"] if entry["kind"] == "block"]
            self.assertLessEqual(gate["started_at"], block["started"]["at"])
            self.assertEqual(
                [run["id"] for run in gate["runs"]], [entered.id, decision["run_id"]]
            )
            # Nothing of the gate is a move or a fact of its own.
            self.assertFalse(
                [e for e in timeline["entries"] if e["kind"] in ("move", "fact") and e.get("from_step") == "merge_approval"]
            )
            text = _text(timeline)
            self.assertNotIn("Numbered before migration 70", text)
            self.assertEqual(text.count("merge_approval, visit 1:"), 1)

    def test_an_approval_is_one_visit_from_when_the_gate_was_entered(self) -> None:
        self._decided("approve")

    def test_a_denial_is_one_visit_from_when_the_gate_was_entered(self) -> None:
        self._decided("deny")


class EveryRunIsShownOnce(_Gate):
    def test_a_gate_waited_at_a_block_and_unblock_a_persons_move_and_a_step_still_running(self) -> None:
        repo, db_path = self._workspace()
        seen_while_running: dict = {}

        def developer_looks_while_it_runs(config: AgentRunConfig):
            # The step is still running: its run is on record, and the timeline shows it once.
            with ForemanStore(db_path) as other:
                task = other.get_task("t1")
                timeline = _timeline(other, task.id)
                seen_while_running["timeline"] = timeline
                seen_while_running["runs"] = [run.id for run in other.list_runs(task_id=task.id)]
                seen_while_running["running"] = [
                    run.id for run in other.list_runs(task_id=task.id) if run.status == "running"
                ]
            yield AgentEvent("agent.started", payload={"command": "fake"})
            yield AgentEvent(
                "agent.message", payload={"text": "Nothing more.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "result"}
            )
            yield AgentEvent("agent.completed", payload={"session_id": "s"})

        with ForemanStore(db_path) as store:
            store.initialize()
            project, task, _ = self._paused_at_merge_gate(store, repo)
            olga = Mutations(store, via="cli", actor="olga")
            # The gate waited at, then denied: back to develop.
            olga.decide_gate(store.get_task(task.id), "deny", "not yet")
            # Blocked and unblocked at the step.
            olga.block_task(store.get_task(task.id), "Wait for the API.")
            olga.unblock_task(store.get_task(task.id))
            # A person's move: develop again.
            olga.move_task_to_step(store.get_task(task.id), "develop", reason="Again, with the spec.")
            # The developer's step runs, and looks at the timeline while it does.
            ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": gates_tests._ScriptedRunner(
                        [developer_looks_while_it_runs, gates_tests._reviewer_sees_tests_then_approves]
                    )
                },
            ).run_project(project.id)

            # While the step ran: every run on record shown once, the running one in its visit.
            running = seen_while_running["timeline"]
            self.assertTrue(seen_while_running["running"])
            shown = _shown_runs(running)
            self.assertEqual(sorted(shown), sorted(seen_while_running["runs"]))
            self.assertEqual(set(shown.values()), {1})
            [now] = [v for v in _visits(running) if v["open"]]
            self.assertEqual(now["step"], "develop")
            self.assertIn(seen_while_running["running"][0], [run["id"] for run in now["runs"]])

            # And after: every run on record, once.
            timeline = _timeline(store, task.id)
            runs = [run.id for run in store.list_runs(task_id=task.id)]
            shown = _shown_runs(timeline)
            self.assertEqual(sorted(shown), sorted(runs))
            self.assertEqual(set(shown.values()), {1})
            self.assertEqual(len(runs), sum(shown.values()))
            # The gate visited twice, each one visit, and nothing said about old numbering.
            self.assertEqual([v["visit"] for v in _visits(timeline, "merge_approval")], [1, 2])
            self.assertNotIn("Numbered before migration 70", _text(timeline))


class AFiledTask(_Gate):
    def test_filed_and_not_started_reads_so_and_once_started_its_filing_is_not_a_run_before_the_ledger(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, seeded = self._seed(store, repo, settings={"merge_approval": "human"})
            # Only the filed task is to run.
            seeded.status = "cancelled"
            store.save_task(seeded)
            filed = Mutations(store, via="cli", actor="olga").file_task(
                project, title="Filed work", into=store.get_sprint("s1"), accept=True
            ).task

            timeline = _timeline(store, filed.id)
            self.assertEqual(timeline["entries"], [])
            [filing] = timeline["runs_apart"]
            self.assertEqual((filing["as"], filing["step"]), ("filing", "file"))
            text = _text(timeline)
            self.assertIn(f"Filed: {filing['started_at']}", text)
            self.assertIn("Not started: nothing in the ledger yet.", text)
            self.assertIn("Workflow: not pinned (no step has started)", text)
            self.assertNotIn("ran before", text)
            self.assertNotIn("Before the ledger", text)

            ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": gates_tests._ScriptedRunner(
                        [self._developer(repo), gates_tests._reviewer_sees_tests_then_approves]
                    )
                },
            ).run_project(project.id)
            started = _timeline(store, filed.id)
            self.assertTrue(_visits(started))
            self.assertEqual([(run["id"], run["as"]) for run in started["runs_apart"]], [(filing["id"], "filing")])
            text = _text(started)
            self.assertIn(f"Filed: {filing['started_at']}", text)
            self.assertNotIn("Before the ledger", text)
            self.assertNotIn("Not started", text)


# --- Stored rows: what the text says ------------------------------------------------------


def _cli(database: str, task_id: str) -> str:
    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task_id, "--db", database]) == 0
    return out.getvalue()


def test_a_first_record_at_a_later_visit_is_not_the_steps_first_hand_over(store: ForemanStore, database: str) -> None:
    _, task = _task(store)
    # The ledger begins at develop's third visit (the two before it ran before the ledger).
    _fact(task, "step.given", _given(("task", "t", 5)), _at(1), "develop", 3, run_id="dev-3")
    _move(task, "develop", "review", "done", _at(2), 3, run_id="dev-3")
    _fact(task, "step.given", _given(("task", "t2", 5)), _at(3), "develop", 4, run_id="dev-4")
    store.save_task(task)

    text = _cli(database, task.id)
    assert "[the step's first hand-over]" not in text
    assert "  Given: task [no earlier hand-over of the step on record]" in text
    assert "  Given: task (changed) [against visit 3, run dev-3]" in text


def test_a_visit_whose_only_record_is_a_persons_move_has_no_run_said_to_be_gone(
    store: ForemanStore, database: str
) -> None:
    _, task = _task(store)
    _move(task, "review", "develop", "move", _at(5), 2, made_by=OVERRIDE, actor="olga")
    store.save_task(task)

    timeline = _timeline(store, task.id)
    [visit] = _visits(timeline)
    assert visit["runs"] == [] and visit["start_read_from"] == "ledger"
    text = _cli(database, task.id)
    assert f"review, visit 2: {_at(5)} (its first record in the ledger) ->" in text
    assert "not kept" not in text


def test_a_visit_whose_run_the_ledger_names_and_pruning_removed_says_so(store: ForemanStore, database: str) -> None:
    _, task = _task(store)
    _fact(task, "step.given", _given(("task", "t", 5)), _at(1), "develop", 1, run_id="dev-gone")
    _move(task, "develop", "review", "done", _at(2), 1, run_id="dev-gone")
    store.save_task(task)

    text = _cli(database, task.id)
    assert f"develop, visit 1: {_at(1)} (its first record in the ledger; its run is not kept) ->" in text


def test_a_task_that_ran_with_no_instance_is_not_said_to_have_no_step_started(
    store: ForemanStore, database: str
) -> None:
    _, task = _task(store)
    _fact(task, "step.given", _given(("task", "t", 5)), _at(1), "develop", 1, run_id="dev-1")
    store.save_task(task)

    text = _cli(database, task.id)
    assert "no step has started" not in text
    assert "Workflow: none on record" in text


def test_a_gate_decided_before_migration_70_is_one_visit_too(store: ForemanStore) -> None:
    """Rows written before migration 70 are read apart only by another run: a decision names its move's run."""

    _, task = _task(store)
    _move(task, "review", "merge_approval", "approve", _at(0), 1, run_id="rv-1")
    _move(task, "merge_approval", "merge", "approve", _at(10), 1, actor="olga", run_id="hg-1")
    _fact(task, "gate.decision", {"decision": "approve", "note": None, "policy": "merge_approval"}, _at(11),
          "merge_approval", 1, level=PERSON_SAID, actor="olga", run_id="hg-1")
    store.save_task(task)

    [gate] = _visits(_timeline(store, task.id), "merge_approval")
    assert not gate["shares_number"]
    assert [f["name"] for f in gate["said"]] == ["gate.decision"] and gate["move_out"]["run_id"] == "hg-1"


def test_rows_written_since_migration_70_are_one_visit_whatever_their_order(store: ForemanStore) -> None:
    from foreman.domain.timeline import build_timeline

    _, task = _task(store)
    _move(task, "merge_approval", "develop", "deny", _at(10), 1, actor="olga", run_id="hg-1")
    _fact(task, "gate.decision", {"decision": "deny"}, _at(11), "merge_approval", 1,
          level=PERSON_SAID, actor="olga", run_id="hg-1")
    # Another run's fact after the move out: before migration 70 it would start another visit.
    _fact(task, "step.given", _given(("x", "x", 1)), _at(12), "merge_approval", 1, run_id="other")
    store.save_task(task)
    moves, facts = store.transitions(task.id), store.facts(task.id)
    task_row = {"id": task.id, "title": "T", "status": "in_progress", "open_visit": None}

    since = build_timeline(task=task_row, instance=None, transitions=moves, facts=facts, numbered_since=_at(0))
    before = build_timeline(task=task_row, instance=None, transitions=moves, facts=facts, numbered_since=_at(30))
    assert [(v["visit"], v["shares_number"]) for v in _visits(since)] == [(1, False)]
    assert [(v["visit"], v["shares_number"]) for v in _visits(before)] == [(1, True), (1, True)]


def test_the_database_records_when_visits_were_numbered_apart(store: ForemanStore) -> None:
    applied = store.migration_applied_at(70)
    assert applied is not None
    assert store.migration_applied_at(10_000) is None
    _, task = _task(store)
    json.dumps(_timeline(store, task.id))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

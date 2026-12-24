"""Every move of a task through its workflow is one transition, kept for good (ADR-0053 decision 2)."""

from __future__ import annotations

import ast
import json
import re
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import pytest

import test_routes_on_facts as routes_tests
import test_workflow_gates as gates_tests
from test_task_responsible import _as, _client, _team
from foreman.cli import main
from foreman.domain.transitions import MADE_BY, TransitionError, move_task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.store import ForemanStore
from foreman.store.transitions import TransitionStore

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "foreman"
#: The one function that changes the step a task is at.
MOVER = PACKAGE / "domain" / "transitions.py"
#: Where SQL writes the step: with the moves (``TaskStore``), and a person's
#: Block applied when the step ends, which makes its move in the same statement's transaction.
SQL_STEP_WRITERS = {PACKAGE / "store" / "tasks.py", PACKAGE / "store" / "holds.py"}


def _moves(store: ForemanStore, task_id: str) -> list[tuple]:
    return [
        (move.from_step, move.to_step, move.outcome, move.made_by)
        for move in store.transitions(task_id)
    ]


# --- The table ---------------------------------------------------------------------


def test_the_table_has_the_fields_named_and_who_made_a_move_is_a_closed_list(store: ForemanStore) -> None:
    columns = {
        row["column_name"]
        for row in store._connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'transitions'"
        ).fetchall()
    }
    assert {
        "instance_id", "from_step", "to_step", "outcome", "made_by", "actor", "reason",
        "subject", "run_id", "visit", "at", "facts_json", "default_step",
        "rested_on_json",
    } <= columns
    assert MADE_BY == ("step", "policy", "override")
    with pytest.raises(Exception):
        with store._connection:
            store._connection.execute(
                "INSERT INTO transitions (id, project_id, owner_kind, owner_id, outcome, made_by, at) "
                "VALUES ('x', 'p', 'task', 't', 'done', 'engine', now())"
            )


def test_a_move_names_who_made_it_from_the_closed_list(store: ForemanStore) -> None:
    project, olga, *_ = _team(store)
    task = _as(store, olga).file_task(project, title="Work").task
    with pytest.raises(TransitionError):
        move_task(task, "develop", made_by="engine", outcome="done")
    with pytest.raises(TransitionError):
        move_task(task, "develop", made_by="policy", outcome="approve")
    with pytest.raises(TransitionError):
        move_task(task, "develop", made_by="override", outcome="unblock")


# --- One writer ------------------------------------------------------------------------


def _assigns_the_step(node: ast.AST) -> bool:
    """Whether ``node`` writes ``workflow_current_step``: an assignment of any shape, a setattr, a keyword."""

    targets: list[ast.AST] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        targets = [node.target]
    while targets:
        target = targets.pop()
        if isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
            targets.extend(target.elts if not isinstance(target, ast.Starred) else [target.value])
        elif isinstance(target, ast.Attribute) and target.attr == "workflow_current_step":
            return True
    if isinstance(node, ast.Call):
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name in ("setattr", "__setattr__") and any(
            isinstance(arg, ast.Constant) and arg.value == "workflow_current_step" for arg in node.args
        ):
            return True
    return isinstance(node, ast.keyword) and node.arg == "workflow_current_step"


#: ``workflow_current_step = `` in SQL that sets it, not a comparison after WHERE, AND or OR.
_SQL_SET = re.compile(r"(?<![=!<>])workflow_current_step\s*=(?!=)")


def _sql_sets_the_step(text: str) -> bool:
    for match in _SQL_SET.finditer(text):
        before = text[: match.start()].rstrip().upper()
        if not before.endswith(("WHERE", "AND", "OR", "(")):
            return True
    return False


def test_nothing_but_move_task_changes_the_step_a_task_is_at() -> None:
    writers = []
    sql_writers = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if path != MOVER and _assigns_the_step(node):
                writers.append(str(path.relative_to(ROOT)))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and _sql_sets_the_step(node.value):
                sql_writers.add(path)
    # The others are a task read from the store, made with its stored step,
    # and a sprint's place read from the store, made with its own (FOR-279).
    assert writers == ["foreman/store/rows.py", "foreman/store/workflow_instances.py"], writers
    assert sql_writers == SQL_STEP_WRITERS, sql_writers


def test_no_code_deletes_or_changes_a_transition() -> None:
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(DELETE\s+FROM|UPDATE|TRUNCATE)\s+(TABLE\s+)?transitions\b", text, re.I), path


def test_the_step_and_its_row_are_one_transaction(store: ForemanStore) -> None:
    project, olga, *_ = _team(store)
    task = store.get_task(_as(store, olga).file_task(project, title="Work").task.id)
    move_task(task, "develop", made_by="step", outcome="start")

    with mock.patch.object(TransitionStore, "write_moves", side_effect=RuntimeError("no row")):
        with pytest.raises(RuntimeError):
            store.update_task_engine_state(task)

    assert store.get_task(task.id).workflow_current_step is None
    assert store.transitions(task.id) == []
    store.update_task_engine_state(task)
    assert store.get_task(task.id).workflow_current_step == "develop"
    assert _moves(store, task.id) == [(None, "develop", "start", "step")]
    assert task.pending_moves == []


def test_a_task_read_from_the_store_changes_its_step_only_with_a_move(store: ForemanStore) -> None:
    project, olga, *_ = _team(store)
    task = store.get_task(_as(store, olga).file_task(project, title="Work").task.id)
    older = store.get_task(task.id)
    move_task(task, "develop", made_by="step", outcome="start")
    store.save_task(task)

    # A copy read before the move does not put the task back where it was.
    older.title = "Renamed"
    store.save_task(older)
    store.update_task_engine_state(older)
    # Nor does a write of the field by any other road.
    setattr(older, "workflow_current_step", "review")
    store.save_task(older)

    stored = store.get_task(task.id)
    assert (stored.workflow_current_step, stored.title) == ("develop", "Renamed")
    assert _moves(store, task.id) == [(None, "develop", "start", "step")]


def test_the_engine_putting_a_task_back_where_it_is_is_no_move(store: ForemanStore) -> None:
    project, olga, *_ = _team(store)
    task = store.get_task(_as(store, olga).file_task(project, title="Work").task.id)
    move_task(task, "develop", made_by="step", outcome="start")
    assert move_task(task, "develop", made_by="step", outcome="wait") is None
    assert move_task(task, "develop", made_by="step", outcome="failure", again=True) is not None
    assert len(task.pending_moves) == 2


# --- A step's outcome, a gate, a setting --------------------------------------------------


class StepAndPolicyMoves(unittest.TestCase):
    # The merge gate's flows (``test_workflow_gates.py``), read here for their moves.
    _workspace = gates_tests.MergeGateFlowTests._workspace
    _developer = gates_tests.MergeGateFlowTests._developer
    _seed = gates_tests.MergeGateFlowTests._seed
    _paused_at_merge_gate = gates_tests.MergeGateFlowTests._paused_at_merge_gate

    def test_each_steps_outcome_is_a_move_and_merge_approval_auto_is_a_policy(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": gates_tests._ScriptedRunner(
                        [self._developer(repo), gates_tests._reviewer_sees_tests_then_approves]
                    )
                },
            )
            orchestrator.run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")

            moves = store.transitions(task.id)
            self.assertEqual(
                [(m.from_step, m.to_step, m.outcome, m.made_by) for m in moves],
                [
                    (None, "develop", "start", "step"),
                    ("develop", "test", "done", "step"),
                    ("test", "review", "success", "step"),
                    ("review", "merge_approval", "approve", "step"),
                    ("merge_approval", "merge", "approve", "policy"),
                    ("merge", "done", "success", "step"),
                    ("done", None, "success", "step"),
                ],
            )
            instance = store.workflow_instance("task", task.id)
            self.assertTrue(all(m.instance_id == instance.id for m in moves))
            runs = {run.id: run for run in store.list_runs(task_id=task.id)}
            develop = moves[1]
            self.assertEqual(runs[develop.run_id].workflow_step, "develop")
            self.assertEqual(develop.visit, 1)
            self.assertEqual(develop.subject, runs[develop.run_id].commit_sha)
            gate = moves[4]
            self.assertEqual(gate.actor, "merge_approval=auto")
            gate_run = runs[gate.run_id]
            self.assertEqual((gate_run.workflow_step, gate.subject), ("merge_approval", gate_run.commit_sha))
            self.assertIsNotNone(gate.subject)
            self.assertEqual([m.seq for m in moves], sorted(m.seq for m in moves))

    def test_a_gate_answered_by_a_person_names_them(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, _ = self._paused_at_merge_gate(store, repo)

            Mutations(store, via="cli", actor="olga").decide_gate(
                store.get_task(task.id), "approve", "looked at it"
            )

            move = store.transitions(task.id)[-1]
            self.assertEqual(
                (move.from_step, move.to_step, move.outcome, move.made_by, move.actor, move.reason),
                ("merge_approval", "merge", "approve", "step", "olga", "looked at it"),
            )
            decision = store.get_human_gate_decision(task.id, "merge_approval")
            self.assertEqual(move.subject, decision.branch_sha)
            self.assertEqual(move.run_id, decision.run_id)
            self.assertEqual(store.get_task(task.id).workflow_current_step, "merge")

    def test_a_denial_sends_the_task_back_with_the_person_named(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, _ = self._paused_at_merge_gate(store, repo)

            Mutations(store, via="cli", actor="olga").send_back(store.get_task(task.id), "Name it better.")

            move = store.transitions(task.id)[-1]
            self.assertEqual(
                (move.from_step, move.to_step, move.outcome, move.made_by, move.actor, move.reason),
                ("merge_approval", "develop", "deny", "step", "olga", "Name it better."),
            )
            self.assertEqual(store.get_task(task.id).workflow_current_step, "develop")

    def test_the_engine_resuming_a_gate_names_the_person(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, orchestrator = self._paused_at_merge_gate(store, repo)

            orchestrator.resume_human_gate(task.id, outcome="approve", decided_by="olga")

            moves = store.transitions(task.id)
            self.assertIn(("merge_approval", "merge", "approve", "step", "olga"),
                          [(m.from_step, m.to_step, m.outcome, m.made_by, m.actor) for m in moves])
            # The next step was started from the step the answer moved it to: no second move.
            self.assertEqual([m.to_step for m in moves].count("merge"), 1)
            self.assertEqual(store.get_task(task.id).status, "done")


# --- A route a condition chose -------------------------------------------------------------


class ConditionalRouteMoves(routes_tests._Repo):
    def test_a_route_chosen_by_facts_records_them_and_where_the_default_went(self) -> None:
        store, task = routes_tests.RoutingRunTests._run(self, criteria="It works.", files=["docs/a.md"])

        moves = store.transitions(task.id)
        routed = next(m for m in moves if m.from_step == "develop")
        self.assertEqual((routed.to_step, routed.made_by, routed.outcome), ("docs_test", "step", "done"))
        self.assertEqual(routed.default_step, "test")
        self.assertEqual(routed.facts["held"], ["changed_only:docs"])
        self.assertEqual(routed.facts["values"], {"changed_only:docs": True})
        changes = routed.facts["changes"]
        self.assertEqual(changes["paths"], ["docs/a.md"])
        self.assertEqual(changes["groups"], {"docs": ["docs/**"]})
        self.assertTrue(changes["head"])

        default = next(m for m in moves if m.from_step == "route")
        self.assertEqual((default.to_step, default.default_step), ("develop", "develop"))
        self.assertTrue(default.facts["default"])
        self.assertEqual(default.facts["not_held"], ["no_criteria"])
        self.assertEqual(default.facts["values"], {"no_criteria": False})

    def test_a_route_without_facts_records_none(self) -> None:
        store, task = routes_tests.RoutingRunTests._run(self, criteria="It works.", files=["docs/a.md"])

        plain = next(m for m in store.transitions(task.id) if m.from_step == "docs_test")
        self.assertIsNone(plain.facts)
        self.assertIsNone(plain.default_step)


# --- A person's moves -------------------------------------------------------------------------


def _under_way(store: ForemanStore, *, at: str = "review"):
    project, olga, mia, _ = _team(store)
    sprint = _as(store, olga).create_sprint(project, title="First")
    task = store.get_task(_as(store, olga).add_task(sprint, title="Work").id)
    task.status = "in_progress"
    move_task(task, at, made_by="step", outcome="start")
    store.save_task(task)
    return project, olga, store.get_task(task.id)


def test_a_block_and_an_unblock_that_starts_the_workflow_over_are_a_persons_moves(store: ForemanStore) -> None:
    _, olga, task = _under_way(store)
    people = Mutations(store, via="cli", actor="olga")

    people.block_task(task, "Wait for the API.")
    people.unblock_task(store.get_task(task.id))

    moves = store.transitions(task.id)
    assert [(m.from_step, m.to_step, m.outcome, m.made_by, m.actor, m.reason) for m in moves[1:]] == [
        ("review", None, "block", "override", "olga", "Wait for the API."),
        (None, None, "unblock", "override", "olga", "unblock"),
    ]
    stored = store.get_task(task.id)
    assert (stored.status, stored.workflow_current_step) == ("todo", None)


def test_an_unblock_that_resumes_elsewhere_is_a_persons_move(store: ForemanStore) -> None:
    from foreman.domain.blocks import resuming

    _, _, task = _under_way(store, at="test")
    task.status = "blocked"
    task.blocked_reason = "The worker was lost."
    task.block = resuming("step_lost", "test")
    store.save_task(task)

    Mutations(store, via="cli", actor="mia").unblock_task(store.get_task(task.id), reason="It is back.")

    last = store.transitions(task.id)[-1]
    assert (last.from_step, last.to_step, last.made_by, last.actor, last.reason) == (
        "test", "test", "override", "mia", "It is back."
    )


def test_a_block_that_waited_for_the_step_names_who_asked(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    store.request_task_block(task.id, reason="Hold on.", by="olga")

    assert store.apply_requested_block(task.id) == "Hold on."

    last = store.transitions(task.id)[-1]
    assert (last.from_step, last.to_step, last.outcome, last.made_by, last.actor, last.reason) == (
        "review", None, "block", "override", "olga", "Hold on."
    )
    assert store.get_task(task.id).workflow_current_step is None


def test_a_close_by_hand_a_cancel_and_a_reopen_are_a_persons_moves(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    people = Mutations(store, via="cli", actor="olga")

    people.complete_task(task, "Done in another repository.")
    people.reopen_task(store.get_task(task.id))
    people.cancel_task(store.get_task(task.id))

    assert [(m.from_step, m.outcome, m.made_by, m.actor, m.reason) for m in store.transitions(task.id)[1:]] == [
        ("review", "complete", "override", "olga", "Done in another repository."),
        (None, "reopen", "override", "olga", "reopen"),
        (None, "cancel", "override", "olga", "cancel"),
    ]


# --- Kept for good ---------------------------------------------------------------------------


def test_pruning_old_runs_and_events_leaves_the_transitions_and_their_run_ids(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    Mutations(store, via="cli", actor="olga").block_task(task, "Stop.")
    run_id = store.list_runs(task_id=task.id)[-1].id
    closed = store.get_task(task.id)
    closed.status = "done"
    move_task(closed, None, made_by="override", outcome="complete", actor="olga", run_id=run_id)
    store.save_task(closed)
    before = store.transitions(task.id)
    with store._connection:
        store._connection.execute("UPDATE runs SET completed_at = '2000-01-01', created_at = '2000-01-01'")
        store._connection.execute("UPDATE events SET timestamp = '2000-01-01'")

    assert store.prune_old_events(project_id=task.project_id, older_than="2001-01-01") > 0
    assert store.prune_old_runs(project_id=task.project_id, older_than="2001-01-01") > 0

    assert store.list_runs(task_id=task.id) == []
    after = store.transitions(task.id)
    assert after == before
    assert after[-1].run_id == run_id


def test_deleting_a_sprint_leaves_its_tasks_transitions(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    before = store.transitions(task.id)

    store.delete_sprint(task.sprint_id)

    assert store.transitions(task.id) == before


def test_the_database_refuses_to_delete_or_change_a_transition(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    for statement in (
        "DELETE FROM transitions WHERE owner_id = %s",
        "UPDATE transitions SET reason = 'x' WHERE owner_id = %s",
    ):
        with pytest.raises(Exception, match="ledger"):
            with store._connection:
                store._connection.execute(statement, (task.id,))
    assert len(store.transitions(task.id)) == 1


# --- Read back ---------------------------------------------------------------------------------


def test_the_timeline_lists_the_moves_in_order(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _, olga, task = _under_way(store)
        people = Mutations(store, via="cli", actor="olga")
        people.block_task(task, "Stop.")
        people.unblock_task(store.get_task(task.id))
        expected = [m.id for m in store.transitions(task.id)]
    assert len(expected) == 3

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task.id, "--json", "--db", database]) == 0
    timeline = json.loads(out.getvalue())

    def moves(entries):
        found = []
        for entry in entries:
            if entry["kind"] == "move":
                found.append(entry)
            elif entry["kind"] == "visit":
                found.extend(entry["moves"] + ([entry["move_out"]] if entry["move_out"] else []))
        return found

    listed = moves(timeline["entries"])
    assert [m["id"] for m in listed] == expected
    assert [m["outcome"] for m in listed] == ["start", "block", "unblock"]

    response = _client(database, "olga").get(f"/api/v1/tasks/{task.id}/timeline")
    assert response.status_code == 200, response.text
    assert response.json()["entries"] == timeline["entries"]
    assert "transitions" not in _client(database, "olga").get(f"/api/v1/tasks/{task.id}").json()

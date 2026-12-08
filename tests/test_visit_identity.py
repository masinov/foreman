"""A visit of a step has a number of its own, apart from the cap's count (FOR-F120).

The count a step's cap reads is given back (an answered question, a quota)
or set back (an unblock after a cap, ``--reset-visits``, a restart). The
number a visit is known by is not: it grows by one each time the step is
entered and is never reused, so the facts and moves of each visit are read
apart (``by_step_and_visit``).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from foreman.domain.facts import by_step_and_visit
from foreman.mutations import Mutations
from foreman.mutations.tasks import TaskMutations

import test_ask_a_person as ask_tests
from engine_support import OrchestratorTestCase
import test_step_cap as cap_tests


def _visits(store, task_id: str, step: str) -> dict[int | None, list[str]]:
    """The names of a step's facts, by the visit each was written under."""

    grouped: dict[int | None, list[str]] = {}
    for group in by_step_and_visit(store.facts(task_id)):
        if group["step"] == step:
            grouped.setdefault(group["visit"], []).extend(f["name"] for f in group["facts"])
    return grouped


class AQuestionsVisitTests(OrchestratorTestCase):
    """The visit that asked and the visit that runs with the answer are two."""

    # The asking and answering of ``test_ask_a_person``, without its tests.
    _start = ask_tests.AskedAndAnsweredTests._start
    _developer_asks = ask_tests.AskedAndAnsweredTests._developer_asks
    _developer_finishes = ask_tests.AskedAndAnsweredTests._developer_finishes
    _run = ask_tests.AskedAndAnsweredTests._run
    _ask = ask_tests.AskedAndAnsweredTests._ask
    _run_after_answer = ask_tests.AskedAndAnsweredTests._run_after_answer

    def test_the_visit_that_asked_and_the_one_after_the_answer_are_read_apart(self) -> None:
        store, project, task = self._ask(False)
        asked = store.get_task(task.id)
        # The cap's count is given back; the visit keeps its number.
        self.assertEqual(asked.step_visit_counts.get("develop", 0), 0)
        self.assertEqual(asked.step_visit_numbers["develop"], 1)

        Mutations(store, via="cli", actor="mario").answer_question(asked, text="Use the spec.")
        self._run_after_answer(store, project)
        done = store.get_task(task.id)
        self.assertEqual(done.status, "done")
        self.assertEqual(done.step_visit_counts["develop"], 1)
        self.assertEqual(done.step_visit_numbers["develop"], 2)

        visits = _visits(store, task.id, "develop")
        # The question's block starts in the visit that asked; nothing of it is under no visit.
        self.assertNotIn(None, visits)
        self.assertEqual(sorted(visits), [1, 2])
        self.assertIn("block.started", visits[1])
        self.assertEqual(visits[1].count("step.given"), 1)
        self.assertEqual(visits[2].count("step.given"), 1)
        # The work is the second visit's: the visit that asked changed nothing.
        self.assertEqual(visits[2].count("step.changes"), 1)
        self.assertEqual(visits[1].count("step.changes"), 0)

        # Each fact's run is a run of its own visit.
        runs = {run.id: run for run in store.list_runs(task_id=task.id)}
        [first, second] = [
            fact for fact in store.facts(task.id) if fact.name == "step.given" and fact.step == "develop"
        ]
        self.assertEqual((first.visit, runs[first.run_id].outcome), (1, "ask"))
        self.assertEqual((second.visit, runs[second.run_id].outcome), (2, "done"))

        # The move out of develop is the second visit's.
        [left] = [move for move in store.transitions(task.id) if move.from_step == "develop" and move.to_step != "develop"]
        self.assertEqual(left.visit, 2)


class AnUnblockedCapsVisitTests(cap_tests._CapCase):
    """A step run once more after its cap is a visit of its own, not the cap's last again."""

    def test_the_visit_after_an_unblock_has_the_next_number(self) -> None:
        store, project, task = self._start(cap=2)
        self._run(store, project, ["deny", "deny"])
        capped = store.get_task(task.id)
        self.assertEqual(capped.step_visit_numbers["review"], 2)
        fake = SimpleNamespace(workflows=self.workflow_map, roles=self.roles)
        with mock.patch("foreman.definitions.layers.project_definitions", return_value=fake):
            TaskMutations(store, via="cli").unblock_task(capped)
            # The cap's count is set back to run the step once more; the number is not.
            unblocked = store.get_task(task.id)
            self.assertEqual(unblocked.step_visit_counts["review"], 1)
            self.assertEqual(unblocked.step_visit_numbers["review"], 2)
            self._run(store, project, ["approve"])
        done = store.get_task(task.id)
        self.assertEqual(done.status, "done")
        self.assertEqual(done.step_visit_counts["review"], 2)
        self.assertEqual(done.step_visit_numbers["review"], 3)

        verdicts = {
            fact.visit: fact.value["outcome"]
            for fact in store.facts(task.id)
            if fact.name == "review.verdict"
        }
        self.assertEqual(verdicts, {1: "deny", 2: "deny", 3: "approve"})
        visits = _visits(store, task.id, "review")
        self.assertEqual(sorted(v for v in visits if v is not None), [1, 2, 3])
        self.assertEqual(visits[3].count("review.verdict"), 1)

        # Each visit's move out of review has its own number.
        moves = [move.visit for move in store.transitions(task.id) if move.from_step == "review" and move.to_step != "review"]
        self.assertEqual(moves, [1, 2, 3])

    def test_reset_visits_starts_the_counts_over_and_keeps_the_numbers(self) -> None:
        store, project, task = self._start(cap=2)
        self._run(store, project, ["deny", "deny"])
        fake = SimpleNamespace(workflows=self.workflow_map, roles=self.roles)
        with mock.patch("foreman.definitions.layers.project_definitions", return_value=fake):
            capped = store.get_task(task.id)
            self.assertEqual(capped.step_visit_numbers, capped.step_visit_counts)
            TaskMutations(store, via="cli").unblock_task(capped, reset_visits=True)
            resumed = store.get_task(task.id)
            self.assertEqual(resumed.step_visit_counts, {})
            self.assertEqual(resumed.step_visit_numbers, capped.step_visit_numbers)
            self._run(store, project, ["approve"])
        verdicts = [
            (fact.visit, fact.value["outcome"]) for fact in store.facts(task.id) if fact.name == "review.verdict"
        ]
        self.assertEqual(verdicts, [(1, "deny"), (2, "deny"), (3, "approve")])



def test_the_migration_numbers_a_task_past_every_visit_on_record(store) -> None:
    """Migration 70 starts each step's number at the highest it already has.

    Its count, or a visit its moves or facts were written under (a count
    given back left facts under a higher number than the count): the next
    visit is numbered past all of them.
    """

    from foreman.domain.facts import ENGINE_RAN, record_fact
    from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS
    from test_transitions import _under_way

    _, _, task = _under_way(store, at="test")
    record_fact(task, "tests.result", {"command": "true", "exit_code": 0, "timed_out": False},
                level=ENGINE_RAN, actor="_builtin:run_tests", step="test", visit=4)
    store.save_task(task)
    untouched = store.get_task(
        Mutations(store, via="cli", actor="olga").add_task(store.get_sprint(task.sprint_id), title="Other").id
    )
    with store._connection:
        store._connection.execute(
            "UPDATE tasks SET step_visit_numbers = '{}', step_visit_counts = %s WHERE id = %s",
            ('{"test": 2, "review": 3}', task.id),
        )
        store._connection.execute(
            "UPDATE tasks SET step_visit_numbers = '{}', step_visit_counts = '{}' WHERE id = %s",
            (untouched.id,),
        )
    [script] = [script for version, _, script in POSTGRES_MIGRATIONS if version == 70]
    with store._connection:
        store._connection.execute(script[script.index("UPDATE tasks AS t"):])
    assert store.get_task(task.id).step_visit_numbers == {"test": 4, "review": 3}
    assert store.get_task(untouched.id).step_visit_numbers == {}
    numbered = store.get_task(task.id)
    assert numbered.start_visit("test") == 5

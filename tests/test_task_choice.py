"""The task choice: every task that may start, and why the others may not (ADR-0051, FOR-247).

``choose_tasks`` is pure: these tests need no database.
"""

from __future__ import annotations

import unittest

from foreman.domain.models import Event, Run, Task
from foreman.engine.plan import PLAN_EVENT, expected_paths, shared_paths
from foreman.engine.selection import (
    ALONE_LABEL,
    choose_tasks,
    known_tasks,
    planned_files,
)


def task(task_id: str, *, status: str = "todo", depends_on=(), labels=()) -> Task:
    return Task(
        id=task_id,
        sprint_id="s",
        project_id="p",
        title=task_id,
        status=status,
        depends_on_task_ids=list(depends_on),
        labels=list(labels),
    )


def ids(tasks) -> list[str]:
    return [t.id for t in tasks]


class PlacesTests(unittest.TestCase):
    def test_tasks_start_in_the_order_given_up_to_the_free_places(self) -> None:
        a, b, c = task("a"), task("b"), task("c")
        choice = choose_tasks([a, b, c], places=2)
        self.assertEqual(ids(choice.start), ["a", "b"])
        skip = choice.reason_for("c")
        self.assertEqual((skip.reason, skip.waits_for), ("places_taken", ()))

    def test_no_free_place_starts_nothing(self) -> None:
        choice = choose_tasks([task("a")], under_way=[task("u", status="in_progress")], places=0)
        self.assertEqual(choice.start, ())
        self.assertEqual(choice.reason_for("a").reason, "places_taken")

    def test_tasks_without_a_plan_run_beside_others(self) -> None:
        # The owner, 2026-12-07: a task without a plan may run beside others.
        under_way = [task("u", status="in_progress")]
        choice = choose_tasks([task("a"), task("b")], under_way=under_way, places=2)
        self.assertEqual(ids(choice.start), ["a", "b"])
        self.assertEqual(choice.skipped, ())

    def test_sprint_order_is_only_a_start_order(self) -> None:
        # A task held back does not hold back the ones after it.
        first = task("first", depends_on=["elsewhere"])
        choice = choose_tasks([first, task("second")], places=1)
        self.assertEqual(ids(choice.start), ["second"])
        self.assertEqual(choice.reason_for("first").reason, "depends_on")


class DependencyTests(unittest.TestCase):
    def test_a_dependency_not_done_holds_the_task(self) -> None:
        dep = task("dep", status="todo")
        waiting = task("waiting", depends_on=["dep"])
        choice = choose_tasks([waiting], places=3, known={"dep": dep})
        skip = choice.reason_for("waiting")
        self.assertEqual((skip.reason, skip.waits_for), ("depends_on", ("dep",)))

    def test_a_done_dependency_lets_the_task_start(self) -> None:
        dep = task("dep", status="done")
        choice = choose_tasks([task("next", depends_on=["dep"])], places=1, known={"dep": dep})
        self.assertEqual(ids(choice.start), ["next"])

    def test_an_unknown_dependency_is_not_done(self) -> None:
        choice = choose_tasks([task("next", depends_on=["gone"])], places=1)
        self.assertEqual(choice.reason_for("next").waits_for, ("gone",))

    def test_a_task_chosen_in_the_same_choice_is_not_done(self) -> None:
        first = task("first")
        second = task("second", depends_on=["first"])
        choice = choose_tasks([first, second], places=2)
        self.assertEqual(ids(choice.start), ["first"])
        self.assertEqual(choice.reason_for("second").reason, "depends_on")

    def test_a_dependency_chain_with_a_task_under_way_holds_a_part_way_task(self) -> None:
        # top depends on middle (done), which depends on bottom, under way again.
        bottom = task("bottom", status="in_progress")
        middle = task("middle", status="done", depends_on=["bottom"])
        top = task("top", status="in_progress", depends_on=["middle"])
        choice = choose_tasks([top], under_way=[bottom], places=1, known={"middle": middle})
        skip = choice.reason_for("top")
        self.assertEqual((skip.reason, skip.waits_for), ("depends_on", ("bottom",)))

    def test_a_chain_holds_in_either_direction(self) -> None:
        # The task under way waits, through a chain, for the candidate.
        candidate = task("candidate", status="in_progress")
        middle = task("middle", status="done", depends_on=["candidate"])
        running = task("running", status="in_progress", depends_on=["middle"])
        choice = choose_tasks([candidate], under_way=[running], places=1, known={"middle": middle})
        self.assertEqual(choice.reason_for("candidate").waits_for, ("running",))

    def test_a_part_way_task_is_not_held_by_its_own_dependencies(self) -> None:
        # It was started once they were met; it is resumed, as today.
        part_way = task("part", status="in_progress", depends_on=["reopened"])
        choice = choose_tasks([part_way], places=1, known={"reopened": task("reopened")})
        self.assertEqual(ids(choice.start), ["part"])

    def test_a_cycle_does_not_loop(self) -> None:
        a = task("a", status="done", depends_on=["b"])
        b = task("b", status="done", depends_on=["a"])
        choice = choose_tasks([task("c", depends_on=["a"])], places=1, known={"a": a, "b": b})
        self.assertEqual(ids(choice.start), ["c"])


class AloneTests(unittest.TestCase):
    def test_a_task_labelled_alone_waits_for_every_task_under_way(self) -> None:
        under_way = [task("u1", status="in_progress"), task("u2", status="in_progress")]
        choice = choose_tasks([task("m", labels=[ALONE_LABEL])], under_way=under_way, places=1)
        skip = choice.reason_for("m")
        self.assertEqual((skip.reason, skip.waits_for), ("alone", ("u1", "u2")))

    def test_a_task_labelled_alone_starts_when_nothing_is_under_way(self) -> None:
        choice = choose_tasks([task("m", labels=[ALONE_LABEL]), task("b")], places=2)
        self.assertEqual(ids(choice.start), ["m"])
        skip = choice.reason_for("b")
        self.assertEqual((skip.reason, skip.waits_for), ("alone", ("m",)))

    def test_nothing_starts_beside_a_task_under_way_labelled_alone(self) -> None:
        under_way = [task("m", status="in_progress", labels=[ALONE_LABEL])]
        choice = choose_tasks([task("b")], under_way=under_way, places=2)
        self.assertEqual(choice.reason_for("b").reason, "alone")


class WaitingTaskTests(unittest.TestCase):
    """A blocked or asking task counts in what conflicts with it, and holds nothing it waits for (FOR-F122)."""

    def test_a_to_do_task_a_blocked_task_depends_on_starts(self) -> None:
        # B was blocked before it ever ran (a person's Block, a cancelled dependency).
        target = task("t")
        blocked = task("b", status="blocked", depends_on=["t"])
        choice = choose_tasks([target], waiting=[blocked], places=1)
        self.assertEqual(ids(choice.start), ["t"])
        self.assertEqual(choice.skipped, ())

    def test_a_task_a_blocked_task_waits_for_through_a_chain_starts(self) -> None:
        candidate = task("candidate", status="in_progress")
        middle = task("middle", status="done", depends_on=["candidate"])
        blocked = task("b", status="blocked", depends_on=["middle"])
        choice = choose_tasks([candidate], waiting=[blocked], places=1, known={"middle": middle})
        self.assertEqual(ids(choice.start), ["candidate"])

    def test_a_task_that_depends_on_a_blocked_task_still_waits(self) -> None:
        blocked = task("b", status="blocked")
        part_way = task("p", status="in_progress", depends_on=["b"])
        choice = choose_tasks([task("d", depends_on=["b"]), part_way], waiting=[blocked], places=2)
        self.assertEqual(choice.start, ())
        self.assertEqual(choice.reason_for("d").waits_for, ("b",))
        self.assertEqual(choice.reason_for("p").waits_for, ("b",))

    def test_a_blocked_tasks_plan_still_holds_a_task_it_overlaps(self) -> None:
        files = {"b": ["foreman/a.py"], "c": ["foreman/a.py"]}
        choice = choose_tasks(
            [task("c")], waiting=[task("b", status="blocked")], places=1, expected_files=files
        )
        self.assertEqual(choice.reason_for("c").reason, "overlaps")

    def test_alone_means_nothing_else_moves_and_a_blocked_task_that_never_ran_does_not_move(self) -> None:
        # With one place, a task labelled alone starts beside a blocked task.
        never_ran = task("b", status="blocked")
        choice = choose_tasks([task("m", labels=[ALONE_LABEL])], waiting=[never_ran], places=1)
        self.assertEqual(ids(choice.start), ["m"])

    def test_a_task_blocked_by_an_old_failure_does_not_hold_a_task_labelled_alone(self) -> None:
        failed = task("b", status="blocked")
        choice = choose_tasks(
            [task("m", labels=[ALONE_LABEL])], waiting=[failed], places=1, expected_files={"b": ["x.py"]}
        )
        self.assertEqual(ids(choice.start), ["m"])

    def test_a_blocked_task_labelled_alone_holds_no_other_task(self) -> None:
        blocked_alone = task("m", status="blocked", labels=[ALONE_LABEL])
        choice = choose_tasks([task("a"), task("c")], waiting=[blocked_alone], places=2)
        self.assertEqual(ids(choice.start), ["a", "c"])

    def test_once_unblocked_a_task_labelled_alone_still_waits_for_every_task_under_way(self) -> None:
        part_way = task("m", status="in_progress", labels=[ALONE_LABEL])
        choice = choose_tasks([part_way], under_way=[task("u", status="in_progress")], places=1)
        self.assertEqual(choice.reason_for("m").reason, "alone")


class OverlapTests(unittest.TestCase):
    def test_the_same_expected_file_overlaps(self) -> None:
        under_way = [task("u", status="in_progress")]
        files = {"u": ["foreman/a.py", "docs/x.md"], "c": ["./foreman/a.py"]}
        choice = choose_tasks([task("c")], under_way=under_way, places=1, expected_files=files)
        skip = choice.reason_for("c")
        self.assertEqual((skip.reason, skip.waits_for, skip.paths), ("overlaps", ("u",), ("foreman/a.py",)))

    def test_a_directory_prefix_overlaps(self) -> None:
        under_way = [task("u", status="in_progress")]
        files = {"u": ["docs/guide/"], "c": ["docs/guide/runners.md"]}
        choice = choose_tasks([task("c")], under_way=under_way, places=1, expected_files=files)
        skip = choice.reason_for("c")
        self.assertEqual((skip.reason, skip.paths), ("overlaps", ("docs/guide",)))

    def test_a_shared_name_start_is_not_a_directory_prefix(self) -> None:
        under_way = [task("u", status="in_progress")]
        files = {"u": ["docs/guide"], "c": ["docs/guidebook.md"]}
        choice = choose_tasks([task("c")], under_way=under_way, places=1, expected_files=files)
        self.assertEqual(ids(choice.start), ["c"])

    def test_disjoint_plans_run_together(self) -> None:
        files = {"a": ["foreman/a.py"], "b": ["foreman/b.py"]}
        choice = choose_tasks([task("a"), task("b")], places=2, expected_files=files)
        self.assertEqual(ids(choice.start), ["a", "b"])

    def test_a_task_chosen_counts_for_the_ones_after_it(self) -> None:
        files = {"a": ["foreman/engine"], "b": ["foreman/engine/plan.py"]}
        choice = choose_tasks([task("a"), task("b")], places=2, expected_files=files)
        self.assertEqual(ids(choice.start), ["a"])
        self.assertEqual(choice.reason_for("b").waits_for, ("a",))

    def test_a_task_without_a_plan_overlaps_nothing(self) -> None:
        under_way = [task("u", status="in_progress")]
        files = {"u": ["foreman/a.py"]}
        choice = choose_tasks([task("c")], under_way=under_way, places=1, expected_files=files)
        self.assertEqual(ids(choice.start), ["c"])

    def test_a_conflict_is_named_before_places_taken(self) -> None:
        under_way = [task("u", status="in_progress")]
        files = {"u": ["a.py"], "c": ["a.py"]}
        choice = choose_tasks([task("c")], under_way=under_way, places=0, expected_files=files)
        self.assertEqual(choice.reason_for("c").reason, "overlaps")


class PlanPathTests(unittest.TestCase):
    def test_shared_paths_names_the_shorter_and_ignores_empty_lists(self) -> None:
        self.assertEqual(shared_paths(["a/b/c.py"], ["a/b"]), ("a/b",))
        self.assertEqual(shared_paths(["a.py"], []), ())
        self.assertEqual(shared_paths(["."], ["x/y.py"]), (".",))

    def test_expected_paths_reads_a_plan(self) -> None:
        fields = {"expected_files": [{"path": "./a.py", "why": "w"}, {"path": "a.py"}, {"path": ""}, "bad"]}
        self.assertEqual(expected_paths(fields), ("a.py",))
        self.assertEqual(expected_paths(None), ())


class _Store:
    """The few reads ``planned_files`` and ``known_tasks`` make."""

    def __init__(self, *, runs=(), events=(), tasks=()) -> None:
        self.runs, self.events = list(runs), list(events)
        self.tasks = {t.id: t for t in tasks}

    def list_runs(self, *, task_id):
        return [r for r in self.runs if r.task_id == task_id]

    def list_events(self, *, task_id):
        return [e for e in self.events if e.task_id == task_id]

    def get_task(self, task_id):
        return self.tasks.get(task_id)


class StoreReadTests(unittest.TestCase):
    def test_planned_files_are_the_applied_plans(self) -> None:
        run = Run(
            id="r1", task_id="t", project_id="p", role_id="planner", agent_backend="x", model="m",
            status="completed", workflow_step="plan",
            record={"kind": "plan", "fields": {"expected_files": [{"path": "docs/guide/", "why": "w"}]}},
        )
        applied = Event(id="e1", run_id="sys", task_id="t", project_id="p", event_type=PLAN_EVENT,
                        payload={"plan_run_id": "r1"})
        self.assertEqual(planned_files(_Store(runs=[run], events=[applied]), task("t")), ("docs/guide",))
        self.assertIsNone(planned_files(_Store(runs=[run]), task("t")))

    def test_known_tasks_follow_a_dependency_chain(self) -> None:
        store = _Store(tasks=[task("b", status="done", depends_on=["c"]), task("c", status="done")])
        known = known_tasks(store, [task("a", depends_on=["b", "gone"])])
        self.assertEqual(sorted(known), ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()

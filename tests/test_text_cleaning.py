"""Text from an agent is cleaned without ever failing the step.

Half of a surrogate pair cannot be written to the database or a log, and
JSON nested a thousand deep cannot be walked by recursion. Neither may fail a
step: a record that cannot be read is a record that is not valid, which the
agent is asked for again, and a character that cannot be kept is replaced.
"""

from __future__ import annotations

import json
import unittest

from foreman.definitions.question import read_question
from foreman.definitions.records import read_record
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.domain.text import REPLACEMENT, clean_incoming, without_lone_surrogates
from foreman.engine.output_contract import read_completion
from foreman.runner.base import AgentEvent
from foreman.runner.signals import extract_signal_events

from engine_support import DEV_REPORT
from review_collecting_support import EngineCase, completed, message

#: Read by Python's json, but too deep for recursion in Python.
DEEP = "[" * 2000 + "]" * 2000
#: Too deep for json itself, which raises RecursionError.
TOO_DEEP = "[" * 300_000 + "]" * 300_000
DEPTHS = {"deep": DEEP, "too deep to parse": TOO_DEEP}
VERY_DEEP = 200_000


class CleaningDoesNotRecurse(unittest.TestCase):
    def nested(self, kind: str, depth: int, leaf):
        value = leaf
        for _ in range(depth):
            value = [value] if kind == "list" else {"k": value}
        return value

    def test_any_depth_of_lists_or_objects_is_cleaned(self) -> None:
        for kind in ("list", "object"):
            with self.subTest(kind):
                cleaned = clean_incoming(self.nested(kind, VERY_DEEP, "end\ud83d"))
                inner = cleaned
                for _ in range(VERY_DEEP):
                    inner = inner[0] if kind == "list" else inner["k"]
                self.assertEqual(inner, "end" + REPLACEMENT)

    def test_strings_keys_and_pairs_are_cleaned_at_every_level(self) -> None:
        self.assertEqual(
            clean_incoming({"a\ud83d": ["😀", {"b": "\ud800", "c": [1, None, True, 2.5]}]}),
            {"a" + REPLACEMENT: ["\U0001f600", {"b": REPLACEMENT, "c": [1, None, True, 2.5]}]},
        )
        self.assertEqual(without_lone_surrogates("ok"), "ok")

    def test_the_original_is_left_as_it_was(self) -> None:
        original = {"a": ["\ud83d"]}
        clean_incoming(original)
        self.assertEqual(original, {"a": ["\ud83d"]})


class ARecordTooDeepToReadIsNotValid(unittest.TestCase):
    """Nested about 1,000 deep, JSON is refused by Python's own reader."""

    roles = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.roles = load_roles(default_roles_dir())

    def deep_block(self, head: str, nesting: str = DEEP) -> str:
        return f'```foreman-record\n{{{head}, "extra": {nesting}}}\n```\n'

    def test_a_nested_signal_is_still_a_signal(self) -> None:
        line = 'FOREMAN_SIGNAL: {"type": "progress", "message": "working", "extra": ' + DEEP + "}"
        _, (event,) = extract_signal_events(line)
        self.assertIn(event.event_type, ("signal.progress", "signal.invalid"))

    def test_every_kind_of_record_is_refused_in_words(self) -> None:
        declared = {r.completion.record.kind: r.completion.record for r in self.roles.values()
                    if r.completion.record is not None}
        self.assertGreaterEqual(set(declared), {"developer_report", "review_verdict", "plan"})
        for kind, declaration in declared.items():
            for depth, nesting in DEPTHS.items():
                with self.subTest(kind=kind, depth=depth):
                    fields, problem = read_record(declaration, self.deep_block('"summary": "s"', nesting))
                    self.assertIsNone(fields)
                    self.assertTrue(problem)

    def test_every_role_is_asked_again_not_failed(self) -> None:
        for role in self.roles.values():
            if role.completion.record is None:
                continue
            for depth, nesting in DEPTHS.items():
                with self.subTest(role=role.id, depth=depth):
                    reading = read_completion(
                        role, self.deep_block('"summary": "s"', nesting) + "\nAPPROVE\nTASK_COMPLETE")
                    self.assertEqual(reading.outcome, "error")
                    self.assertIsNone(reading.record)

    def test_a_question_too_deep_to_read_is_never_a_failure(self) -> None:
        for depth, nesting in DEPTHS.items():
            with self.subTest(depth=depth):
                asked = read_question(self.deep_block('"outcome": "ask", "question": "Which?"', nesting))
                # Read and refused in words, or not read at all: asked for again either way.
                self.assertTrue(asked is None or (asked[0] is None and asked[1]))


class NestedRecordsThroughTheEngine(EngineCase):
    NESTING = DEEP

    def test_a_developers_nested_record_is_asked_for_again(self) -> None:
        self.seed()
        work = self.developer()

        def nested(config):
            work(config)
            return (message(self.nested_block('"summary": "s"')), completed("dev"))

        self.orchestrator({
            1: nested,
            2: lambda config: (message("Did it.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev")),
            3: self.reviewer([]),
        }).run_project(self.project.id)
        self.assert_asked_again("develop")

    def test_a_reviewers_nested_record_is_asked_for_again(self) -> None:
        self.seed()
        self.orchestrator({
            1: self.developer(),
            2: lambda config: (message(self.nested_block('"criteria": []') + "\nAPPROVE"), completed("rev")),
            3: self.reviewer([]),
        }).run_project(self.project.id)
        self.assert_asked_again("review")

    def test_a_question_nested_too_deep_is_asked_for_again(self) -> None:
        self.seed()
        work = self.developer()

        def question(config):
            work(config)
            return (message(self.nested_block('"outcome": "ask", "question": "Which?"')), completed("dev"))

        self.orchestrator({
            1: question,
            2: lambda config: (message("Did it.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev")),
            3: self.reviewer([]),
        }).run_project(self.project.id)
        self.assert_asked_again("develop")

    def nested_block(self, head: str) -> str:
        return f'```foreman-record\n{{{head}, "extra": {self.NESTING}}}\n```\n'

    def assert_asked_again(self, step: str) -> None:
        runs = [r for r in self.store.list_runs(task_id="task-1") if r.workflow_step == step]
        self.assertGreaterEqual(len(runs), 2, "the step asked again")
        self.assertEqual((runs[0].status, runs[0].failure_type), ("completed", None), runs[0].outcome_detail)
        self.assertEqual(runs[0].outcome, "error")
        self.assertEqual(self.store.get_task("task-1").status, "done")


class RecordsTooDeepForJsonThroughTheEngine(NestedRecordsThroughTheEngine):
    """The same, nested past what Python's json reads."""

    NESTING = TOO_DEEP


class SurrogateInAVerdictsOwnWords(EngineCase):
    """Half of an emoji in the words around a record, in a reply or in the stream, loses nothing."""

    HALF = "\ud83d"

    def finish(self, handlers) -> None:
        self.seed()
        self.orchestrator(handlers).run_project(self.project.id)
        task = self.store.get_task("task-1")
        self.assertEqual(task.status, "done", [(r.workflow_step, r.outcome, r.outcome_detail)
                                                for r in self.store.list_runs(task_id="task-1")])

    def test_a_reason_with_half_a_pair_does_not_fail_the_task(self) -> None:
        self.finish({
            1: self.developer(),
            2: self.reviewer([("S2", "A criterion is not met.")], f"DENY: the label is cut: {self.HALF}"),
            3: self.developer("two\n"),
            4: self.reviewer([]),
        })
        denied = [r for r in self.store.list_runs(task_id="task-1") if r.outcome == "deny"][0]
        self.assertIn(REPLACEMENT, denied.outcome_detail)

    def test_an_approval_with_half_a_pair_in_its_words(self) -> None:
        self.finish({1: self.developer(), 2: self.reviewer([], f"APPROVE: fine {self.HALF}")})

    def test_a_developers_summary_with_half_a_pair(self) -> None:
        work = self.developer()

        def summary(config):
            work(config)
            return (message(f"Did it {self.HALF}.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))

        self.finish({1: summary, 2: self.reviewer([])})

    def test_any_other_text_of_the_stream_is_cleaned_before_it_is_saved(self) -> None:
        work = self.developer()

        def noisy(config):
            result = work(config)
            return (
                AgentEvent("agent.message", payload={"text": f"Thinking {self.HALF}", "phase": "commentary"}),
                AgentEvent("agent.command", payload={"command": f"echo {self.HALF}", "output": f"x{self.HALF}"}),
                *result,
            )

        self.finish({1: noisy, 2: self.reviewer([])})
        saved = json.dumps([e.payload for e in self.store.list_events(task_id="task-1")], ensure_ascii=True)
        self.assertNotIn("\\ud83d", saved)
        texts = [e.payload.get("text") for e in self.store.list_events(task_id="task-1")
                 if e.event_type == "agent.message"]
        self.assertIn(f"Thinking {REPLACEMENT}", texts)


if __name__ == "__main__":
    unittest.main()

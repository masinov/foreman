"""Comparing text an agent or a review wrote costs time in proportion to its length.

A review finding's whole text goes into the match key while a collecting
transaction holds the database's write lock, so no text, however it is
shaped, may take longer than a moment to compare.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from foreman.domain.findings import (
    FIELD_LIMITS,
    MAX_COMPARED_CHARACTERS,
    match_key,
    normalize_title,
    one_line,
    outside_path_key,
    path_without_line,
    review_match_text,
    review_title,
)
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.review_findings import ReviewFindings
from foreman.history.records import RunRecords
from foreman.notifications.delivery import NotificationDispatcher
from foreman.runner.signals import extract_signal_events
from foreman.store import ForemanStore

LONG = 200_000

#: Shapes that make a pattern backtrack: runs of one character, of each kind a pattern names.
SHAPES = {
    "dots then a letter": "." * LONG + "F",
    "dots": "." * LONG,
    "punctuation mix": ".,;:!?" * (LONG // 6) + "x",
    "colons": ":" * LONG,
    "spaces then a letter": " " * LONG + "x",
    "line breaks": "\n" * LONG + "x",
    "bullets": "1." * (LONG // 2),
    "digits and commas": "a.py:" + "1," * (LONG // 2),
    "quotes": "'" * LONG + "a",
    "an extension run": "a." + "b" * LONG + "(",
}


class TextComparison(unittest.TestCase):
    def assertQuick(self, name: str, work, limit: float = 1.0) -> None:
        started = time.perf_counter()
        work()
        took = time.perf_counter() - started
        self.assertLess(took, limit, f"{name} took {took:.2f}s")

    def test_a_long_text_is_compared_in_a_moment_whatever_its_shape(self) -> None:
        for shape, text in SHAPES.items():
            with self.subTest(shape):
                self.assertQuick("match_key", lambda: match_key("a.py", review_title(text), text=text))
                self.assertQuick("review_title", lambda: review_title(text))
                self.assertQuick("review_match_text", lambda: review_match_text(text))
                self.assertQuick("normalize_title", lambda: normalize_title(text))
                self.assertQuick("one_line", lambda: one_line(text))

    def test_a_path_is_evened_out_in_a_moment_whatever_its_shape(self) -> None:
        for shape, text in SHAPES.items():
            with self.subTest(shape):
                self.assertQuick("path_without_line", lambda: path_without_line(text))
                self.assertQuick("outside_path_key", lambda: outside_path_key("/" + text))

    def test_a_signal_with_a_long_text_is_read_in_a_moment(self) -> None:
        import json

        for shape, text in SHAPES.items():
            with self.subTest(shape):
                line = "FOREMAN_SIGNAL: " + json.dumps(
                    {"type": "finding", "title": "T", "severity": "S3", "detail": text[:20_000], "evidence": "e"}
                )
                self.assertQuick("extract_signal_events", lambda: extract_signal_events(line))

    def test_only_the_first_part_of_a_text_is_compared(self) -> None:
        head = "Same start. " * 2_000
        self.assertGreaterEqual(len(head), MAX_COMPARED_CHARACTERS)
        one = match_key("a.py", "T", text=head[:MAX_COMPARED_CHARACTERS] + "one ending")
        two = match_key("a.py", "T", text=head[:MAX_COMPARED_CHARACTERS] + "another ending")
        self.assertEqual(one, two)
        self.assertNotEqual(one, match_key("a.py", "T", text=head[: MAX_COMPARED_CHARACTERS - 5] + "other"))

    def test_the_limit_compared_is_the_details_limit(self) -> None:
        self.assertEqual(MAX_COMPARED_CHARACTERS, FIELD_LIMITS["detail"])

    def test_closing_punctuation_is_still_left_out_of_a_word_and_a_lone_mark_kept(self) -> None:
        self.assertEqual(normalize_title("It broke!!!"), "it broke")
        self.assertEqual(normalize_title("x != 0"), "x != 0")
        self.assertEqual(normalize_title("..  ,"), ".. ,")
        self.assertEqual(normalize_title('say "hi".'), "say hi")


class CollectingALongReviewText(unittest.TestCase):
    def test_a_review_finding_with_a_long_word_of_punctuation_is_collected_quickly(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = ForemanStore(Path(tmp.name) / "f.db")
        self.addCleanup(store.close)
        store.initialize()
        project = store.save_project(Project(id="p1", name="P", repo_path=tmp.name, workflow_id="development"))
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        task = store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T",
                                    created_at="2026-11-01T00:00:00Z"))
        text = "The progress line:\n" + "." * LONG + "F"
        store.save_run(Run(
            id="rv", task_id=task.id, project_id="p1", role_id="code_reviewer", workflow_step="review",
            agent_backend="claude_code", status="completed", outcome="approve",
            record={"kind": "review_verdict", "fields": {"criteria": [], "findings": [
                {"severity": "S3", "finding": text}]}},
            created_at="2026-11-01T00:00:00Z", completed_at="2026-11-01T00:00:00Z"))
        store.save_run(Run(id="mr", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                           workflow_step="merge", agent_backend="builtin", status="completed",
                           outcome="success", created_at="2026-11-01T01:00:00Z"))
        store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id="p1",
                               event_type="engine.merge", timestamp="2026-11-01T01:00:00Z", payload={}))
        collector = ReviewFindings(store, RunRecords(store, NotificationDispatcher(store)))
        started = time.perf_counter()
        collected = collector.collect(project, task.task_key)
        took = time.perf_counter() - started
        self.assertEqual(len(collected.results), 1)
        self.assertLess(took, 1.0, f"collecting one finding took {took:.1f}s, holding the write lock")


if __name__ == "__main__":
    unittest.main()

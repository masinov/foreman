"""Each signal type at and past its limits.

Only a finding's fields have hard limits. A long ``message``, ``description``
or ``criteria`` is cut, with a note, so a signal that worked before still
works; a field of the wrong type is invalid, but ``criteria`` may be a list of
lines. The size check is on the decoded fields, and a raw line has only a
loose bound.
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from foreman.domain.findings import FIELD_LIMITS
from foreman.runner import signals
from foreman.runner.signals import (
    MAX_REASON_CHARACTERS,
    MAX_SIGNAL_CHARACTERS,
    extract_signal_events,
)

DETAIL = FIELD_LIMITS["detail"]


def parse(payload: dict | str, *, ascii_only: bool = False):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=ascii_only)
    _, events = extract_signal_events("FOREMAN_SIGNAL: " + text)
    (event,) = events
    return event


class MessagesAreCutNotRefused(unittest.TestCase):
    def test_a_blocker_blocks_at_and_past_its_limit(self) -> None:
        for length in (DETAIL - 1, DETAIL, DETAIL + 1, 10 * DETAIL):
            with self.subTest(length=length):
                event = parse({"type": "blocker", "message": "x" * length})
                self.assertEqual(event.event_type, "signal.blocker")
                self.assertLessEqual(len(event.payload["message"]), DETAIL)
                self.assertEqual(event.payload["message"].endswith("characters]"), length > DETAIL)

    def test_a_long_blocker_keeps_its_start_and_says_it_was_cut(self) -> None:
        event = parse({"type": "blocker", "message": "Cannot build:\n" + "log line\n" * 3_000})
        self.assertTrue(event.payload["message"].startswith("Cannot build:\nlog line"))
        self.assertTrue(event.payload["message"].endswith(f"[cut at {DETAIL} characters]"))

    def test_a_long_progress_message_is_cut(self) -> None:
        event = parse({"type": "progress", "message": "m" * (DETAIL + 1)})
        self.assertEqual(event.event_type, "signal.progress")
        self.assertIn("[cut at", event.payload["message"])


class TaskCreatedIsCutNotRefused(unittest.TestCase):
    BASE = {"type": "task_created", "title": "Split the store", "task_type": "refactor",
            "description": "Why.", "criteria": "- It is split."}

    def test_a_long_description_files_the_task_with_a_note(self) -> None:
        for length in (DETAIL, DETAIL + 1, 5 * DETAIL):
            with self.subTest(length=length):
                event = parse({**self.BASE, "description": "d" * length})
                self.assertEqual(event.event_type, "signal.task_created")
                self.assertLessEqual(len(event.payload["description"]), DETAIL)
                self.assertEqual("[cut at" in event.payload["description"], length > DETAIL)

    def test_a_long_criteria_text_files_the_task_with_a_note(self) -> None:
        event = parse({**self.BASE, "criteria": "- A criterion.\n" * 3_000})
        self.assertEqual(event.event_type, "signal.task_created")
        self.assertLessEqual(len(event.payload["criteria"]), DETAIL)
        self.assertNotIn("characters]", event.payload["criteria"])
        self.assertIn("[criteria cut at", event.payload["description"])

    def test_criteria_as_a_list_of_lines_is_joined(self) -> None:
        event = parse({**self.BASE, "criteria": ["It is split.", "Its tests pass."]})
        self.assertEqual(event.event_type, "signal.task_created")
        self.assertEqual(event.payload["criteria"], "It is split.\nIts tests pass.")

    def test_a_long_list_of_lines_is_cut_once_joined(self) -> None:
        event = parse({**self.BASE, "criteria": ["A criterion."] * 5_000})
        self.assertEqual(event.event_type, "signal.task_created")
        self.assertLessEqual(len(event.payload["criteria"]), DETAIL)

    def test_a_list_of_anything_but_text_is_invalid(self) -> None:
        for wrong in (["fine", 1], [["nested"]], [{"a": 1}], {"a": "b"}, 1, True):
            with self.subTest(wrong=wrong):
                self.assertEqual(parse({**self.BASE, "criteria": wrong}).event_type, "signal.invalid")

    def test_an_empty_list_of_lines_is_no_criteria(self) -> None:
        self.assertEqual(parse({**self.BASE, "criteria": []}).event_type, "signal.invalid")

    def test_other_fields_that_are_not_text_are_still_invalid(self) -> None:
        for field in ("title", "description", "task_type"):
            with self.subTest(field=field):
                self.assertEqual(parse({**self.BASE, field: ["x"]}).event_type, "signal.invalid")

    def test_a_long_title_is_cut(self) -> None:
        event = parse({**self.BASE, "title": "T" * 1_000})
        self.assertEqual(event.event_type, "signal.task_created")
        self.assertLessEqual(len(event.payload["title"]), FIELD_LIMITS["title"])


class AFindingsFieldsAreHardLimits(unittest.TestCase):
    BASE = {"type": "finding", "title": "T", "severity": "S3", "detail": "d", "evidence": "e", "path": "a.py"}

    def test_each_field_is_read_at_its_limit_and_invalid_past_it(self) -> None:
        for field in ("title", "detail", "evidence", "path"):
            limit = FIELD_LIMITS[field]
            with self.subTest(field=field, at="limit"):
                self.assertEqual(parse({**self.BASE, field: "x" * limit}).event_type, "signal.finding")
            with self.subTest(field=field, at="past"):
                event = parse({**self.BASE, field: "x" * (limit + 1)})
                self.assertEqual(event.event_type, "signal.invalid")
                self.assertIn(str(limit), event.payload["reason"])

    def test_a_finding_within_every_limit_is_read_however_json_escapes_its_text(self) -> None:
        payload = {"type": "finding", "title": "大小超出限制", "severity": "S3",
                   "detail": "大小超出限制。" * 2_800, "evidence": "已读。" * 1_000, "path": "路径/文件.py"}
        self.assertLessEqual(len(payload["detail"]), DETAIL)
        line = json.dumps(payload, ensure_ascii=True)
        self.assertGreater(len(line), 100_000)
        self.assertEqual(parse(line).event_type, "signal.finding")
        self.assertEqual(parse(line).payload["detail"], payload["detail"])

    def test_a_finding_of_every_field_at_its_limit_escaped_is_read(self) -> None:
        payload = {"type": "finding", "title": "标" * FIELD_LIMITS["title"], "severity": "S3",
                   "detail": "详" * FIELD_LIMITS["detail"], "evidence": "证" * FIELD_LIMITS["evidence"],
                   "path": "路" * FIELD_LIMITS["path"]}
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=True)), MAX_SIGNAL_CHARACTERS)
        self.assertEqual(parse(payload, ascii_only=True).event_type, "signal.finding")

    def test_a_field_that_is_not_text_is_invalid(self) -> None:
        for field in ("title", "detail", "evidence", "path", "severity"):
            with self.subTest(field=field):
                self.assertEqual(parse({**self.BASE, field: 5}).event_type, "signal.invalid")


class TheRawLineHasOnlyALooseBound(unittest.TestCase):
    def test_the_bound_is_far_above_what_a_findings_fields_allow_even_as_twelve_characters_each(self) -> None:
        total = sum(FIELD_LIMITS[name] for name in ("title", "path", "detail", "evidence"))
        self.assertGreaterEqual(MAX_SIGNAL_CHARACTERS, 12 * total)

    def test_a_line_past_the_bound_is_invalid_and_not_read(self) -> None:
        event = parse({"type": "progress", "message": "m", "x": "y" * MAX_SIGNAL_CHARACTERS})
        self.assertEqual(event.event_type, "signal.invalid")
        self.assertIn(str(MAX_SIGNAL_CHARACTERS), event.payload["reason"])

    def test_a_blocker_escaped_to_six_characters_each_is_read(self) -> None:
        event = parse({"type": "blocker", "message": "é" * (DETAIL // 2)}, ascii_only=True)
        self.assertEqual(event.event_type, "signal.blocker")


class WhatAFailedSignalKeeps(unittest.TestCase):
    def test_nothing_a_signal_holds_makes_the_parser_raise(self) -> None:
        with mock.patch.object(signals, "_read_signal", side_effect=RuntimeError("boom")):
            event = parse({"type": "progress", "message": "m"})
        self.assertEqual(event.event_type, "signal.invalid")
        self.assertIn("RuntimeError", event.payload["reason"])

    def test_the_recorded_reason_is_cut(self) -> None:
        event = signals._rejected("blocker", "r" * 5_000, None)
        self.assertEqual(len(event.payload["reason"]), MAX_REASON_CHARACTERS)
        invalid = signals._invalid_event("{" * 5_000, None, "r" * 5_000)
        self.assertEqual(len(invalid.payload["reason"]), MAX_REASON_CHARACTERS)
        self.assertEqual(len(invalid.payload["raw"]), signals.MAX_KEPT_CHARACTERS)


if __name__ == "__main__":
    unittest.main()

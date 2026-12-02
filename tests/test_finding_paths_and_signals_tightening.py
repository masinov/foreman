"""Regression checks for FOR-158: repo folder line-numbers, worktree root paths,
top-level signal type detection on oversized lines, and cut criteria notes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from foreman.domain.findings import INSIDE, OWN_FOLDER, OWN_FOLDER_KEY, classify_path, match_key
from foreman.domain.models import Project, Sprint
from foreman.mutations import Mutations
from foreman.repo.worktrees import worktree_root
from foreman.runner.signals import MAX_SIGNAL_CHARACTERS, extract_signal_events
from foreman.store import ForemanStore


def _read_signal(raw: str):
    _, events = extract_signal_events("FOREMAN_SIGNAL: " + raw)
    (event,) = events
    return event


class RepoFolderAndWorktreeRootPaths(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.db_path = str(self.tmp / "f.db")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.store.save_project(
            Project(
                id="p1",
                name="P",
                repo_path=str(self.repo),
                workflow_id="development",
                default_branch="main",
            )
        )
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.agent = Mutations(self.store, via="engine", actor="agent:developer", role="developer")

    def test_classify_path_collapses_repo_with_line_and_own_worktrees_root(self) -> None:
        abs_wt = str(worktree_root(self.project))
        for candidate in (
            f"{self.repo}/:12",
            f"{self.repo}/:L3",
            f"{abs_wt}",
            f"{abs_wt}/:12",
            f"{abs_wt}/P-1/:12",
        ):
            with self.subTest(candidate=candidate):
                self.assertEqual(
                    classify_path(candidate, repo=str(self.repo), worktree_root=abs_wt),
                    (None, OWN_FOLDER),
                )
        # External shared worktree root outside repo stays OUTSIDE.
        external = str(self.tmp / "shared-worktrees")
        self.assertEqual(
            classify_path(external, repo=str(self.repo), worktree_root=external),
            (None, "outside"),
        )
        self.assertEqual(
            classify_path(f"{external}/P-1/mod.py", repo=str(self.repo), worktree_root=external),
            ("mod.py", INSIDE),
        )

    def test_report_collapses_repo_line_and_relative_or_absolute_worktrees(self) -> None:
        rel_wt = str(worktree_root(self.project).relative_to(self.repo))
        abs_wt = str(worktree_root(self.project))
        expected_key = match_key(OWN_FOLDER_KEY, "Shared defect")
        first = self.agent.report_finding(
            self.project,
            title="Shared defect",
            severity="S3",
            detail="d",
            evidence="e",
            path=".",
            source="agent",
            reported_by="agent:developer",
        )
        for path in (
            f"{self.repo}/:12",
            rel_wt,
            f"./{rel_wt}",
            f"{rel_wt}/:12",
            abs_wt,
            f"{abs_wt}/:12",
            f"{rel_wt}/P-1/:12",
        ):
            with self.subTest(path=path):
                again = self.agent.report_finding(
                    self.project,
                    title="Shared defect",
                    severity="S3",
                    detail="d",
                    evidence="e",
                    path=path,
                    source="agent",
                    reported_by="agent:developer",
                )
                self.assertTrue(again.sighting)
                self.assertEqual(again.finding.id, first.finding.id)
                self.assertIsNone(again.finding.path)
                self.assertEqual(again.finding.match_key, expected_key)
                self.assertIn("the repository's own folder", again.finding.detail)


class OversizedSignalTopLevelType(unittest.TestCase):
    def test_nested_type_or_string_type_is_ignored(self) -> None:
        filler = "y" * (MAX_SIGNAL_CHARACTERS + 10)
        nested_first = json.dumps({"nested": {"type": "blocker"}, "big": filler})
        event = _read_signal(nested_first)
        self.assertEqual(event.event_type, "signal.invalid")
        self.assertNotIn("signal", event.payload)

        nested_last = json.dumps({"big": filler, "nested": {"type": "blocker"}})
        event2 = _read_signal(nested_last)
        self.assertEqual(event2.event_type, "signal.invalid")
        self.assertNotIn("signal", event2.payload)

        middle = json.dumps({"a": "ok", "type": "blocker", "big": filler})
        event3 = _read_signal(middle)
        self.assertEqual(event3.event_type, "signal.invalid")
        self.assertNotIn("signal", event3.payload)

    def test_top_level_first_or_last_type_is_still_recognized(self) -> None:
        filler = "y" * (MAX_SIGNAL_CHARACTERS + 10)
        first = json.dumps({"type": "blocker", "big": filler})
        self.assertEqual(_read_signal(first).event_type, "signal.blocker")

        last = json.dumps({"big": filler, "type": "blocker"})
        self.assertEqual(_read_signal(last).event_type, "signal.blocker")


class CutCriteriaDescriptionBound(unittest.TestCase):
    def test_long_description_and_long_criteria_keep_note_within_detail_limit(self) -> None:
        big = "d" * 25_000
        criteria = [f"- Criterion {n} holds." for n in range(3_000)]
        event = _read_signal(
            json.dumps(
                {
                    "type": "task_created",
                    "title": "T",
                    "description": big,
                    "criteria": criteria,
                }
            )
        )
        self.assertEqual(event.event_type, "signal.task_created")
        self.assertLessEqual(len(event.payload["description"]), 20_000)
        self.assertIn("[criteria cut at 20000 characters]", event.payload["description"])
        self.assertNotIn("[cut at", event.payload["criteria"])
        self.assertNotIn("[criteria cut at", event.payload["criteria"])

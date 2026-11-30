"""Long text, signal limits, reported paths and retried collections (FOR-155).

Reproductions from the independent review of FOR-150, each asserting the
correct behaviour. ``test_guard_*`` tests are behaviours checked and found right.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from foreman.cli import main
from foreman.domain.findings import FIELD_LIMITS, criteria_for  # noqa: F401
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.review_findings import ReviewFindings
from foreman.engine.verdict import criteria_items
from foreman.history.records import RunRecords
from foreman.mutations import Mutations
from foreman.mutations.base import MutationError
from foreman.notifications.delivery import NotificationDispatcher
from foreman.runner.signals import extract_signal_events
from foreman.store import ForemanStore

DETAIL = FIELD_LIMITS["detail"]


def parse(payload: dict, *, ascii_only: bool = False):
    _, events = extract_signal_events("FOREMAN_SIGNAL: " + json.dumps(payload, ensure_ascii=ascii_only))
    (event,) = events
    return event


class AStoreCase(unittest.TestCase):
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
            Project(id="p1", name="P", repo_path=str(self.repo), workflow_id="development"))
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.agent = Mutations(self.store, via="engine", actor="agent:developer", role="developer")

    def report(self, path, title="A defect"):
        return self.agent.report_finding(self.project, title=title, severity="S3", detail="d", evidence="e",
                                         path=path, source="agent", reported_by="agent:developer")


# ── signals ──────────────────────────────────────────────────────────────


class ABlockerIsNeverLostForItsLength(unittest.TestCase):
    """Only a finding's fields have hard limits: a long blocker is cut with a note
    and still blocks the task."""

    def test_a_long_blocker_is_cut_and_still_blocks(self) -> None:
        event = parse({"type": "blocker", "message": "Cannot build:\n" + "log line\n" * 30_000})
        self.assertEqual(event.event_type, "signal.blocker", event.payload.get("reason"))

    def test_a_long_blocker_in_another_script_escaped_by_json_still_blocks(self) -> None:
        event = parse({"type": "blocker", "message": "构建失败。" * 9_000}, ascii_only=True)
        self.assertEqual(event.event_type, "signal.blocker", event.payload.get("reason"))

    def test_guard_a_blocker_cut_in_emoji_is_whole_characters_and_says_so(self) -> None:
        event = parse({"type": "blocker", "message": "😀" * 30_000})
        message = event.payload["message"]
        self.assertEqual(event.event_type, "signal.blocker")
        self.assertLessEqual(len(message), DETAIL)
        self.assertTrue(message.endswith(f"[cut at {DETAIL} characters]"))
        message.encode("utf-8")


class AFindingWithinItsLimitsIsReadHoweverJsonEscapesIt(unittest.TestCase):
    """JSON writes a character outside the basic plane as twelve characters
    (a surrogate pair), so six times the field limits is not enough."""

    def test_a_finding_of_emoji_within_every_limit_escaped_by_json_is_read(self) -> None:
        payload = {"type": "finding", "title": "Emoji are cut", "severity": "S3",
                   "detail": "🙂" * DETAIL, "evidence": "📎" * 1_000}
        self.assertTrue(all(len(payload[f]) <= FIELD_LIMITS[f] for f in ("title", "detail", "evidence")))
        event = parse(payload, ascii_only=True)
        self.assertEqual(event.event_type, "signal.finding", event.payload.get("reason"))


class CutCriteriaAreWholeCriteria(unittest.TestCase):
    def test_a_cut_list_of_criteria_leaves_no_criterion_cut_in_two(self) -> None:
        sent = [f"Criterion number {n} holds for every request." for n in range(2_000)]
        event = parse({"type": "task_created", "title": "T", "description": "D", "criteria": sent})
        self.assertEqual(event.event_type, "signal.task_created")
        kept = criteria_items(event.payload["criteria"])
        fragments = [item for item in kept if item not in sent and "cut at" not in item.lower()[:12]]
        broken = [item for item in kept if item not in sent and not item.startswith("[")]
        self.assertEqual(broken, [], f"a criterion was cut in two: {broken[-1:]!r}; {len(fragments)} fragments")

    def test_guard_a_list_of_lines_or_of_anything_else(self) -> None:
        base = {"type": "task_created", "title": "T", "description": "D"}
        self.assertEqual(parse({**base, "criteria": ["a", "b"]}).payload["criteria"], "a\nb")
        for wrong in ([], [""], [["a"]], ["a", None], ["a", 1], [{"a": "b"}]):
            with self.subTest(wrong=wrong):
                self.assertEqual(parse({**base, "criteria": wrong}).event_type, "signal.invalid")


class ReadingAnUnclosedSignalIsQuick(unittest.TestCase):
    def test_a_signal_of_many_long_lines_that_never_closes_is_read_in_a_moment(self) -> None:
        """Older: the depth of braces is counted again for each line taken, before
        the line's size is checked."""

        text = "FOREMAN_SIGNAL: {" + ("\n" + "[" * 250_000) * 39
        started = time.perf_counter()
        extract_signal_events(text)
        took = time.perf_counter() - started
        self.assertLess(took, 1.0, f"reading took {took:.1f}s")


# ── paths ────────────────────────────────────────────────────────────────


class ALineNumberAloneIsNoPath(AStoreCase):
    def test_a_line_number_with_nothing_before_it_is_not_stored_as_a_path(self) -> None:
        for number, path in enumerate((":12", ":", "./:12", ":L3")):
            with self.subTest(path):
                self.assertIsNone(self.report(path, title=f"Defect {number}").finding.path)


class TheRepositoryFolderNeverMatchesAFile(AStoreCase):
    def test_a_report_of_the_folder_never_lands_on_a_file_named_like_the_old_key(self) -> None:
        self.report(".", title="Something broke")
        second = self.report("(outside)", title="Something broke")
        self.assertEqual(second.finding.path, "(outside)")
        self.assertFalse(second.sighting, "a real file was taken for the repository's own folder")


class AWorktreeFolderWrittenRelativeOrAbsolute(AStoreCase):
    def test_a_worktree_folder_itself_is_stored_the_same_relative_or_absolute(self) -> None:
        absolute = self.report(f"{self.repo}/.foreman/worktrees/P-1", title="One").finding.path
        relative = self.report(".foreman/worktrees/P-1", title="Two").finding.path
        self.assertEqual(relative, absolute)


# ── review text ──────────────────────────────────────────────────────────


class CollectingHoldsTheLockBriefly(AStoreCase):
    def test_a_very_long_review_finding_is_read_to_a_fixed_length_and_collected_in_a_moment(self) -> None:
        """Linear now, but the whole text is still read in the write transaction."""

        task = self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T",
                                         created_at="2026-11-01T00:00:00Z"))
        text = "A finding:\n" + "- \n" * 2_000_000
        self.store.save_run(Run(
            id="rv", task_id=task.id, project_id="p1", role_id="code_reviewer", workflow_step="review",
            agent_backend="claude_code", status="completed", outcome="approve",
            record={"kind": "review_verdict", "fields": {"criteria": [], "findings": [
                {"severity": "S3", "finding": text}]}},
            created_at="2026-11-01T00:00:00Z", completed_at="2026-11-01T00:00:00Z"))
        self.store.save_run(Run(id="mr", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at="2026-11-01T01:00:00Z"))
        self.store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp="2026-11-01T01:00:00Z", payload={}))
        collector = ReviewFindings(self.store, RunRecords(self.store, NotificationDispatcher(self.store)))
        started = time.perf_counter()
        collected = collector.collect(self.project, task.task_key)
        took = time.perf_counter() - started
        self.assertEqual(len(collected.results), 1)
        self.assertLess(took, 1.0, f"collecting took {took:.1f}s")


# ── retrying a collection after its task is deleted ──────────────────────


class RetryingAfterTheTaskIsDeleted(AStoreCase):
    def deleted_with_a_failed_row(self, project_id: str, sprint_id: str) -> str:
        task = self.store.save_task(Task(id=f"{project_id}-t", sprint_id=sprint_id, project_id=project_id,
                                         title="Merged then deleted", status="done",
                                         created_at="2026-11-01T00:00:00Z"))
        self.store.save_run(Run(id=f"{project_id}-mr", task_id=task.id, project_id=project_id,
                                role_id="_builtin:merge", workflow_step="merge", agent_backend="builtin",
                                status="completed", outcome="success", created_at="2026-11-01T01:00:00Z"))
        self.store.save_event(Event(id=f"{project_id}-me", run_id=f"{project_id}-mr", task_id=task.id,
                                    project_id=project_id, event_type="engine.merge",
                                    timestamp="2026-11-01T01:00:00Z", payload={}))
        self.store.mark_review_collection_failed(project_id, task.task_key, at="2026-11-01T02:00:00Z", error="x")
        self.store.delete_task(task.id)
        return task.task_key

    def cli(self, *argv: str):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def test_a_key_two_projects_have_rows_for_asks_which_project(self) -> None:
        self.store.save_project(Project(id="p2", name="P", repo_path=str(self.tmp / "o"), workflow_id="development"))
        self.store.save_sprint(Sprint(id="s2", project_id="p2", title="S", status="active"))
        key = self.deleted_with_a_failed_row("p1", "s1")
        self.assertEqual(self.deleted_with_a_failed_row("p2", "s2"), key)
        code, _, err = self.cli("finding", "collect", key)
        self.assertEqual(code, 1)
        self.assertIn("--project", err, f"the person is told only: {err.strip()!r}")

    def test_guard_it_is_collected_once_and_only_by_a_person(self) -> None:
        key = self.deleted_with_a_failed_row("p1", "s1")
        with self.assertRaises(MutationError):
            Mutations(self.store, via="engine", actor="agent:developer", role="developer") \
                .collect_review_findings(self.project, key, retry=True)
        self.assertEqual(self.cli("finding", "collect", key)[0], 0)
        code, _, err = self.cli("finding", "collect", key)
        self.assertEqual(code, 1)
        self.assertIn("already collected", err)


if __name__ == "__main__":
    unittest.main()

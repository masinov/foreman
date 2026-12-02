"""A signal's size judged by its fields, and the table of reported paths (FOR-155).

Signals are written in ASCII, in another script and in emoji, each as plain
JSON and escaped by JSON (``ensure_ascii``), at and past each field's limit
and past the memory bound.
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
from foreman.domain.findings import FIELD_LIMITS, OWN_FOLDER_KEY, match_key, outside_path_key, path_without_line
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.mutations import Mutations
from foreman.repo.worktrees import worktree_root
from foreman.runner.signals import MAX_SIGNAL_CHARACTERS, extract_signal_events
from foreman.store import ForemanStore

SCRIPTS = {"ascii": "x", "other script": "构", "emoji": "😀"}
DETAIL = FIELD_LIMITS["detail"]


def read(payload, *, escaped: bool):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=escaped)
    _, events = extract_signal_events("FOREMAN_SIGNAL: " + text)
    (event,) = events
    return event


def finding(char: str, **lengths: int) -> dict:
    base = {"title": 1, "severity": None, "detail": 1, "evidence": 1}
    base.update(lengths)
    return {"type": "finding", "severity": "S3",
            **{name: char * size for name, size in base.items() if size is not None}}


class AFindingIsJudgedByItsFields(unittest.TestCase):
    def test_a_finding_at_every_limit_is_read_in_any_script_however_json_writes_it(self) -> None:
        for script, char in SCRIPTS.items():
            for escaped in (False, True):
                with self.subTest(script=script, escaped=escaped):
                    event = read(finding(char, title=300, detail=DETAIL, evidence=DETAIL), escaped=escaped)
                    self.assertEqual(event.event_type, "signal.finding", event.payload.get("reason"))

    def test_a_finding_past_a_limit_is_invalid_naming_the_field(self) -> None:
        for script, char in SCRIPTS.items():
            for field, limit in (("title", 300), ("detail", DETAIL), ("evidence", DETAIL)):
                for escaped in (False, True):
                    with self.subTest(script=script, field=field, escaped=escaped):
                        event = read(finding(char, **{field: limit + 1}), escaped=escaped)
                        self.assertEqual(event.event_type, "signal.invalid")
                        self.assertIn(field, event.payload["reason"])


class ALongMessageIsCutAndRead(unittest.TestCase):
    def test_a_blocker_progress_or_task_in_any_script_is_cut_with_a_note(self) -> None:
        for script, char in SCRIPTS.items():
            for escaped in (False, True):
                big = char * (DETAIL + 5_000)
                cases = {
                    "signal.blocker": {"type": "blocker", "message": big},
                    "signal.progress": {"type": "progress", "message": big},
                    "signal.task_created": {"type": "task_created", "title": "T", "description": big,
                                            "criteria": big},
                }
                for expected, payload in cases.items():
                    with self.subTest(script=script, escaped=escaped, kind=expected):
                        event = read(payload, escaped=escaped)
                        self.assertEqual(event.event_type, expected, event.payload.get("reason"))


class PastTheMemoryBound(unittest.TestCase):
    def padded(self, kind: str, escaped: bool = False, type_last: bool = False) -> str:
        filler = "y" * (MAX_SIGNAL_CHARACTERS + 10)
        head = {"x": filler}
        body = json.dumps(head, ensure_ascii=escaped)[:-1]
        typed = f'"type": "{kind}"'
        return "{" + (body[1:] + ", " + typed if type_last else typed + ", " + body[1:]) + "}"

    def test_a_blocker_too_large_to_read_still_blocks_wherever_its_type_is(self) -> None:
        for type_last in (False, True):
            with self.subTest(type_last=type_last):
                event = read(self.padded("blocker", type_last=type_last), escaped=False)
                self.assertEqual(event.event_type, "signal.blocker")
                self.assertIn("a blocker too large to read", event.payload["message"])
                self.assertLess(len(event.payload["message"]), 500)

    def test_another_signal_too_large_is_invalid_with_its_type(self) -> None:
        for kind in ("progress", "finding", "task_created"):
            with self.subTest(kind=kind):
                event = read(self.padded(kind), escaped=False)
                self.assertEqual(event.event_type, "signal.invalid")
                self.assertEqual(event.payload["signal"], kind)
                self.assertLess(len(json.dumps(event.payload)), 3_000)

    def test_a_type_that_cannot_be_seen_is_invalid_and_kept_short(self) -> None:
        event = read("{" + '"x": "' + "y" * (MAX_SIGNAL_CHARACTERS + 10) + '"}', escaped=False)
        self.assertEqual(event.event_type, "signal.invalid")
        self.assertLess(len(json.dumps(event.payload)), 3_000)

    def test_a_signal_of_emoji_just_inside_the_bound_is_still_read(self) -> None:
        # 8 MB of characters a field cannot hold: read, and cut with a note.
        message = "😀" * (MAX_SIGNAL_CHARACTERS // 12 - 100)
        event = read({"type": "blocker", "message": message}, escaped=True)
        self.assertEqual(event.event_type, "signal.blocker")
        self.assertTrue(event.payload["message"].endswith(f"[cut at {DETAIL} characters]"))

    def test_the_lines_after_a_signal_past_the_bound_are_left_alone(self) -> None:
        text = "FOREMAN_SIGNAL: {\n" + "[" * (MAX_SIGNAL_CHARACTERS + 10) + "\nplain text after"
        cleaned, events = extract_signal_events(text)
        self.assertEqual(len(events), 1)
        self.assertEqual(cleaned, "plain text after")


class AnUnclosedSignalIsReadInLinearTime(unittest.TestCase):
    def took(self, lines: int, width: int) -> float:
        text = "FOREMAN_SIGNAL: {" + ("\n" + "[" * width) * lines
        started = time.perf_counter()
        _, events = extract_signal_events(text)
        took = time.perf_counter() - started
        self.assertEqual(events[0].event_type, "signal.invalid")
        return took

    def test_many_long_lines_take_time_that_grows_with_their_length(self) -> None:
        small, large = self.took(39, 20_000), self.took(39, 160_000)
        self.assertLess(large, 1.0, f"{large:.2f}s")
        self.assertLess(large, 40 * max(small, 0.005), f"{small:.3f}s for 1x, {large:.3f}s for 8x")

    def test_many_lines_with_strings_in_them_are_read_in_a_moment(self) -> None:
        text = "FOREMAN_SIGNAL: {" + ('\n"a": "' + "b" * 100_000 + '",') * 39
        started = time.perf_counter()
        extract_signal_events(text)
        self.assertLess(time.perf_counter() - started, 1.0)


class CutCriteria(unittest.TestCase):
    def task_event(self, lines: list[str], *, description: str = "D"):
        return read({"type": "task_created", "title": "T", "description": description, "criteria": lines}, escaped=False)

    def criteria(self, lines: list[str]) -> str:
        return self.task_event(lines).payload["criteria"]

    def test_the_note_goes_into_description_not_criteria(self) -> None:
        event = self.task_event([f"Criterion {n} holds." for n in range(3_000)])
        kept = event.payload["criteria"].splitlines()
        self.assertTrue(all(line.startswith("Criterion ") and line.endswith("holds.") for line in kept))
        self.assertNotIn("cut at", event.payload["criteria"])
        self.assertIn(f"[criteria cut at {DETAIL} characters]", event.payload["description"])

    def test_bulleted_criteria_do_not_get_a_fake_cut_bullet(self) -> None:
        event = self.task_event([f"- Criterion {n} holds." for n in range(3_000)])
        kept = event.payload["criteria"].splitlines()
        self.assertTrue(all(line.startswith("- Criterion ") and line.endswith("holds.") for line in kept))
        self.assertIn(f"[criteria cut at {DETAIL} characters]", event.payload["description"])

    def test_criteria_that_fit_are_not_touched(self) -> None:
        event = self.task_event(["a", "b"])
        self.assertEqual(event.payload["criteria"], "a\nb")
        self.assertEqual(event.payload["description"], "D")


class PathCase(unittest.TestCase):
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
        self.count = 0

    def report(self, path, title=None):
        self.count += 1
        return self.agent.report_finding(self.project, title=title or f"Defect {self.count}", severity="S3",
                                         detail="d", evidence="e", path=path, source="agent",
                                         reported_by="agent:developer")


class TheTableOfReportedPaths(PathCase):
    def test_what_each_path_is_stored_as(self) -> None:
        root = worktree_root(self.project).relative_to(self.repo)
        absolute_root = worktree_root(self.project)
        table = [
            # (written, stored path, detail names)
            (":12", None, None),
            (":", None, None),
            ("./:12", None, None),
            (":L3", None, None),
            ("#L3", None, None),
            (".", None, "the repository's own folder"),
            ("./", None, "the repository's own folder"),
            (".:12", None, "the repository's own folder"),
            ("a/..", None, "the repository's own folder"),
            (str(self.repo), None, "the repository's own folder"),
            (f"{root}/P-1", None, "the repository's own folder"),
            (f"{root}/P-1/", None, "the repository's own folder"),
            (f"./{root}/P-1", None, "the repository's own folder"),
            (f"{absolute_root}/P-1", None, "the repository's own folder"),
            (f"{absolute_root}/P-1/.", None, "the repository's own folder"),
            ("(outside)", "(outside)", None),
            ("pkg/a.py:12", "pkg/a.py:12", None),
            (f"{root}/P-1/pkg/a.py", "pkg/a.py", None),
            ("../x.py", None, "outside the repository"),
        ]
        for written, stored, names in table:
            with self.subTest(written=written):
                found = self.report(written).finding
                self.assertEqual(found.path, stored)
                if names:
                    self.assertIn(names, found.detail)
                    if names != "outside the repository":
                        self.assertNotIn("outside the repository", found.detail)
                else:
                    self.assertNotIn("Reported path", found.detail)

    def test_the_folder_has_a_key_no_file_has(self) -> None:
        self.assertTrue(OWN_FOLDER_KEY.startswith("//"))
        for path in (".", "./", ".:12", "a/..", f"{self.repo}"):
            with self.subTest(path):
                own = self.report(path, title="Same title").finding
                self.assertEqual(own.match_key, match_key(OWN_FOLDER_KEY, "Same title"))
        self.assertNotEqual(match_key(OWN_FOLDER_KEY, "t"), match_key(None, "t"))
        self.assertEqual(path_without_line(OWN_FOLDER_KEY), OWN_FOLDER_KEY)
        self.assertNotEqual(outside_path_key("//(the repository's own folder)"), OWN_FOLDER_KEY)

    def test_the_folder_a_file_named_like_the_old_key_and_no_path_are_three_findings(self) -> None:
        reports = [self.report(path, title="Something broke") for path in (".", "(outside)", None)]
        self.assertEqual([r.sighting for r in reports], [False, False, False])
        self.assertEqual(len({r.finding.id for r in reports}), 3)

    def test_the_same_folder_written_each_way_is_one_finding(self) -> None:
        root = worktree_root(self.project).relative_to(self.repo)
        first = self.report(".", title="Folder defect")
        for path in (str(self.repo), f"{root}/P-1", f"{worktree_root(self.project)}/P-1", "./."):
            with self.subTest(path):
                again = self.report(path, title="Folder defect")
                self.assertTrue(again.sighting)
                self.assertEqual(again.finding.id, first.finding.id)

    def test_a_line_number_alone_is_the_same_as_no_path(self) -> None:
        first = self.report(None, title="No path here")
        for path in (":12", ":", "./:12", ":L3"):
            with self.subTest(path):
                self.assertEqual(self.report(path, title="No path here").finding.id, first.finding.id)

    def test_a_path_through_a_worktree_is_relative_to_it_even_when_the_settings_do_not_validate(self) -> None:
        self.project.settings["max_step_visits"] = "many"
        self.assertEqual(self.report(".foreman/worktrees/P-1/pkg/mod.py").finding.path, "pkg/mod.py")
        folder = self.report(".foreman/worktrees/P-1")
        self.assertIsNone(folder.finding.path)
        self.assertIn("the repository's own folder", folder.finding.detail)
        self.assertEqual(self.report("pkg/mod.py", title="Other").finding.path, "pkg/mod.py")


class ReviewTextIsReadToAFixedLength(PathCase):
    def test_only_a_fixed_length_of_a_review_findings_text_is_read(self) -> None:
        from foreman.domain.findings import MAX_REVIEW_TEXT_CHARACTERS, review_items

        text = "Real finding\n" + "x" * (3 * MAX_REVIEW_TEXT_CHARACTERS)
        run = Run(id="rv", task_id="t", project_id="p1", role_id="code_reviewer", workflow_step="review",
                  agent_backend="claude_code", status="completed",
                  record={"kind": "review_verdict", "fields": {"findings": [{"severity": "S3", "finding": text}]}})
        ((_, read_text),) = review_items(run)
        self.assertEqual(len(read_text), MAX_REVIEW_TEXT_CHARACTERS)
        self.assertGreater(MAX_REVIEW_TEXT_CHARACTERS, FIELD_LIMITS["detail"])


class RetryingForADeletedTask(PathCase):
    def test_a_retry_for_a_deleted_task_says_its_reviews_went_with_it(self) -> None:
        task = self.store.save_task(Task(id="gone", sprint_id="s1", project_id="p1", title="Gone", status="done",
                                         created_at="2026-11-01T00:00:00Z"))
        self.store.save_run(Run(id="mr", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at="2026-11-01T01:00:00Z"))
        self.store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp="2026-11-01T01:00:00Z", payload={}))
        self.store.mark_review_collection_failed("p1", task.task_key, at="2026-11-01T02:00:00Z", error="x")
        self.store.delete_task(task.id)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["finding", "collect", task.task_key, "--db", self.db_path])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("reviews went with it", out.getvalue())
        self.assertNotIn("Collected 0", out.getvalue())


if __name__ == "__main__":
    unittest.main()

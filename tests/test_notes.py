"""Notes for whoever works next: the record, the signals, the settings and who may see one (ADR-0053 decision 7, FOR-281)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import re
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import prompt_scenarios as scenarios

from engine_support import OrchestratorTestCase
from foreman.cli import main
from foreman.definitions.roles import NOTE_SIGNAL_NOTE, NOTE_SIGNALS, signal_format_doc
from foreman.domain.models import Project, Run, Sprint, Task
from foreman.domain.notes import (
    DISCARDED,
    ENDED,
    KEPT,
    NOTE_TEXT_LIMIT,
    REPORTED,
    REPORTED_WRONG,
    Note,
    NoteError,
    check_about,
    clean_note_text,
    parse_ends_at,
    split_about,
)
from foreman.domain.resources import Resource
from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.domain.workers import Worker
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.engine.step_notes import notes_for_step
from foreman.mutations import MutationError, Mutations
from foreman.runner.signals import extract_signal_events
from foreman.services.notes import read_notes
from foreman.store import ForemanStore
from sign_in_support import TEST_LOGIN, signed_in_dashboard_app

from test_finding_signals import finding_payload

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


# ── the record ────────────────────────────────────────────────────────────


class NoteRecordTests(unittest.TestCase):
    def test_the_text_is_short_with_a_limit(self) -> None:
        self.assertEqual(clean_note_text("  When x, do y.  "), "When x, do y.")
        self.assertEqual(len(clean_note_text("x" * NOTE_TEXT_LIMIT)), NOTE_TEXT_LIMIT)
        with self.assertRaisesRegex(NoteError, "the limit is 500"):
            clean_note_text("x" * (NOTE_TEXT_LIMIT + 1))
        with self.assertRaisesRegex(NoteError, "visible"):
            clean_note_text(" ​ ")

    def test_what_it_is_about_is_a_closed_list(self) -> None:
        self.assertEqual(split_about("project"), ("project", None))
        self.assertEqual(split_about("resource:gpu"), ("resource", "gpu"))
        self.assertEqual(split_about("machine"), ("worker", None))
        with self.assertRaisesRegex(NoteError, "is not one"):
            split_about("moon")
        self.assertEqual(check_about("backend", "codex"), ("backend", "codex"))
        with self.assertRaisesRegex(NoteError, "names nothing else"):
            check_about("project", "x")
        with self.assertRaisesRegex(NoteError, "names which one"):
            check_about("worker", None)
        with self.assertRaisesRegex(NoteError, "is not one"):
            check_about("sprint", "s1")

    def test_a_date_ends_at_the_end_of_that_day_and_must_be_to_come(self) -> None:
        self.assertEqual(parse_ends_at("2026-12-31", NOW), "2027-01-01T00:00:00+00:00")
        self.assertIsNone(parse_ends_at("", NOW))
        with self.assertRaisesRegex(NoteError, "after now"):
            parse_ends_at("2026-12-01", NOW)
        with self.assertRaisesRegex(NoteError, "not a date"):
            parse_ends_at("soon", NOW)

    def test_the_settings_notes_off_and_reported_notes_shown_by_default(self) -> None:
        settings = ProjectSettings.from_raw({})
        self.assertEqual((settings.notes, settings.note_acceptance), (False, "reported"))
        on = ProjectSettings.from_raw({"notes": True, "note_acceptance": "kept"})
        self.assertEqual((on.notes, on.note_acceptance), (True, "kept"))
        with self.assertRaisesRegex(SettingsError, "note_acceptance"):
            ProjectSettings.from_raw({"note_acceptance": "all"})
        with self.assertRaisesRegex(SettingsError, "notes"):
            ProjectSettings.from_raw({"notes": "yes"})

    def test_the_signals_are_parsed_and_their_lists_checked(self) -> None:
        def parse(payload):
            (event,) = extract_signal_events("FOREMAN_SIGNAL: " + json.dumps(payload))[1]
            return event

        good = parse({"type": "note", "text": "When x, do y.", "about": "worker", "until": "2027-01-01"})
        self.assertEqual(good.event_type, "signal.note")
        for bad, words in (
            ({"type": "note", "text": "x", "about": "moon"}, "is not one"),
            ({"type": "note", "text": "x" * 501, "about": "project"}, "the limit is 500"),
            ({"type": "note", "text": "x", "about": "project", "until": "soon"}, "not a date"),
            ({"type": "note_wrong", "note": "FOR-N1"}, "reason"),
            ({"type": "finding", **finding_payload(note="x" * 501)}, "the limit is 500"),
        ):
            with self.subTest(words):
                event = parse(bad)
                self.assertEqual(event.event_type, "signal.invalid")
                self.assertIn(words, event.payload["reason"])
        self.assertEqual(parse({"type": "finding", **finding_payload(note="Until fixed, skip it.")}).payload["note"],
                         "Until fixed, skip it.")


class NoteStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = str(Path(self._temp.name) / "foreman.db")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = Project(id="p1", name="Foreman", repo_path=self._temp.name, workflow_id="development",
                               settings={"notes": True})
        self.other = Project(id="p2", name="Other", repo_path=self._temp.name, workflow_id="development",
                             settings={"notes": True})
        self.store.save_project(self.project)
        self.store.save_project(self.other)
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint 1", status="active"))
        self.person = Mutations(self.store, via="cli", actor="mario")
        self.store.save_worker(Worker(id="w1", name="lab-1"))
        self.count = 0

    def note(self, project: str = "p1", *, state: str = REPORTED, about: tuple[str, str | None] = ("project", None),
             kept_for: tuple[str, ...] = (), created: datetime | None = None, **fields) -> Note:
        self.count += 1
        when = (created or NOW - timedelta(hours=10 - self.count)).isoformat()
        by_run = state != KEPT or fields.pop("by_run", False)
        return self.store.save_note(Note(
            id=f"note-{self.count}", project_id=project, note_key="", text=f"When {self.count}, do it.",
            about_kind=about[0], about_id=about[1], state=state, created_at=when, updated_at=when,
            author_kind="run" if by_run else "person",
            run_id="run-x" if by_run else None, role_id="developer" if by_run else None,
            person=None if by_run else "mario",
            kept_by="mario" if state == KEPT else None, kept_at=when if state == KEPT else None,
            kept_for=kept_for, **fields,
        ))


class NoteStoreTests(NoteStoreCase):
    def test_the_database_refuses_what_the_closed_lists_do_not_hold(self) -> None:
        good = self.note()
        self.assertEqual(good.note_key, "FOR-N1")
        for name, fields in (
            ("state", {"state": "maybe"}),
            ("about", {"about": ("sprint", "s1")}),
            ("long text", {"text": "x" * 501}),
        ):
            with self.subTest(name):
                with self.assertRaises(Exception):
                    note = self.note(**{k: v for k, v in fields.items() if k != "text"})
                    if "text" in fields:
                        self.store.save_note(replace(note, id="note-long", note_key="", text=fields["text"]))
                self.store._connection.rollback() if self.store._connection.in_transaction else None

    def test_a_person_writes_a_note_kept_from_the_start(self) -> None:
        note = self.person.add_note(self.project, text="When the lab is down, use lab-2.",
                                    about_kind="worker", about_id="w1", until="2027-01-31", kept_for=["p2"])
        fresh = self.store.get_note(note.id)
        self.assertEqual((fresh.state, fresh.author_kind, fresh.person, fresh.kept_by), (KEPT, "person", "mario", "mario"))
        self.assertEqual(fresh.kept_for, ("p2",))
        self.assertEqual(fresh.reasons, ("date", "kept"))
        self.assertTrue(fresh.ends_at.startswith("2027-02-01"))
        with self.assertRaisesRegex(MutationError, "stays in it"):
            self.person.add_note(self.project, text="x", kept_for=["p2"])

    def test_no_one_but_a_person_writes_a_note_by_hand(self) -> None:
        for mutations in (
            Mutations(self.store, via="engine", actor="agent:developer", role="developer"),
            Mutations(self.store, via="engine", actor="engine"),
            Mutations(self.store, via="cli", actor="mario", role="manager"),
        ):
            with self.subTest(mutations.role), self.assertRaisesRegex(MutationError, "Only a person"):
                mutations.add_note(self.project, text="When x, do y.")
        self.assertEqual(self.store.list_notes("p1"), [])

    def test_no_code_path_writes_a_note_but_a_signal_or_a_person(self) -> None:
        writers = []
        for path in sorted((ROOT / "foreman").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"save_note\(|INSERT INTO notes|UPDATE notes|INSERT INTO note_projects", text):
                writers.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(writers, ["foreman/mutations/notes.py", "foreman/store/notes.py"])
        calls = re.findall(r"def (\w+)\(", (ROOT / "foreman/mutations/notes.py").read_text(encoding="utf-8"))
        public = [name for name in calls if not name.startswith("_")]
        self.assertEqual(public, ["add_note", "write_note_by_signal", "report_note_wrong"])


# ── the one function: which notes a step may be shown ────────────────────


class NotesForStepTests(NoteStoreCase):
    def shown(self, project: Project | None = None, **scope) -> list[str]:
        project = self.store.get_project((project or self.project).id)
        return [note.id for note in notes_for_step(self.store, project, now=NOW, **scope)]

    def test_another_project_does_not_see_a_reported_note_about_a_shared_machine(self) -> None:
        reported = self.note(about=("worker", "w1"))
        self.assertEqual(self.shown(worker_id="w1"), [reported.id])
        self.assertEqual(self.shown(self.other, worker_id="w1"), [])
        # Kept for p2 by a person, it reaches p2; a note kept for nobody else does not.
        kept = self.note(state=KEPT, about=("worker", "w1"), kept_for=("p2",))
        only_own = self.note(state=KEPT, about=("worker", "w1"))
        self.assertEqual(self.shown(self.other, worker_id="w1"), [kept.id])
        self.assertEqual(set(self.shown(worker_id="w1")), {reported.id, kept.id, only_own.id})
        # A note about the project never leaves it.
        self.note(state=KEPT)
        self.assertEqual(self.shown(self.other, worker_id="w1"), [kept.id])

    def test_note_acceptance_kept_hides_reported_notes(self) -> None:
        reported = self.note()
        kept = self.note(state=KEPT)
        self.assertEqual(self.shown(), [kept.id, reported.id])  # kept first
        self.store.save_project(replace(self.project, settings={"notes": True, "note_acceptance": "kept"}))
        self.assertEqual(self.shown(), [kept.id])

    def test_a_discarded_reported_wrong_or_ended_note_is_never_returned(self) -> None:
        standing = self.note(state=KEPT)
        for state in (DISCARDED, REPORTED_WRONG, ENDED):
            self.note(state=state)
            self.note(state=state, about=("backend", "codex"), kept_for=())
        self.note(ends_at=(NOW - timedelta(minutes=1)).isoformat())  # its date has passed
        dated = self.note(ends_at=(NOW + timedelta(days=1)).isoformat())
        # Tied to a finding: it stands while the finding is open, and ends once it is closed.
        finding = self.person.report_finding(self.project, title="Crash", severity="S2").finding
        tied = self.note(finding_id=finding.id)
        self.assertEqual(set(self.shown(backend="codex")), {standing.id, dated.id, tied.id})
        self.person.decline_finding(finding, "not a defect")
        self.assertEqual(set(self.shown(backend="codex")), {standing.id, dated.id})

    def test_what_the_step_concerns_chooses_the_subjects(self) -> None:
        gpu = Resource(id="res-gpu", name="gpu", place="project", project_id="p1")
        self.store.save_resource(gpu)
        about_gpu = self.note(about=("resource", "res-gpu"))
        about_codex = self.note(about=("backend", "codex"))
        about_project = self.note()
        self.assertEqual(self.shown(), [about_project.id])
        self.assertEqual(set(self.shown(backend="codex", resource_ids=["res-gpu"])),
                         {about_gpu.id, about_codex.id, about_project.id})
        self.assertEqual(self.shown(backend="codex", limit=1), [about_project.id])  # the newest

    def test_with_notes_off_a_step_is_shown_none(self) -> None:
        self.note(state=KEPT)
        self.store.save_project(replace(self.project, settings={}))
        self.assertEqual(self.shown(), [])


# ── the signals ───────────────────────────────────────────────────────────


class NoteSignalTests(OrchestratorTestCase):
    def setUp(self) -> None:
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project, _, self.task = self.seed_project(self.store, repo_path=self.repo_path)
        self.set_settings(notes=True)
        self.git(self.repo_path, "branch", "feat/task-1")
        self.task.branch_name = "feat/task-1"
        self.store.save_task(self.task)
        self.orchestrator = ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows)
        self.task = self.store.get_task(self.task.id)
        self.run = self.orchestrator.records.create_running_run(
            self.task, role_id="developer", workflow_step="develop", agent_backend="claude_code"
        )

    def set_settings(self, **changes: object) -> None:
        settings = dict(self.project.settings)
        for key, value in changes.items():
            if value is None:
                settings.pop(key, None)
            else:
                settings[key] = value
        self.project = replace(self.project, settings=settings)
        self.store.save_project(self.project)

    def send(self, kind: str, payload: dict, *, run: Run | None = None, role_id: str = "developer") -> None:
        self.orchestrator.signals.persist_agent_event(
            run or self.run, self.task, self.project, role_id, AgentEventRecord(f"signal.{kind}", payload=payload)
        )

    def events(self, event_type: str) -> list:
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == event_type]

    def test_a_note_signal_writes_a_reported_note_with_its_run_and_role(self) -> None:
        self.send("note", {"text": "When the suite hangs, run it with -n 4.", "about": "backend"})
        self.send("note", {"text": "When the suite hangs, run it with -n 4.", "about": "backend"})  # sent again
        (note,) = self.store.list_notes(self.project.id)
        self.assertEqual((note.state, note.author_kind, note.run_id, note.role_id, note.task_key),
                         (REPORTED, "run", self.run.id, "developer", self.task.task_key))
        self.assertEqual((note.about_kind, note.about_id), ("backend", "claude_code"))
        (written,) = self.events("engine.note_written")
        self.assertEqual(written.payload["note_key"], note.note_key)

    def test_what_an_agent_names_is_resolved_or_refused(self) -> None:
        self.store.save_worker(Worker(id="w1", name="lab-1"))
        self.store.save_resource(Resource(id="res-gpu", name="gpu", place="project", project_id=self.project.id))
        self.send("note", {"text": "When the GPU is warm, wait.", "about": "resource:GPU", "until": "2099-01-01"})
        self.send("note", {"text": "When lab-1 reboots, wait.", "about": "worker:lab-1"})
        about = sorted((n.about_kind, n.about_id) for n in self.store.list_notes(self.project.id))
        self.assertEqual(about, [("resource", "res-gpu"), ("worker", "w1")])
        self.send("note", {"text": "When x, do y.", "about": "worker"})  # this step runs on no worker
        self.send("note", {"text": "When x, do y.", "about": "resource:tape"})
        self.send("note", {"text": "When x, do y.", "about": "project", "until": "2020-01-01"})
        reasons = [e.payload["reason"] for e in self.events("signal.rejected")]
        self.assertEqual(len(reasons), 3)
        self.assertIn("runs on no worker", reasons[0])
        self.assertIn("no resource named tape", reasons[1])
        self.assertIn("after now", reasons[2])
        self.assertEqual(len(self.store.list_notes(self.project.id)), 2)

    def test_a_finding_may_carry_a_note_tied_to_it(self) -> None:
        self.send("finding", finding_payload(note="Until this is fixed, skip the retention tests."))
        (finding,) = self.store.list_findings(self.project.id)
        (note,) = self.store.list_notes(self.project.id)
        self.assertEqual((note.finding_id, note.about_kind, note.state), (finding.id, "project", REPORTED))
        self.assertEqual(note.reasons, ("finding",))
        # The same signal again (a retried step) writes nothing new.
        self.send("finding", finding_payload(note="Until this is fixed, skip the retention tests."))
        self.assertEqual(len(self.store.list_notes(self.project.id)), 1)
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)

    def test_note_wrong_hides_the_note_and_lists_it_for_a_person(self) -> None:
        self.send("note", {"text": "When x, do y.", "about": "project"})
        (note,) = self.store.list_notes(self.project.id)
        self.assertEqual([n.id for n in notes_for_step(self.store, self.project)], [note.id])
        later = self.orchestrator.records.create_running_run(
            self.task, role_id="developer", workflow_step="develop", agent_backend="claude_code"
        )
        self.send("note_wrong", {"note": note.note_key, "reason": "y breaks the build."}, run=later)
        fresh = self.store.get_note(note.id)
        self.assertEqual((fresh.state, fresh.wrong_reason, fresh.wrong_run_id), (REPORTED_WRONG, "y breaks the build.", later.id))
        self.assertEqual(notes_for_step(self.store, self.project), [])
        listing = read_notes(self.store, self.project)
        self.assertEqual(listing["waiting_for_a_person"], 1)
        self.assertTrue(listing["notes"][0]["waiting_for_a_person"])
        self.assertEqual(listing["notes"][0]["reported_wrong"]["reason"], "y breaks the build.")
        (event,) = self.events("engine.note_reported_wrong")
        self.assertEqual(event.payload["note_key"], note.note_key)
        # An unknown note is refused, and recorded.
        self.send("note_wrong", {"note": "FOR-N99", "reason": "r"})
        self.assertIn("Unknown note", self.events("signal.rejected")[-1].payload["reason"])

    def test_with_notes_off_each_signal_is_refused_and_nothing_is_written(self) -> None:
        self.send("note", {"text": "When x, do y.", "about": "project"})
        (note,) = self.store.list_notes(self.project.id)
        for off in (None, False):
            with self.subTest(notes=off):
                self.set_settings(notes=off)
                before = len(self.events("signal.invalid"))
                self.send("note", {"text": "When z, do w.", "about": "project"})
                self.send("finding", finding_payload(note="Until fixed, skip it."))
                self.send("note_wrong", {"note": note.note_key, "reason": "wrong"})
                invalid = self.events("signal.invalid")[before:]
                self.assertEqual([e.payload["signal"] for e in invalid], ["note", "finding", "note_wrong"])
                self.assertTrue(all("notes are off" in e.payload["reason"] for e in invalid))
                self.assertEqual([n.id for n in self.store.list_notes(self.project.id)], [note.id])
                self.assertEqual(self.store.get_note(note.id).state, REPORTED)
                self.assertEqual(self.store.list_findings(self.project.id), [])
        # A finding without a note is recorded as before.
        self.send("finding", finding_payload())
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)

    def test_a_role_that_may_not_send_note_is_refused(self) -> None:
        self.orchestrator.signals.roles = {
            **self.roles, "developer": replace(self.roles["developer"], signals=("progress", "finding")),
        }
        self.send("note", {"text": "When x, do y.", "about": "project"})
        self.send("finding", finding_payload(note="Until fixed, skip it."))
        reasons = [e.payload["reason"] for e in self.events("signal.rejected")]
        self.assertIn("may not emit note", reasons[0])
        self.assertIn("may not emit note", reasons[1])
        self.assertEqual(self.store.list_notes(self.project.id), [])
        self.assertEqual(self.store.list_findings(self.project.id), [])

    def test_notes_count_against_the_filing_limit(self) -> None:
        self.set_settings(max_filings_per_task=3)
        self.send("finding", finding_payload(title="One"))
        self.send("note", {"text": "When a, do b.", "about": "project"})
        self.send("task_created", {"title": "Follow up", "task_type": "fix", "description": "d", "criteria": "c"})
        self.assertEqual(self.store.agent_filings_count(self.project.id, self.task.task_key), 3)
        # At the limit: a note, a finding's note and a finding are each refused.
        self.send("note", {"text": "When c, do d.", "about": "project"})
        self.send("finding", finding_payload(title="Two"))
        refused = self.events("signal.rejected")
        self.assertEqual(len(refused), 2)
        self.assertIn("max_filings_per_task = 3", refused[0].payload["reason"])
        self.assertIn("this note was not filed", refused[0].payload["reason"])
        self.assertEqual(len(self.store.list_notes(self.project.id)), 1)
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)

    def test_at_one_below_the_limit_a_findings_note_is_refused_after_its_finding(self) -> None:
        self.set_settings(max_filings_per_task=1)
        self.send("finding", finding_payload(note="Until fixed, skip it."))
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)
        self.assertEqual(self.store.list_notes(self.project.id), [])
        (refused,) = self.events("signal.rejected")
        self.assertIn("this note was not filed", refused.payload["reason"])


# ── the prompt ────────────────────────────────────────────────────────────


class NotePromptTests(OrchestratorTestCase):
    def setUp(self) -> None:
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project, _, self.task = self.seed_project(self.store, repo_path=self.repo_path)
        self.orchestrator = ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows)

    def prompt(self, role_id: str, notes: object, role=None) -> str:
        settings = dict(self.project.settings)
        if notes is None:
            settings.pop("notes", None)
        else:
            settings["notes"] = notes
        project = replace(self.project, settings=settings)
        self.store.save_project(project)
        task = self.store.get_task(self.task.id)
        return self.orchestrator.prompts.build(role or self.roles[role_id], project, task, None)

    def test_with_notes_off_an_agents_prompt_is_unchanged_character_for_character(self) -> None:
        for role_id in ("developer", "planner", "code_reviewer"):
            with self.subTest(role_id):
                role = self.roles[role_id]
                # The role as it was before notes: no note signal among its signals.
                before = replace(role, signals=tuple(s for s in role.signals if s not in NOTE_SIGNALS))
                unset = self.prompt(role_id, None)
                self.assertEqual(unset, self.prompt(role_id, None, role=before))
                self.assertEqual(unset, self.prompt(role_id, False))
                self.assertNotIn('"type": "note"', unset)
                self.assertNotIn(NOTE_SIGNAL_NOTE, unset)
        # The signals' text with notes off is the text before notes, for every signal list.
        for signals in (("progress",), ("progress", "blocker", "finding"), tuple(NOTE_SIGNALS)):
            self.assertEqual(
                signal_format_doc((*signals, "note", "note_wrong")),
                signal_format_doc(tuple(s for s in signals if s not in NOTE_SIGNALS)),
            )

    def test_with_notes_on_a_role_that_may_write_one_is_told_what_a_note_is(self) -> None:
        developer = self.prompt("developer", True)
        self.assertIn('"type": "note"', developer)
        self.assertIn('"type": "note_wrong"', developer)
        self.assertIn(NOTE_SIGNAL_NOTE, developer)
        for words in ("goes in the repository", "a defect is a finding", "knowledge about the product is not a note"):
            self.assertIn(words, " ".join(NOTE_SIGNAL_NOTE.split()))
        # A role whose signals do not name note is told nothing of notes.
        reviewer = self.prompt("code_reviewer", True)
        self.assertNotIn(NOTE_SIGNAL_NOTE, reviewer)
        self.assertEqual(reviewer, self.prompt("code_reviewer", False))


@pytest.mark.parametrize("notes", [None, False], ids=["unset", "false"])
@pytest.mark.parametrize("scenario", scenarios.SCENARIOS, ids=lambda s: s.name)
def test_with_notes_off_the_prompt_is_the_text_kept_from_before_notes(scenario, notes, tmp_path: Path) -> None:
    """The stored prompts (``tests/data/prompts_before/``, written before notes) are what notes off renders."""

    given = scenarios.inputs(scenario, tmp_path / "repo")
    settings = dict(given["project"].settings)
    if notes is not None:
        settings["notes"] = notes
    project = replace(given["project"], settings=settings)
    args = (given["role"], project, given["task"], given["carried"])
    kwargs = {"context_projection": given["projection"], "freezes": given["freezes"]}
    assert given["prompts"].build(*args, **kwargs) == scenarios.before_text(scenario)
    on = replace(project, settings={**settings, "notes": True})
    told = given["prompts"].build(given["role"], on, *args[2:], **kwargs)
    if "note" in given["role"].signals:
        assert NOTE_SIGNAL_NOTE in told
    else:
        assert told == scenarios.before_text(scenario)


# ── a person: the command line and the API ──────────────────────────────


class NoteCliTests(NoteStoreCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def test_add_list_and_show(self) -> None:
        code, out, err = self.run_cli("note", "add", "p1", "--text", "When lab-1 is down, use lab-2.",
                                      "--about", "worker:lab-1", "--for", "p2", "--until", "2099-01-01")
        self.assertEqual(code, 0, err)
        self.assertIn("Wrote FOR-N1, kept from the start.", out)
        self.assertIn("About: worker lab-1", out)
        self.assertIn("Kept for: p2", out)
        code, out, err = self.run_cli("note", "add", "p1", "--text", "When x, do y.", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)["note"]
        self.assertEqual((payload["state"], payload["reasons"], payload["about"]["kind"]), (KEPT, ["kept"], "project"))
        code, out, _ = self.run_cli("note", "list", "p1")
        self.assertEqual(code, 0)
        self.assertIn("FOR-N1 | kept | about worker lab-1", out)
        self.assertIn("FOR-N2 | kept | about the project", out)
        code, out, _ = self.run_cli("note", "list", "p1", "--about", "worker", "--json")
        self.assertEqual([n["note_key"] for n in json.loads(out)["notes"]], ["FOR-N1"])
        code, out, _ = self.run_cli("note", "show", "FOR-N1", "--project", "p1")
        self.assertEqual(code, 0)
        self.assertIn("When lab-1 is down, use lab-2.", out)
        self.assertIn("Ends: 2099-01-02", out)

    def test_refusals_say_why(self) -> None:
        for argv, words in (
            (("note", "add", "p1", "--text", "x" * 501), "the limit is 500"),
            (("note", "add", "p1", "--text", "x", "--about", "worker:nobody"), "no worker named nobody"),
            (("note", "add", "p1", "--text", "x", "--about", "moon"), "is not one"),
            (("note", "add", "p1", "--text", "x", "--until", "2001-01-01"), "after now"),
            (("note", "list", "p1", "--state", "maybe"), "Unknown note state"),
            (("note", "show", "FOR-N9"), "Note not found"),
        ):
            with self.subTest(argv[-1]):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn(words, err)
        self.assertEqual(self.store.list_notes("p1"), [])


class NoteApiTests(NoteStoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = signed_in_dashboard_app(self.db_path)

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def go():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, "/api/v1" + path, **kwargs)

        return asyncio.run(go())

    def test_each_operation(self) -> None:
        response = self.call("POST", "/projects/p1/notes", json={
            "text": "When the GPU is busy, wait.", "about": "backend:codex", "kept_for": ["p2"],
            "requested_by": "someone-else"})
        self.assertEqual(response.status_code, 201, response.text)
        note = response.json()["note"]
        self.assertEqual((note["note_key"], note["state"], note["kept_by"]), ("FOR-N1", KEPT, TEST_LOGIN))
        self.assertEqual(note["written_by"]["person"], TEST_LOGIN)
        self.assertEqual(note["kept_for"], ["p2"])
        listing = self.call("GET", "/projects/p1/notes?state=kept").json()
        self.assertEqual([n["note_key"] for n in listing["notes"]], ["FOR-N1"])
        self.assertEqual(self.call("GET", "/projects/p1/notes/FOR-N1").json()["text"], "When the GPU is busy, wait.")
        self.assertEqual(self.call("GET", "/projects/p2/notes/FOR-N1").status_code, 404)
        self.assertEqual(self.call("GET", "/projects/p1/notes?state=maybe").status_code, 400)
        self.assertEqual(self.call("POST", "/projects/p1/notes", json={"text": ""}).status_code, 400)
        self.assertEqual(self.call("POST", "/projects/p1/notes", json={"text": "x", "about": "backend:gpt"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()

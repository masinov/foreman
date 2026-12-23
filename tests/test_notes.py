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
from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE
from foreman.cli import main
from foreman.definitions.question import ASKED_EVENT, QUESTION_KIND, QUESTION_BLOCKED_REASON
from foreman.definitions.roles import NOTE_SIGNAL_NOTE, NOTE_SIGNALS, signal_format_doc
from foreman.domain.blocks import Block
from foreman.domain.models import Event, Project, Run, Sprint, Task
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
from foreman.mutations import MutationError, Mutations, NotAllowed, people
from foreman.runner.signals import extract_signal_events
from foreman.services.notes import NoteService, read_note, read_notes
from foreman.store import ForemanStore
from sign_in_support import TEST_LOGIN, add_signed_in_person, signed_in_dashboard_app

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
        self.db_path = self.new_database()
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
            if re.search(
                r"save_note\(|save_note_decision\(|INSERT INTO notes|UPDATE notes|"
                r"INSERT INTO note_projects|INSERT INTO note_decisions",
                text,
            ):
                writers.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(
            writers,
            [
                "foreman/mutations/notes.py",
                "foreman/store/notes.py",
                "foreman/store/postgres_migrations.py",
            ],
        )
        calls = re.findall(r"def (\w+)\(", (ROOT / "foreman/mutations/notes.py").read_text(encoding="utf-8"))
        public = [name for name in calls if not name.startswith("_")]
        self.assertEqual(
            public,
            [
                "add_note",
                "keep_note",
                "discard_note",
                "fix_note",
                "end_notes_for_closed_task",
                "write_note_by_signal",
                "report_note_wrong",
            ],
        )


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

    def test_a_note_an_agent_wrote_names_its_task_by_id_while_the_task_is_there(self) -> None:
        self.store.save_task(Task(id="t-9", sprint_id="s1", project_id="p1", title="T", task_key="FOR-9"))
        self.note(task_key="FOR-9")
        self.note(task_key="FOR-404")
        notes = self.call("GET", "/projects/p1/notes").json()["notes"]
        self.assertEqual(
            {n["written_by"]["task_key"]: n["written_by"]["task_id"] for n in notes},
            {"FOR-9": "t-9", "FOR-404": None},
        )

    def test_a_note_about_a_workers_resource_names_the_worker(self) -> None:
        self.store.save_resource(Resource(id="r-gpu", name="gpu", place="worker", worker_id="w1"))
        self.note(about=("resource", "r-gpu"))
        self.note(about=("worker", "w1"))
        self.note(about=("resource", "gone"))
        about = {n["about"]["id"]: n["about"] for n in self.call("GET", "/projects/p1/notes").json()["notes"]}
        self.assertEqual((about["r-gpu"]["name"], about["r-gpu"]["worker_name"]), ("gpu", "lab-1"))
        self.assertEqual((about["w1"]["name"], about["w1"]["worker_name"]), ("lab-1", None))
        self.assertEqual((about["gone"]["name"], about["gone"]["worker_name"]), (None, None))

    def test_notes_that_wait_for_a_person_count_in_needs_you_and_the_backlog(self) -> None:
        def counts() -> tuple[int, int, int]:
            entry = next(p for p in self.call("GET", "/workspace").json()["projects"] if p["id"] == "p1")
            return entry["notes_to_decide"], entry["backlog_needs_you"], entry["needs_you"]

        self.note(state=KEPT)
        self.note(state=DISCARDED)
        # A date that has passed ends a note nobody decided: it waits for nobody.
        self.note(ends_at="2020-01-01T00:00:00+00:00")
        self.assertEqual(counts(), (0, 0, 0))
        self.assertEqual(self.call("GET", "/needs-you").json()["items"], [])

        self.note()
        self.note(state=REPORTED_WRONG, wrong_reason="No.", wrong_at="2099-01-01T00:00:00+00:00")
        self.note("p2")
        # One line of Needs you for the project, two notes to decide on the backlog's page.
        self.assertEqual(counts(), (2, 2, 1))
        items = {i["project_id"]: i for i in self.call("GET", "/needs-you").json()["items"]}
        self.assertEqual({pid: (i["kind"], i["count"]) for pid, i in items.items()},
                         {"p1": ("decide_notes", 2), "p2": ("decide_notes", 1)})
        self.assertEqual(items["p1"]["since"], "2099-01-01T00:00:00Z")
        mine = self.call("GET", "/projects/p1/needs-you").json()["items"]
        self.assertEqual([(i["project_id"], i["count"]) for i in mine], [("p1", 2)])

        # Each decision takes one away, and the last the line.
        for note in self.call("GET", "/projects/p1/notes?to_decide=true").json()["notes"]:
            self.assertEqual(self.call("POST", f"/projects/p1/notes/{note['id']}/keep", json={}).status_code, 200)
        self.assertEqual(counts(), (0, 0, 0))

    def test_the_list_says_whether_the_reader_may_decide(self) -> None:
        self.assertTrue(self.call("GET", "/projects/p1/notes").json()["can_decide"])
        member, outsider = _add_person(self.store, "ana"), _add_person(self.store, "bo")
        self.person.add_member(self.project, "ana", role="member")
        service = NoteService(self.store)
        for person, may in ((member, True), (outsider, False), (None, True)):
            service.person = person
            self.assertEqual(service.list_notes("p1")["can_decide"], may)

    def test_each_operation(self) -> None:
        response = self.call("POST", "/projects/p1/notes", json={
            "text": "When the GPU is busy, wait.", "about": "backend:codex", "kept_for": ["p2"],
            "requested_by": "someone-else"})
        self.assertEqual(response.status_code, 201, response.text)
        note = response.json()["note"]
        self.assertEqual((note["note_key"], note["state"], note["kept_by"]), ("FOR-N1", KEPT, TEST_LOGIN))
        self.assertEqual(note["written_by"]["person"], TEST_LOGIN)
        self.assertIsNone(note["written_by"]["task_id"])
        self.assertEqual(note["kept_for"], ["p2"])
        listing = self.call("GET", "/projects/p1/notes?state=kept").json()
        self.assertEqual([n["note_key"] for n in listing["notes"]], ["FOR-N1"])
        self.assertEqual(self.call("GET", "/projects/p1/notes/FOR-N1").json()["text"], "When the GPU is busy, wait.")
        self.assertEqual(self.call("GET", "/projects/p2/notes/FOR-N1").status_code, 404)
        self.assertEqual(self.call("GET", "/projects/p1/notes?state=maybe").status_code, 400)
        self.assertEqual(self.call("POST", "/projects/p1/notes", json={"text": ""}).status_code, 400)
        self.assertEqual(self.call("POST", "/projects/p1/notes", json={"text": "x", "about": "backend:gpt"}).status_code, 400)


# ── a person decides notes (FOR-282) ─────────────────────────────────────


def _add_person(store: ForemanStore, login: str, *, administrator: bool = False):
    issued = people.add_person(
        store, login=login, name=login.title(), administrator=administrator, actor="tests"
    )
    people.set_password_with_link(store, issued.secret, "a long test password")
    return store.get_person_by_login(login)


def _seed_question(store: ForemanStore, project_id: str, sprint_id: str, *, task_id: str = "t-q", task_key: str = "FOR-50") -> Task:
    task = Task(
        id=task_id,
        sprint_id=sprint_id,
        project_id=project_id,
        title="Ask about environment",
        task_key=task_key,
        status="blocked",
        workflow_current_step="develop",
        blocked_reason=QUESTION_BLOCKED_REASON,
        block=Block(kind="question", step="develop"),
    )
    store.save_task(task)
    run = Run(
        id=f"run-ask-{task_id}",
        task_id=task.id,
        project_id=project_id,
        role_id="developer",
        workflow_step="develop",
        agent_backend="claude_code",
        status="completed",
        outcome="ask",
        record={
            "kind": QUESTION_KIND,
            "fields": {
                "question": "Which Postgres version should tests use on lab-1?",
                "options": ["Use Postgres 16 on lab-1.", "Use the default container."],
                "recommendation": {"option": 1, "why": "Matches CI."},
            },
        },
        created_at=NOW.isoformat(),
    )
    store.save_run(run)
    store.save_event(
        Event(
            id=f"evt-ask-{task_id}",
            run_id=run.id,
            task_id=task.id,
            project_id=project_id,
            event_type=ASKED_EVENT,
            role_id="developer",
            timestamp=NOW.isoformat(),
            payload={"step": "develop"},
        )
    )
    return store.get_task(task.id)


class NoteDecisionTests(NoteStoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.third = Project(
            id="p3", name="Third", repo_path=self._temp.name, workflow_id="development",
            settings={"notes": True},
        )
        self.store.save_project(self.third)
        self.admin = _add_person(self.store, "admin", administrator=True)
        self.alice = _add_person(self.store, "alice")
        self.bob = _add_person(self.store, "bob")
        self.outsider = _add_person(self.store, "outsider")
        admin_m = Mutations(self.store, via="tests", person=self.admin, actor=f"person:{self.admin.id}")
        admin_m.add_member(self.project, "alice", role="member")
        admin_m.add_member(self.project, "bob", role="owner")
        admin_m.add_member(self.other, "alice", role="member")

    def as_person(self, person, *, now=None) -> Mutations:
        return Mutations(
            self.store,
            via="cli",
            actor=f"person:{person.id}",
            person=person,
            now=now or (lambda: NOW),
        )

    def test_keep_discard_and_fix_authority_and_refusals(self) -> None:
        n_keep = self.note(about=("worker", "w1"))
        n_discard = self.note()
        n_fix = self.note()

        # Outsider is refused on keep, discard and fix.
        outsider_m = self.as_person(self.outsider)
        with self.assertRaises(NotAllowed):
            outsider_m.keep_note(n_keep)
        with self.assertRaises(NotAllowed):
            outsider_m.discard_note(n_discard, "not needed")
        with self.assertRaises(NotAllowed):
            outsider_m.fix_note(n_fix)

        # Non-persons (agent, engine, policy, manager, manager proposal) are refused.
        for bad in (
            Mutations(self.store, via="engine", actor="agent:developer", role="developer"),
            Mutations(self.store, via="engine", actor="engine"),
            Mutations(self.store, via="policy", actor="policy"),
            Mutations(self.store, via="cli", actor="alice", role="manager"),
            Mutations(self.store, via="dashboard", actor=f"person:{self.alice.id}", person=self.alice, proposal_id="prop-1"),
        ):
            with self.subTest(bad.role, via=bad.via, proposal=bad.proposal_id):
                with self.assertRaisesRegex(MutationError, "only a person|Only a person|proposal"):
                    bad.keep_note(n_keep)
                with self.assertRaisesRegex(MutationError, "only a person|Only a person|proposal"):
                    bad.discard_note(n_discard, "no")
                with self.assertRaisesRegex(MutationError, "only a person|Only a person|proposal"):
                    bad.fix_note(n_fix)

        # Member of p1 and p2 can keep for p2, refused for p3 (not a member) and refused for all (not admin).
        alice_m = self.as_person(self.alice)
        with self.assertRaises(NotAllowed):
            alice_m.keep_note(n_keep, kept_for=["p3"])
        with self.assertRaises(NotAllowed):
            alice_m.keep_note(n_keep, kept_for_all=True)
        # Owner of p1 (not admin) is also refused for all.
        with self.assertRaises(NotAllowed):
            self.as_person(self.bob).keep_note(n_keep, kept_for_all=True)

        # Member of p1 succeeds on keep (with p2), discard and fix.
        kept = alice_m.keep_note(n_keep, kept_for=["p2"])
        self.assertEqual((kept.state, kept.kept_for, kept.kept_for_all), (KEPT, ("p2",), False))
        discarded = alice_m.discard_note(n_discard, "Stale workaround.")
        self.assertEqual((discarded.state, discarded.discard_reason), (DISCARDED, "Stale workaround."))
        fixed = alice_m.fix_note(n_fix, severity="S2")
        self.assertEqual((fixed.note.state, fixed.note.finding_id, fixed.finding.severity), (KEPT, fixed.finding.id, "S2"))
        self.assertIn(fixed.note.note_key, fixed.finding.detail)

        # Refusals on already-decided / invalid states.
        with self.assertRaisesRegex(MutationError, "discarded"):
            alice_m.keep_note(discarded)
        with self.assertRaisesRegex(MutationError, "already discarded"):
            alice_m.discard_note(discarded, "again")
        with self.assertRaisesRegex(MutationError, "discarded"):
            alice_m.fix_note(discarded)
        with self.assertRaisesRegex(MutationError, "already tied"):
            alice_m.fix_note(fixed.note)
        with self.assertRaisesRegex(MutationError, "why the note is discarded"):
            alice_m.discard_note(kept, "   ")
        # Project note cannot be kept for other projects or all.
        proj_note = self.note()
        with self.assertRaisesRegex(MutationError, "stays in it"):
            self.as_person(self.admin).keep_note(proj_note, kept_for_all=True)
        with self.assertRaisesRegex(MutationError, "stays in it"):
            alice_m.keep_note(proj_note, kept_for=["p2"])

    def test_shared_machine_note_reaches_other_projects_only_after_kept_for_them_or_all(self) -> None:
        reported = self.note(about=("worker", "w1"))
        # Reported: only p1 sees it.
        self.assertEqual([n.id for n in notes_for_step(self.store, self.project, worker_id="w1", now=NOW)], [reported.id])
        self.assertEqual(notes_for_step(self.store, self.other, worker_id="w1", now=NOW), [])
        self.assertEqual(notes_for_step(self.store, self.third, worker_id="w1", now=NOW), [])

        # Kept for p1 only: still neither p2 nor p3 sees it.
        self.as_person(self.alice).keep_note(reported)
        self.assertEqual(notes_for_step(self.store, self.other, worker_id="w1", now=NOW), [])
        self.assertEqual(notes_for_step(self.store, self.third, worker_id="w1", now=NOW), [])

        # Kept for p2: p2 sees it, p3 still does not.
        self.as_person(self.alice).keep_note(reported, kept_for=["p2"])
        self.assertEqual([n.id for n in notes_for_step(self.store, self.other, worker_id="w1", now=NOW)], [reported.id])
        self.assertEqual(notes_for_step(self.store, self.third, worker_id="w1", now=NOW), [])

        # Kept for all by administrator: p2, p3, and a newly added project p4 all see it.
        self.as_person(self.admin).keep_note(reported, kept_for_all=True)
        fourth = Project(
            id="p4", name="Fourth", repo_path=self._temp.name, workflow_id="development",
            settings={"notes": True},
        )
        self.store.save_project(fourth)
        for proj in (self.project, self.other, self.third, fourth):
            self.assertEqual([n.id for n in notes_for_step(self.store, proj, worker_id="w1", now=NOW)], [reported.id])

        # An agent in p3 can report the kept-for-all note wrong, hiding it from every project.
        self.store.save_sprint(Sprint(id="s3", project_id="p3", title="S3", status="active"))
        t3 = Task(id="t-p3", sprint_id="s3", project_id="p3", title="Work", task_key="THI-1", status="in_progress")
        self.store.save_task(t3)
        r3 = Run(id="run-p3", task_id=t3.id, project_id="p3", role_id="developer", workflow_step="develop", agent_backend="claude_code")
        self.store.save_run(r3)
        Mutations(self.store, via="engine", actor="agent:developer", role="developer", now=lambda: NOW).report_note_wrong(
            self.third, t3, run=r3, role_id="developer", note_ref=reported.note_key, reason="lab-1 was replaced."
        )
        for proj in (self.project, self.other, self.third, fourth):
            self.assertEqual(notes_for_step(self.store, proj, worker_id="w1", now=NOW), [])

    def test_closing_a_finding_ends_tied_notes_and_dated_note_ends_after_its_date(self) -> None:
        alice_m = self.as_person(self.alice)

        # 1. Declining a finding ends the note tied to it in the database and history.
        n1 = self.note()
        f1 = alice_m.fix_note(n1).finding
        self.assertEqual([n.id for n in notes_for_step(self.store, self.project, now=NOW)], [n1.id])
        alice_m.decline_finding(f1, "Working as designed.")
        fresh1 = self.store.get_note(n1.id)
        self.assertEqual(fresh1.state, ENDED)
        self.assertIn(f1.finding_key, fresh1.ended_reason or "")
        self.assertIn("declined", fresh1.ended_reason or "")
        self.assertEqual(notes_for_step(self.store, self.project, now=NOW), [])
        self.assertEqual([d.kind for d in self.store.list_note_decisions(n1.id)], ["fixed", "ended"])

        # 2. Completing a fix task by hand ends the note tied to its finding (and its duplicate's note).
        n2 = self.note()
        f2 = alice_m.fix_note(n2).finding
        n2_dup = self.note()
        f2_dup = alice_m.fix_note(n2_dup, title="Same defect phrased differently").finding
        alice_m.mark_duplicate(f2_dup, f2)
        fix_task = alice_m.accept_findings([f2]).task
        # While being fixed, both notes still stand.
        self.assertEqual(
            {n.id for n in notes_for_step(self.store, self.project, now=NOW)},
            {n2.id, n2_dup.id},
        )
        # Move task into sprint so complete_task works without --merged.
        fix_task.sprint_id = "s1"
        fix_task.status = "in_progress"
        self.store.save_task(fix_task)
        alice_m.complete_task(fix_task, "Fixed outside engine.")
        for note_id in (n2.id, n2_dup.id):
            fresh = self.store.get_note(note_id)
            self.assertEqual(fresh.state, ENDED)
            self.assertIn("closed by hand", fresh.ended_reason or "")
        self.assertEqual(notes_for_step(self.store, self.project, now=NOW), [])

        # 3. Marking a finding duplicate of an already-closed finding immediately ends its note.
        n3 = self.note()
        f3 = alice_m.fix_note(n3, title="Another repeat").finding
        alice_m.mark_duplicate(f3, f1)  # f1 is declined
        self.assertEqual(self.store.get_note(n3.id).state, ENDED)

        # 4. Ending via end_notes_for_closed_task (the workflow runner path after merge).
        n4 = self.note()
        f4 = alice_m.fix_note(n4, title="Merge fix test").finding
        t4 = alice_m.accept_findings([f4]).task
        t4.sprint_id = "s1"
        t4.status = "done"
        self.store.save_task(t4)
        merge_run = Run(
            id="run-merge-t4",
            task_id=t4.id,
            project_id=self.project.id,
            role_id="_builtin:merge",
            workflow_step="merge",
            agent_backend="builtin",
            status="completed",
            outcome="success",
            created_at=(NOW + timedelta(minutes=5)).isoformat(),
        )
        self.store.save_run(merge_run)
        merge_evt = Event(
            id="evt-merge-t4",
            run_id=merge_run.id,
            task_id=t4.id,
            project_id=self.project.id,
            event_type="engine.merge",
            role_id="_builtin:merge",
            timestamp=(NOW + timedelta(minutes=5)).isoformat(),
            payload={"sha": "abc1234", "target_before": "0000000"},
        )
        self.store.save_event(merge_evt)
        ended_notes = Mutations(self.store, via="engine", actor="engine", role="engine", now=lambda: NOW + timedelta(minutes=6)).end_notes_for_closed_task(self.project, t4)
        self.assertEqual([n.id for n in ended_notes], [n4.id])
        fresh4 = self.store.get_note(n4.id)
        self.assertEqual(fresh4.state, ENDED)
        self.assertIn("fixed", fresh4.ended_reason or "")

        # 5. A dated note stands before its date and ends after it.
        dated = alice_m.add_note(self.project, text="Temporary workaround until Dec 11.", until="2026-12-11")
        before = datetime(2026, 12, 11, 23, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(read_note(self.store, dated, now=before)["state"], KEPT)
        self.assertEqual([n.id for n in notes_for_step(self.store, self.project, now=before)], [dated.id])
        self.assertEqual(read_note(self.store, dated, now=after)["state"], ENDED)
        self.assertEqual(notes_for_step(self.store, self.project, now=after), [])
        with self.assertRaisesRegex(MutationError, "has ended"):
            self.as_person(self.alice, now=lambda: after).keep_note(dated)

    def test_a_note_reported_wrong_can_be_kept_again_or_discarded(self) -> None:
        alice_m = self.as_person(self.alice)
        t1 = Task(id="t1", sprint_id="s1", project_id="p1", title="Work", task_key="FOR-1", status="in_progress")
        self.store.save_task(t1)
        r1 = Run(id="run-1", task_id=t1.id, project_id="p1", role_id="developer", workflow_step="develop", agent_backend="claude_code")
        self.store.save_run(r1)
        agent_m = Mutations(self.store, via="engine", actor="agent:developer", role="developer", now=lambda: NOW + timedelta(minutes=1))

        # Two notes: one will be kept again, one will be discarded.
        n_keep = alice_m.add_note(self.project, text="When lab-1 stalls, retry.", about_kind="worker", about_id="w1", kept_for=["p2"])
        n_disc = self.note()
        agent_m.report_note_wrong(self.project, t1, run=r1, role_id="developer", note_ref=n_keep.note_key, reason="False alarm.")
        agent_m.report_note_wrong(self.project, t1, run=r1, role_id="developer", note_ref=n_disc.note_key, reason="Actually wrong.")

        # Both appear in to_decide and are hidden from steps.
        todo = read_notes(self.store, self.project, to_decide=True, now=NOW + timedelta(minutes=2))
        self.assertEqual({n["id"] for n in todo["notes"]}, {n_keep.id, n_disc.id})
        self.assertEqual(notes_for_step(self.store, self.project, worker_id="w1", now=NOW + timedelta(minutes=2)), [])

        # Cannot fix a reported_wrong note directly.
        with self.assertRaisesRegex(MutationError, "reported wrong"):
            alice_m.fix_note(n_keep)

        # Keep n_keep again: stands again, keeps p2, leaves to_decide, history preserves wrong report.
        rekept = self.as_person(self.bob, now=lambda: NOW + timedelta(minutes=3)).keep_note(n_keep)
        self.assertEqual((rekept.state, rekept.kept_for, rekept.wrong_at), (KEPT, ("p2",), None))
        self.assertEqual([n.id for n in notes_for_step(self.store, self.other, worker_id="w1", now=NOW + timedelta(minutes=3))], [n_keep.id])
        self.assertEqual(
            [d.kind for d in self.store.list_note_decisions(n_keep.id)],
            ["kept", "reported_wrong", "kept"],
        )

        # Discard n_disc: discarded, leaves to_decide, history preserves wrong report + discard.
        discarded = self.as_person(self.bob, now=lambda: NOW + timedelta(minutes=4)).discard_note(n_disc, "Confirmed wrong.")
        self.assertEqual(discarded.state, DISCARDED)
        self.assertEqual(
            [d.kind for d in self.store.list_note_decisions(n_disc.id)],
            ["reported_wrong", "discarded"],
        )
        self.assertEqual(read_notes(self.store, self.project, to_decide=True, now=NOW + timedelta(minutes=5))["notes"], [])

    def test_answer_question_can_keep_answer_as_a_note_atomically(self) -> None:
        task = _seed_question(self.store, "p1", "s1", task_id="t-q1", task_key="FOR-50")
        alice_m = self.as_person(self.alice)

        # Refused note target leaves the question waiting untouched.
        with self.assertRaises(NotAllowed):
            alice_m.answer_question(
                task,
                text="Use Postgres 16.",
                keep_note_about=("worker", "w1"),
                note_for=["p3"],  # alice is not in p3
            )
        self.assertEqual(self.store.get_task(task.id).status, "blocked")
        self.assertEqual(self.store.list_notes("p1"), [])

        # Valid answer with keep_note_about writes both answer and kept note.
        answered = alice_m.answer_question(
            task,
            text="When running on lab-1, use Postgres 16.",
            keep_note_about=("worker", "w1"),
            note_for=["p2"],
        )
        self.assertEqual(answered.task.status, "in_progress")
        self.assertIsNotNone(answered.note)
        note = self.store.get_note(answered.note.id)
        self.assertEqual(
            (note.author_kind, note.state, note.person, note.about_kind, note.about_id, note.kept_for, note.task_key),
            ("person", KEPT, f"person:{self.alice.id}", "worker", "w1", ("p2",), "FOR-50"),
        )
        self.assertEqual(note.text, "When running on lab-1, use Postgres 16.")
        self.assertEqual([n.id for n in notes_for_step(self.store, self.other, worker_id="w1", now=NOW)], [note.id])


class NoteDecisionCliAndApiTests(NoteStoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.third = Project(
            id="p3", name="Third", repo_path=self._temp.name, workflow_id="development",
            settings={"notes": True},
        )
        self.store.save_project(self.third)
        self.admin = _add_person(self.store, "admin", administrator=True)
        self.alice = _add_person(self.store, "alice")
        self.outsider = _add_person(self.store, "outsider")
        admin_m = Mutations(self.store, via="tests", person=self.admin, actor=f"person:{self.admin.id}")
        admin_m.add_member(self.project, "alice", role="member")
        admin_m.add_member(self.other, "alice", role="member")
        self.app = create_dashboard_app(self.db_path)

    def run_cli(self, *argv: str, as_person=None) -> tuple[int, str, str]:
        from unittest.mock import patch

        out, err = io.StringIO(), io.StringIO()
        patcher = (
            patch("foreman.cli.acting.acting_person", return_value=as_person)
            if as_person is not None
            else contextlib.nullcontext()
        )
        with patcher, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def api(self, method: str, path: str, *, login: str | None = "admin", **kwargs) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        if login is not None:
            secret = add_signed_in_person(self.db_path, login=login, administrator=(login == "admin"))
            headers["cookie"] = f"{SESSION_COOKIE}={secret}"
            headers[CSRF_HEADER] = "1"

        async def go():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, "/api/v1" + path, headers=headers, **kwargs)

        return asyncio.run(go())

    def test_cli_keep_discard_fix_to_decide_show_history_and_authority(self) -> None:
        n1 = self.note(about=("worker", "w1"))
        n2 = self.note()
        n3 = self.note()
        kept_already = self.note(state=KEPT)

        # --to-decide lists reported (and reported_wrong), not kept.
        code, out, err = self.run_cli("note", "list", "p1", "--to-decide", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual({n["id"] for n in json.loads(out)["notes"]}, {n1.id, n2.id, n3.id})
        self.assertNotIn(kept_already.id, {n["id"] for n in json.loads(out)["notes"]})

        # Outsider refused on CLI for keep, discard, fix.
        for argv in (
            ("note", "keep", n1.note_key, "--project", "p1"),
            ("note", "discard", n2.note_key, "--reason", "nope", "--project", "p1"),
            ("note", "fix", n3.note_key, "--project", "p1"),
        ):
            code, _, err = self.run_cli(*argv, as_person=self.outsider)
            self.assertEqual(code, 1)
            self.assertIn("not a person of this project", err)

        # Non-admin refused on CLI for --for all / --all.
        code, _, err = self.run_cli("note", "keep", n1.note_key, "--for", "all", as_person=self.alice)
        self.assertEqual(code, 1)
        self.assertIn("administrator", err)

        # Member keeps n1 for p2; admin then keeps it for all.
        code, out, err = self.run_cli("note", "keep", n1.note_key, "--for", "p2", as_person=self.alice)
        self.assertEqual(code, 0, err)
        self.assertIn("Kept FOR-N1.", out)
        self.assertIn("Kept for: p2", out)
        code, out, err = self.run_cli("note", "keep", n1.note_key, "--for", "all", as_person=self.admin)
        self.assertEqual(code, 0, err)
        self.assertIn("Kept for: all projects", out)

        # Member discards n2 with reason.
        code, out, err = self.run_cli("note", "discard", n2.note_key, "--reason", "No longer needed.", as_person=self.alice)
        self.assertEqual(code, 0, err)
        self.assertIn("Discarded FOR-N2.", out)
        self.assertIn("Discard reason: No longer needed.", out)

        # Member turns n3 into a fix (finding).
        code, out, err = self.run_cli("note", "fix", n3.note_key, "--severity", "S2", as_person=self.alice)
        self.assertEqual(code, 0, err)
        self.assertIn("Filed finding FOR-F1 (S2)", out)
        self.assertIn("Until this is fixed: FOR-F1", out)

        # Nothing left to decide!
        code, out, _ = self.run_cli("note", "list", "p1", "--to-decide", "--json")
        self.assertEqual(json.loads(out)["notes"], [])

        # `foreman note show` shows who wrote each note, each decision and who made it (by login).
        code, out, err = self.run_cli("note", "show", n1.note_key)
        self.assertEqual(code, 0, err)
        self.assertIn("Written by: agent:developer (run run-x)", out)
        self.assertIn("History:", out)
        self.assertIn("by alice | for p2", out)
        self.assertIn("by admin | for all projects", out)
        self.assertNotIn("person:", out)

        code, out, err = self.run_cli("note", "show", n3.note_key, "--json")
        self.assertEqual(code, 0, err)
        shown = json.loads(out)
        self.assertEqual(shown["history"][0]["kind"], "fixed")
        self.assertEqual(shown["history"][0]["actor"], "alice")
        self.assertEqual(shown["finding"]["finding_key"], "FOR-F1")

    def test_cli_task_answer_keeps_answer_as_note_in_one_command(self) -> None:
        _seed_question(self.store, "p1", "s1", task_id="t-cli-q", task_key="FOR-60")
        code, out, err = self.run_cli(
            "task", "answer", "FOR-60",
            "--option", "1",
            "--keep-note", "worker:lab-1",
            "--for", "p2",
            as_person=self.alice,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("Answered task", out)
        self.assertIn("Kept as note: FOR-N1 | Use Postgres 16 on lab-1.", out)
        (note,) = self.store.list_notes("p1")
        self.assertEqual((note.state, note.author_kind, note.kept_for, note.about_kind, note.about_id), (KEPT, "person", ("p2",), "worker", "w1"))
        code, shown_out, _ = self.run_cli("note", "show", note.note_key)
        self.assertEqual(code, 0)
        self.assertIn("Written by: alice, task FOR-60", shown_out)
        self.assertIn("from answer on FOR-60", shown_out)

    def test_api_keep_discard_fix_to_decide_answer_and_authority(self) -> None:
        n1 = self.note(about=("worker", "w1"))
        n2 = self.note()
        n3 = self.note()

        # Unauthenticated refused (401 with CSRF header, 403 without).
        self.assertEqual(
            self.api("POST", f"/projects/p1/notes/{n1.note_key}/keep", login=None, headers={CSRF_HEADER: "1"}, json={}).status_code,
            401,
        )
        # Outsider refused (404 per ADR-0050 project visibility).
        self.assertEqual(self.api("POST", f"/projects/p1/notes/{n1.note_key}/keep", login="outsider", json={}).status_code, 404)
        self.assertEqual(self.api("POST", f"/projects/p1/notes/{n2.note_key}/discard", login="outsider", json={"reason": "x"}).status_code, 404)
        self.assertEqual(self.api("POST", f"/projects/p1/notes/{n3.note_key}/fix", login="outsider", json={}).status_code, 404)
        # Member refused for project she is not in (403) and for kept_for_all (403).
        self.assertEqual(self.api("POST", f"/projects/p1/notes/{n1.note_key}/keep", login="alice", json={"kept_for": ["p3"]}).status_code, 403)
        self.assertEqual(self.api("POST", f"/projects/p1/notes/{n1.note_key}/keep", login="alice", json={"kept_for_all": True}).status_code, 403)

        # GET ?to_decide=true returns all three reported notes.
        r = self.api("GET", "/projects/p1/notes?to_decide=true", login="alice")
        self.assertEqual(r.status_code, 200)
        self.assertEqual({n["id"] for n in r.json()["notes"]}, {n1.id, n2.id, n3.id})

        # Member keeps n1 for p2; admin keeps n1 for all.
        r = self.api("POST", f"/projects/p1/notes/{n1.note_key}/keep", login="alice", json={"kept_for": ["p2"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["note"]["state"], r.json()["note"]["kept_for"], r.json()["note"]["kept_by"]), (KEPT, ["p2"], "alice"))
        r = self.api("POST", f"/projects/p1/notes/{n1.note_key}/keep", login="admin", json={"kept_for_all": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["note"]["kept_for_all"])
        self.assertEqual([h["actor"] for h in r.json()["note"]["history"]], ["alice", "admin"])

        # Member discards n2.
        r = self.api("POST", f"/projects/p1/notes/{n2.note_key}/discard", login="alice", json={"reason": "Not true."})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["note"]["state"], r.json()["note"]["discarded"]["by"]), (DISCARDED, "alice"))

        # Member fixes n3 -> creates finding & ties note.
        r = self.api("POST", f"/projects/p1/notes/{n3.note_key}/fix", login="alice", json={"severity": "S2"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["note"]["state"], KEPT)
        self.assertEqual(r.json()["finding"]["severity"], "S2")
        self.assertEqual(r.json()["note"]["finding"]["finding_key"], r.json()["finding"]["finding_key"])

        # API answer with keep_note creates a kept note in one call.
        task = _seed_question(self.store, "p1", "s1", task_id="t-api-q", task_key="FOR-61")
        r = self.api("POST", f"/tasks/{task.id}/answer", login="alice", json={"text": "Use Postgres 16.", "keep_note": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["note"]["state"], KEPT)
        self.assertEqual(r.json()["note"]["written_by"]["person"], "alice")
        self.assertEqual(r.json()["note"]["text"], "Use Postgres 16.")


if __name__ == "__main__":
    unittest.main()

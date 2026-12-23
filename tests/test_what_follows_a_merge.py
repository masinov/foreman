"""What follows a merge is done once, whatever interrupts it (FOR-335).

A merge is followed by three things outside the step that made it: the tasks
that rest on a document it changed are told (FOR-F165), the notes tied to a
finding it fixed end (FOR-F222), and the finished task's worktree is removed
and forgotten (FOR-F153). Each test stops the engine between the merge's
record and one of them, starts an engine again, and finds it done once.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from unittest import mock

from test_interrupted_builtin_steps import _Finished, _git
from foreman.domain.models import Task
from foreman.domain.notes import ENDED
from foreman.engine import document_changes
from foreman.engine.builtins.done import MarkDoneStep
from foreman.engine.errors import TaskExecutionError
from foreman.engine.workflow_runner import builtin_steps
from foreman.mutations import Mutations
from foreman.repo.worktrees import WorktreeManager
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore

DOC = "docs/rules.md"


class _AfterAMerge(_Finished):
    def _start(self):
        repo, db_path = self._workspace()
        (repo / "docs").mkdir()
        (repo / DOC).write_text("The rules.\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "docs: rules")
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo)
        return store, repo, project, task

    def _changes_the_document(self, repo: Path):
        commits = self._developer(repo)

        def developer(config):
            (Path(config.working_dir) / DOC).write_text("Other rules.\n", encoding="utf-8")
            yield from commits(config)

        return developer

    def _run(self, store, repo, project, *, developer=None) -> None:
        """An engine starts and runs the project; one that stops leaves its lease to nobody."""

        engine = self._orchestrator(store, repo, developer=developer)
        try:
            engine.run_project(project.id)
        finally:
            for task in store.list_tasks(project_id=project.id):
                engine.leases.release(task, project)

    def _run_until_stopped(self, store, repo, project, *, developer=None) -> None:
        with self.assertRaises((EngineShutdown, TaskExecutionError)):
            self._run(store, repo, project, developer=developer)

    def _events(self, store, task, event_type: str) -> list:
        return [e for e in store.list_events(task_id=task.id) if e.event_type == event_type]


class TasksAreToldOfTheDocumentsAMergeChanged(_AfterAMerge):
    def _waiting(self, store, task_id: str) -> Task:
        # In the backlog: it is told, and the engine does not start it.
        project = store.get_project("p1")
        return Mutations(store, via="cli").file_task(project, title=task_id, rests_on=[DOC], accept=True).task

    def _assert_told_once(self, store, waiting, merged) -> None:
        runs = [r for r in store.list_runs(task_id=waiting.id) if r.workflow_step == document_changes.STEP]
        events = self._events(store, waiting, document_changes.EVENT_TYPE)
        self.assertEqual((len(runs), len(events)), (1, 1))
        [merge] = self._events(store, merged, "engine.merge")
        self.assertEqual(events[0].run_id, runs[0].id)
        self.assertEqual((events[0].payload["path"], events[0].payload["merge_sha"]), (DOC, merge.payload["sha"]))

    def test_stopped_after_the_merges_record_before_the_notes(self) -> None:
        store, repo, project, task = self._start()
        waiting = [self._waiting(store, "One"), self._waiting(store, "Two")]

        stop = EngineShutdown("stopped before the notes")
        with mock.patch.object(builtin_steps, "note_document_changes", side_effect=stop):
            self._run_until_stopped(store, repo, project, developer=self._changes_the_document(repo))
        self.assertEqual(len(self._events(store, task, "engine.merge")), 1)
        self.assertEqual(self._events(store, waiting[0], document_changes.EVENT_TYPE), [])

        self._run(store, repo, project)
        self.assert_merged_once(store, repo, task)
        for each in waiting:
            self._assert_told_once(store, each, task)

    def test_stopped_between_one_tasks_note_and_the_next(self) -> None:
        """Between two tasks, and between a note's line and its event: neither is lost or repeated."""

        store, repo, project, task = self._start()
        waiting = [self._waiting(store, "One"), self._waiting(store, "Two")]
        real = document_changes.event_payload
        calls: list[int] = []

        def stops_at_the_second(*args):
            calls.append(1)
            if len(calls) == 2:
                raise EngineShutdown("stopped at the second task's note")
            return real(*args)

        with mock.patch.object(document_changes, "event_payload", stops_at_the_second):
            self._run_until_stopped(store, repo, project, developer=self._changes_the_document(repo))
        told = [len(self._events(store, each, document_changes.EVENT_TYPE)) for each in waiting]
        self.assertEqual(sorted(told), [0, 1])

        self._run(store, repo, project)
        self.assert_merged_once(store, repo, task)
        for each in waiting:
            self._assert_told_once(store, each, task)

    def test_a_document_read_again_since_the_merge_is_not_told_of_it(self) -> None:
        store, repo, project, _ = self._start()
        waiting = self._waiting(store, "One")
        with mock.patch.object(builtin_steps, "note_document_changes", side_effect=EngineShutdown("stopped")):
            self._run_until_stopped(store, repo, project, developer=self._changes_the_document(repo))
        # A person marks the document read, at the merge, before the engine starts again.
        Mutations(store, via="cli").restamp_document(store.get_task(waiting.id), DOC)

        self._run(store, repo, project)
        self.assertEqual(self._events(store, waiting, document_changes.EVENT_TYPE), [])

    def test_a_merges_events_are_written_together(self) -> None:
        """What a merge also did (a push) is on record with it, or done and recorded again."""

        store, repo, project, task = self._start()
        remote = repo.parent / "remote.git"
        _git(repo, "init", "--bare", str(remote))
        _git(repo, "remote", "add", "origin", str(remote))
        project.settings = {**project.settings, "merge_push_remote": "origin"}
        store.save_project(project)
        real = ForemanStore.save_event

        def stops_at_the_push(each, event):
            if event.event_type == "engine.push":
                raise EngineShutdown("stopped before the push's event")
            return real(each, event)

        with mock.patch.object(ForemanStore, "save_event", stops_at_the_push):
            self._run_until_stopped(store, repo, project)
        # As a stopped engine leaves it: its run is stale once it is gone.
        fresh = self._orchestrator(store, repo)
        stale = store.list_runs(task_id=task.id, status="running")
        if stale:
            fresh.recovery.recover_stale_running_runs(project, store.get_task(task.id), stale)
        self._run(store, repo, project)
        self.assert_merged_once(store, repo, task)
        self.assertEqual(len(self._events(store, task, "engine.push")), 1)


class ANoteEndsWithTheMergeThatFixesItsFinding(_AfterAMerge):
    def _note_fixed_by(self, store, project, task):
        person = Mutations(store, via="cli", actor="alice")
        note = person.add_note(project, text="Skip the flaky check until it is fixed.")
        finding = person.fix_note(note, title="The check is flaky").finding
        fix = person.accept_findings([finding]).task
        # The seeded task gives way to the one that fixes the finding.
        person.cancel_task(store.get_task(task.id))
        fix = store.get_task(fix.id)
        fix.sprint_id, fix.status = "s1", "todo"
        fix.acceptance_criteria = task.acceptance_criteria
        store.save_task(fix)
        return note, fix

    def _assert_ended_once(self, store, note, fix) -> None:
        self.assertEqual(store.get_task(fix.id).status, "done", store.get_task(fix.id).blocked_reason)
        self.assertEqual(store.get_note(note.id).state, ENDED)
        self.assertEqual([d.kind for d in store.list_note_decisions(note.id)].count("ended"), 1)
        self.assertEqual(len(self._events(store, fix, "task.completed")), 1)

    def test_the_runner_ends_the_note_when_the_fix_is_merged_and_done(self) -> None:
        store, repo, project, task = self._start()
        note, fix = self._note_fixed_by(store, project, task)
        self._run(store, repo, project)
        self._assert_ended_once(store, note, fix)

    def test_stopped_as_the_note_ends(self) -> None:
        """The task's end and the note's are one write: neither is on record without the other."""

        for stop in (EngineShutdown("stopped"), RuntimeError("an error")):
            with self.subTest(type(stop).__name__):
                store, repo, project, task = self._start()
                note, fix = self._note_fixed_by(store, project, task)
                with mock.patch.object(Mutations, "_end_notes_for_closed_findings", side_effect=stop):
                    self._run_until_stopped(store, repo, project)
                stored = store.get_task(fix.id)
                self.assertEqual((stored.status, stored.workflow_current_step), ("in_progress", "done"))
                self.assertEqual(self._events(store, fix, "task.completed"), [])
                self.assertNotEqual(store.get_note(note.id).state, ENDED)

                self._run(store, repo, project)
                self._assert_ended_once(store, note, fix)
                closing = [m for m in store.transitions(fix.id) if m.from_step == "done"]
                self.assertEqual(len(closing), 1)


class AFinishedTasksWorktreeIsRemovedAndForgotten(_AfterAMerge):
    def _assert_gone_once(self, store, task, path: Path) -> None:
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "done", stored.blocked_reason)
        self.assertFalse(path.exists())
        self.assertIsNone(stored.worktree_path)
        self.assertEqual(len(self._events(store, task, "engine.worktree_removed")), 1)
        self.assertEqual(len(self._events(store, task, "task.completed")), 1)

    def _stopped_before_the_removal(self):
        store, repo, project, task = self._start()
        stop = EngineShutdown("stopped before the removal")
        with mock.patch.object(MarkDoneStep, "_remove_task_worktree", side_effect=stop):
            self._run_until_stopped(store, repo, project)
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "done")
        path = Path(stored.worktree_path)
        self.assertTrue(path.is_dir())
        return store, repo, project, task, path

    def test_stopped_after_the_closing_write_before_the_removal(self) -> None:
        store, repo, project, task, path = self._stopped_before_the_removal()
        self._run(store, repo, project)
        self._assert_gone_once(store, task, path)
        self._run(store, repo, project)
        self._assert_gone_once(store, task, path)

    def test_the_write_that_forgets_the_removed_tree_fails_or_is_stopped(self) -> None:
        for stop in (EngineShutdown("stopped"), RuntimeError("the database is away")):
            with self.subTest(type(stop).__name__):
                store, repo, project, task = self._start()
                real = ForemanStore.save_event
                paths: list[Path] = []

                def fails(each, event):
                    if event.event_type == "engine.worktree_removed":
                        paths.append(Path(event.payload["path"]))
                        raise stop
                    return real(each, event)

                with mock.patch.object(ForemanStore, "save_event", fails):
                    with contextlib.suppress(EngineShutdown):
                        self._run(store, repo, project)
                self.assertFalse(paths[0].exists())
                self.assertEqual(store.get_task(task.id).status, "done")

                self._run(store, repo, project)
                self._assert_gone_once(store, task, paths[0])

    def test_a_removal_stopped_midway_is_finished(self) -> None:
        store, repo, project, task, path = self._stopped_before_the_removal()
        (path / ".git").unlink()
        self._run(store, repo, project)
        self._assert_gone_once(store, task, path)

    def test_a_tree_worked_in_since_is_left(self) -> None:
        store, repo, project, task, path = self._stopped_before_the_removal()
        (path / "mine.txt").write_text("a person's file\n", encoding="utf-8")
        self._run(store, repo, project)
        self.assertTrue((path / "mine.txt").is_file())
        self.assertEqual(store.get_task(task.id).worktree_path, str(path))

        # The same in a tree that lost its .git file: git would answer for the repository around it.
        (path / ".git").unlink()
        self._run(store, repo, project)
        self.assertTrue((path / "mine.txt").is_file())
        self.assertEqual(store.get_task(task.id).worktree_path, str(path))

    def test_a_task_closed_by_hand_keeps_its_tree(self) -> None:
        store, repo, project, task = self._stopped_after_develop()
        path = Path(store.get_task(task.id).worktree_path)
        Mutations(store, via="cli", actor="olga").complete_task(store.get_task(task.id), "Done elsewhere.")
        self._run(store, repo, project)
        self.assertTrue(path.is_dir())
        self.assertEqual(store.get_task(task.id).worktree_path, str(path))

    def _stopped_after_develop(self):
        return self._stopped_after("develop")

    def test_a_removal_that_was_refused_is_recorded_and_not_tried_at_every_start(self) -> None:
        store, repo, project, task = self._start()
        with mock.patch.object(WorktreeManager, "remove_path", side_effect=OSError("in use")):
            self._run(store, repo, project)
        self._run(store, repo, project)
        [failed] = self._events(store, task, "engine.worktree_remove_failed")
        stored = store.get_task(task.id)
        self.assertEqual(stored.worktree_path, failed.payload["path"])
        self.assertTrue(Path(stored.worktree_path).is_dir())

    def test_an_error_in_what_follows_the_closing_write_is_recorded(self) -> None:
        store, repo, project, task = self._start()
        with mock.patch.object(MarkDoneStep, "_remove_task_worktree", side_effect=RuntimeError("a bug")):
            self._run(store, repo, project)
        self.assertEqual(store.get_task(task.id).status, "done")
        [failed] = self._events(store, task, "engine.worktree_remove_failed")
        self.assertEqual(failed.payload["path"], store.get_task(task.id).worktree_path)
        self.assertIn("a bug", failed.payload["error"])

"""A step creates tasks under a cap, and ``sprint_checked`` checks the integrated branch and files the fix (ADR-0053 decisions 1 and 5, FOR-280)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from foreman.definitions.layers import save_workflow
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.definitions.workflows import WorkflowLoadError, default_workflows_dir, load_workflow_text, load_workflows
from foreman.domain.models import Project, Sprint, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.mutations.base import MutationError
from foreman.repo.worktrees import WorktreeManager
from foreman.services import Services
from foreman.store import ForemanStore


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


#: The project's tests: they say where they ran, print a line, and pass once ``ok`` is committed.
TESTS = "touch ran-here && echo checking the integrated branch && test -f ok"


def sprint_text(body: str) -> str:
    return textwrap.dedent(
        """
        [workflow]
        id = "{id}"
        name = "x"
        methodology = "sprint"
        """
    ) + textwrap.dedent(body)


TEMPLATED = sprint_text(
    """
    [[steps]]
    id = "tasks"
    role = "_builtin:run_tasks"

    [[steps]]
    id = "more"
    role = "_builtin:create_tasks"
    max_tasks = 2

    [[steps.tasks]]
    title = "Write the guide's page"
    type = "docs"
    description = "The page says what the sprint did."
    criteria = "The guide has the page."
    labels = ["docs"]

    [[steps.tasks]]
    title = "Tidy the changelog"
    type = "chore"

    [[steps]]
    id = "finish"
    role = "_builtin:human_gate"

    [[steps]]
    id = "close"
    role = "_builtin:close_sprint"

    [[transitions]]
    from = "tasks"
    trigger = "completion:done"
    to = "more"

    [[transitions]]
    from = "more"
    trigger = "completion:created"
    to = "tasks"

    [[transitions]]
    from = "more"
    trigger = "completion:capped"
    to = "finish"

    [[transitions]]
    from = "finish"
    trigger = "completion:approve"
    to = "close"
    """
).replace("{id}", "sprint_templated")


class SprintCheckedTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for args in (("init", "-q"), ("checkout", "-q", "-b", "main"),
                     ("config", "user.email", "t@example.com"), ("config", "user.name", "T")):
            git(self.repo, *args)
        (self.repo / "README.md").write_text("# r\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "init")
        self.db_path = self.new_database()
        self.store = ForemanStore(self.db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.keys = 0

    # ── helpers ───────────────────────────────────────────────────────────

    def project(self, **settings: object) -> Project:
        values = {"sprint_workflow": "sprint_checked", "test_command": TESTS, **settings}
        project = Project(
            id="p", name="P", repo_path=str(self.repo), workflow_id="development",
            default_branch="main", settings=values,
        )
        self.store.save_project(project)
        return project

    def sprint(self) -> Sprint:
        sprint = Sprint(id="s", project_id="p", title="Sprint s", status="planned")
        self.store.save_sprint(sprint)
        return sprint

    def task(self, task_id: str) -> Task:
        self.keys += 1
        task = Task(id=task_id, sprint_id="s", project_id="p", title=task_id, status="todo", task_key=f"P-{self.keys}")
        self.store.save_task(task)
        return task

    def activate(self) -> None:
        self.mutations().transition_sprint(self.store.get_sprint("s"), "active")

    def mutations(self) -> Mutations:
        return Mutations(self.store, via="cli", actor="olga")

    def orchestrator(self, *, fixes: bool) -> ForemanOrchestrator:
        """An engine whose tasks merge a commit onto main; a fix task commits ``ok`` when ``fixes``."""

        roles = load_roles(default_roles_dir())
        workflows = load_workflows(default_workflows_dir(), available_role_ids=set(roles))
        orchestrator = ForemanOrchestrator(self.store, roles=roles, workflows=workflows)
        self.ran: list[str] = []
        self.merged: dict[str, str] = {}

        def run_task(project, task):
            before = git(self.repo, "rev-parse", "HEAD")
            (self.repo / f"{task.id}.txt").write_text(task.title, encoding="utf-8")
            if fixes and task.task_type == "fix":
                (self.repo / "ok").write_text("", encoding="utf-8")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-q", "-m", f"merge {task.task_key}")
            sha = git(self.repo, "rev-parse", "HEAD")
            run = orchestrator.records.create_system_run(task, workflow_step="merge", outcome="success", detail="")
            orchestrator.records.emit_event(run, "engine.merge", {"sha": sha, "target_before": before})
            self.merged[task.task_key] = sha
            task.status = "done"
            self.store.save_task(task)
            self.ran.append(task.id)
            return task

        orchestrator.run_task = run_task  # type: ignore[method-assign]
        return orchestrator

    def moves(self) -> list[tuple]:
        return [
            (m.from_step, m.to_step, m.outcome, m.made_by)
            for m in self.store.transitions("s", owner_kind="sprint")
        ]

    def step(self) -> str | None:
        return self.store.sprint_place("s").workflow_current_step

    def created(self) -> list[Task]:
        return [t for t in self.store.list_tasks(sprint_id="s") if self.store.task_origin(t.id) is not None]

    @staticmethod
    def files(tree: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(tree)): path.read_bytes()
            for path in sorted(tree.rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(tree).parts
        }

    def sprint_facts(self, name: str):
        return [f for f in self.store.facts("s", owner_kind="sprint") if f.name == name]

    # ── the shipped workflow ──────────────────────────────────────────────

    def test_sprint_checked_is_shipped_and_is_not_the_default(self) -> None:
        workflow = load_workflows()["sprint_checked"]
        self.assertEqual(workflow.owner_kind, "sprint")
        self.assertEqual(
            [(s.id, s.role, s.max_visits, s.max_tasks, s.from_failure) for s in workflow.steps],
            [
                ("tasks", "_builtin:run_tasks", None, None, None),
                ("check", "_builtin:run_tests", 3, None, None),
                ("fix", "_builtin:create_tasks", None, 2, "check"),
                ("finish", "_builtin:human_gate", None, None, None),
                ("stuck", "_builtin:human_gate", None, None, None),
                ("close", "_builtin:close_sprint", None, None, None),
            ],
        )
        project = Project(id="q", name="Q", repo_path=str(self.repo), workflow_id="development", default_branch="main")
        from foreman.domain.settings import settings_of

        self.assertEqual(settings_of(project).sprint_workflow, "sprint_default")

    # ── end to end ────────────────────────────────────────────────────────

    def test_the_tests_fail_a_fix_is_filed_and_merged_and_the_sprint_reaches_its_decision(self) -> None:
        project = self.project()
        self.sprint()
        self.task("t1")
        self.activate()
        integration = WorktreeManager(project).ensure_integration()
        integration_files = self.files(integration)

        result = self.orchestrator(fixes=True).run_project("p")

        # The tasks; the tests fail; a fix; back to the tasks; the fix merges; the tests pass.
        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertEqual(self.step(), "finish")
        self.assertEqual(
            self.moves(),
            [
                (None, "tasks", "start", "step"),
                ("tasks", "check", "done", "step"),
                ("check", "fix", "failure", "step"),
                ("fix", "tasks", "created", "step"),
                ("tasks", "check", "done", "step"),
                ("check", "finish", "success", "step"),
            ],
        )
        [fix] = self.created()
        self.assertEqual(self.ran, ["t1", fix.id])
        self.assertEqual(fix.task_type, "fix")
        self.assertEqual(fix.status, "done")

        # The fix carries the failure: the command, its exit code, the output's end,
        # the commit, and the merges since the check last passed (none: since the start).
        results = self.sprint_facts("tests.result")
        self.assertEqual([r.value["exit_code"] for r in results], [1, 0])
        failed_on = self.merged["P-1"]
        self.assertEqual(results[0].subject.commit, failed_on)
        self.assertIn(f"`{TESTS}`", fix.description)
        self.assertIn("Exit code: 1", fix.description)
        self.assertIn(f"Commit: {failed_on}", fix.description)
        self.assertIn("checking the integrated branch", fix.description)
        self.assertIn(f"- P-1 merged as {failed_on[:12]}", fix.description)
        self.assertIn(f"`{TESTS}` passes", fix.acceptance_criteria)
        [created] = self.sprint_facts("tasks.created")
        self.assertEqual(created.level, "engine_ran")
        self.assertEqual(created.value["made_from"], "failure")
        self.assertEqual(created.value["failed_step"], "check")
        self.assertEqual(created.value["failure_fact"], results[0].id)
        self.assertEqual(created.value["merges"], [{"task_key": "P-1", "sha": failed_on}])
        self.assertEqual(created.value["tasks"][0]["id"], fix.id)

        # Accepted by the step, and it says which step of which sprint made it.
        origin = self.store.task_origin(fix.id)
        self.assertEqual((origin.owner_id, origin.step, origin.made_from, origin.failed_step), ("s", "fix", "failure", "check"))
        self.assertEqual(fix.created_by, "foreman")
        shown = Services(self.store).tasks.get_task(fix.id)
        self.assertEqual(shown["created_by_step"]["sprint_id"], "s")
        self.assertEqual(shown["created_by_step"]["step"], "fix")
        move = next(m for m in self.store.transitions("s", owner_kind="sprint") if m.outcome == "created")
        self.assertIn(fix.task_key, move.reason)
        # Each move names the fact its outcome was read from (FOR-301).
        self.assertEqual(
            [[ref["id"] for ref in m.rested_on] for m in self.store.transitions("s", owner_kind="sprint")],
            [[], [], [results[0].id], [created.id], [], [results[1].id]],
        )

        # The engine blames no task: no finding names who let the defect in.
        self.assertEqual(self.store.list_escape_findings("p"), [])

        # The tests ran in a tree of their own at main's head, gone since;
        # the tree the engine merges in, and the operator's checkout, were not touched.
        test_runs = [r for r in self.store.list_runs(project_id="p") if r.role_id == "_builtin:run_tests"]
        self.assertEqual(len(test_runs), 2)
        for run in test_runs:
            self.assertIsNone(run.task_id)
            self.assertEqual(run.instance_id, self.store.sprint_place("s").instance.id)
            [event] = [e for e in self.store.list_events(run_id=run.id) if e.event_type == "engine.test_run"]
            working = Path(event.payload["working_dir"])
            self.assertTrue(working.name.startswith("_sandbox-sprint-"), working)
            self.assertNotEqual(working, integration)
            self.assertFalse(working.exists())
        self.assertFalse((integration / "ran-here").exists())
        self.assertFalse((self.repo / "ran-here").exists())
        self.assertEqual(self.files(integration), integration_files)

    def test_the_sprints_workflow_is_read_with_its_visits_and_where_it_is(self) -> None:
        project = self.project()
        self.sprint()
        self.task("t1")
        before = Services(self.store).definitions.get_sprint_workflow("s")
        self.assertEqual((before["workflow"]["id"], before["instance"], before["step"], before["entries"]),
                         ("sprint_checked", None, None, []))
        self.activate()

        # At its tasks nothing but the move into the step is on record: the visit is shown, open.
        started = Services(self.store).definitions.get_sprint_workflow("s")
        self.assertEqual(started["step"], "tasks")
        [start, visit] = started["entries"]
        self.assertEqual((start["kind"], start["outcome"]), ("move", "start"))
        self.assertEqual((visit["step"], visit["visit"], visit["open"], visit["move_out"]), ("tasks", 1, True, None))
        self.assertEqual((visit["started_at"], visit["start_read_from"]), (start["at"], "move"))

        self.orchestrator(fixes=True).run_project(project.id)
        # The project's setting changed since: the sprint keeps the workflow it pinned.
        project.settings = {**project.settings, "sprint_workflow": "sprint_default"}
        self.store.save_project(project)

        shown = Services(self.store).definitions.get_sprint_workflow("s")
        self.assertEqual(shown["workflow"]["id"], "sprint_checked")
        self.assertEqual(shown["workflow"]["digest"], shown["instance"]["digest"])
        self.assertEqual(shown["visits"], {"tasks": 2, "check": 2, "fix": 1, "finish": 1})
        visits = [entry for entry in shown["entries"] if entry["kind"] == "visit"]
        self.assertEqual(
            [(v["step"], v["visit"], v["open"], v["move_out"] and v["move_out"]["to_step"]) for v in visits],
            [
                ("tasks", 1, False, "check"),
                ("check", 1, False, "fix"),
                ("fix", 1, False, "tasks"),
                ("tasks", 2, False, "check"),
                ("check", 2, False, "finish"),
                ("finish", 1, True, None),
            ],
        )
        for earlier, later in zip(visits, visits[1:]):
            self.assertEqual(earlier["ended_at"], later["started_at"])
        failed, passed = visits[1], visits[4]
        self.assertEqual([f["value"]["exit_code"] for f in failed["engine"]], [1])
        self.assertEqual([f["value"]["exit_code"] for f in passed["engine"]], [0])
        self.assertEqual([run["role_id"] for run in failed["runs"]], ["_builtin:run_tests"])
        [created] = visits[2]["engine"]
        self.assertEqual(created["value"]["failure_fact"], failed["engine"][0]["id"])

    def test_a_check_that_is_running_is_in_the_open_visit(self) -> None:
        from foreman.domain.models import Run
        from foreman.domain.transitions import STEP, move_task

        self.project()
        self.sprint()
        self.task("t1")
        self.activate()
        place = self.store.sprint_place("s")
        move_task(place, "check", made_by=STEP, outcome="done")
        place.enter("check")
        self.store.write_sprint_place(place)
        self.store.save_run(
            Run(
                id="run-now", task_id=None, project_id="p", role_id="_builtin:run_tests",
                workflow_step="check", agent_backend="builtin", status="running",
                instance_id=place.instance.id,
            )
        )

        visit = Services(self.store).definitions.get_sprint_workflow("s")["entries"][-1]
        self.assertEqual((visit["step"], visit["open"], [run["id"] for run in visit["runs"]]), ("check", True, ["run-now"]))

    def test_a_person_cannot_finish_a_sprint_before_its_check_and_nothing_moves(self) -> None:
        self.project()
        self.sprint()
        task = self.task("t1")
        self.activate()
        task.status = "done"
        self.store.save_task(task)

        with self.assertRaisesRegex(MutationError, "runs 'check'"):
            self.mutations().transition_sprint(self.store.get_sprint("s"), "completed")
        self.assertEqual(self.step(), "tasks")
        self.assertEqual(self.moves(), [(None, "tasks", "start", "step")])

    def test_a_check_left_running_by_an_engine_that_stopped_is_settled_and_run_again(self) -> None:
        from foreman.domain.models import Run

        self.project(test_command="test -f nothing")
        self.sprint()
        task = self.task("t1")
        self.activate()
        task.status = "done"
        self.store.save_task(task)
        place = self.store.sprint_place("s")
        self.store.save_run(
            Run(
                id="run-left", task_id=None, project_id="p", role_id="_builtin:run_tests",
                workflow_step="check", agent_backend="builtin", status="running",
                instance_id=place.instance.id,
            )
        )

        self.orchestrator(fixes=False).run_project("p")

        left = self.store.get_run("run-left")
        self.assertEqual((left.status, left.outcome), ("killed", "error"))
        self.assertFalse([r for r in self.store.list_runs(project_id="p", status="running")])

    def test_a_check_that_cannot_run_blocks_the_sprint_and_runs_again_when_unblocked(self) -> None:
        self.project(test_command="")
        self.sprint()
        task = self.task("t1")
        self.activate()
        task.status = "done"
        self.store.save_task(task)

        result = self.orchestrator(fixes=False).run_project("p")

        self.assertEqual(result.stop_reason, "held")
        self.assertEqual(self.step(), "check")
        block = self.store.get_sprint_block("s")
        self.assertIn("no test command", block.reason)
        self.assertEqual(block.set_by, "foreman")

        project = self.store.get_project("p")
        project.settings = {**project.settings, "test_command": "true"}
        self.store.save_project(project)
        self.mutations().unblock_sprint(self.store.get_sprint("s"))
        self.orchestrator(fixes=False).run_project("p")
        self.assertEqual(self.step(), "finish")

    # ── the caps, and a person at them ────────────────────────────────────

    def test_at_the_creating_cap_the_sprint_stops_for_a_person_and_finishing_is_an_override(self) -> None:
        self.project()
        self.sprint()
        self.task("t1")
        self.activate()

        result = self.orchestrator(fixes=False).run_project("p")

        # Two fixes (the cap), the tests still failing: the third failure is capped.
        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertEqual(self.step(), "stuck")
        self.assertEqual(len(self.created()), 2)
        self.assertEqual(self.moves()[-1], ("fix", "stuck", "capped", "step"))
        self.assertIn("max_tasks = 2", self.store.transitions("s", owner_kind="sprint")[-1].reason)
        self.assertEqual(len(self.sprint_facts("tasks.created")), 2)

        # Finishing with the tests failing passes over the check: refused unless named.
        with self.assertRaisesRegex(MutationError, "--pass-over check"):
            self.mutations().transition_sprint(self.store.get_sprint("s"), "completed")
        with self.assertRaisesRegex(MutationError, "'fix' is not a check"):
            self.mutations().transition_sprint(self.store.get_sprint("s"), "completed", pass_over=("check", "fix"))
        self.assertEqual(self.step(), "stuck")

        sprint = self.mutations().transition_sprint(
            self.store.get_sprint("s"), "completed", pass_over=("check",), note="the flaky suite, known"
        )
        self.assertEqual(sprint.status, "completed")
        finish = next(m for m in self.store.transitions("s", owner_kind="sprint") if m.to_step == "close")
        self.assertEqual((finish.from_step, finish.made_by, finish.actor), ("stuck", "override", "olga"))
        self.assertEqual(finish.reason, "the flaky suite, known")
        self.assertEqual([ref["id"] for ref in finish.rested_on], [self.sprint_facts("gate.decision")[-1].id])
        [passed] = finish.passed_over
        failing = self.sprint_facts("tests.result")[-1]
        self.assertEqual(passed["check"], "check")
        self.assertEqual(passed["fact"], failing.id)
        self.assertEqual(passed["exit_code"], 1)
        self.assertEqual(passed["commit"], failing.subject.commit)

    def test_a_person_sends_the_sprint_back_and_its_caps_count_again(self) -> None:
        self.project()
        self.sprint()
        self.task("t1")
        self.activate()
        engine = self.orchestrator(fixes=False)
        engine.run_project("p")
        self.assertEqual(self.step(), "stuck")
        runs_before = len([r for r in self.store.list_runs(project_id="p") if r.role_id == "_builtin:run_tests"])

        self.mutations().send_back_sprint(self.store.get_sprint("s"), note="I fixed it by hand")
        self.assertEqual(self.moves()[-1], ("stuck", "tasks", "deny", "step"))
        deny = self.store.transitions("s", owner_kind="sprint")[-1]
        self.assertEqual(deny.actor, "olga")
        self.assertEqual([ref["id"] for ref in deny.rested_on], [self.sprint_facts("gate.decision")[-1].id])
        self.assertEqual(self.sprint_facts("gate.decision")[-1].value["decision"], "deny")
        # Sending back is a gate's answer: refused where the sprint is not at a gate.
        with self.assertRaisesRegex(MutationError, "not at a gate"):
            self.mutations().send_back_sprint(self.store.get_sprint("s"))

        # The tests run again (their cap counts from the person's decision); the
        # creating step's cap is the sprint's, so it creates nothing more.
        engine.run_project("p")
        runs_after = len([r for r in self.store.list_runs(project_id="p") if r.role_id == "_builtin:run_tests"])
        self.assertEqual(runs_after, runs_before + 1)
        self.assertEqual(len(self.created()), 2)
        self.assertEqual(self.step(), "stuck")


    def test_the_command_line_and_the_api_send_back_and_pass_over(self) -> None:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        from foreman.cli import main
        from foreman.services.errors import InvalidRequestError

        self.project()
        self.sprint()
        self.task("t1")
        self.activate()
        self.orchestrator(fixes=False).run_project("p")
        db = self.db_path

        # The API: refused without the name, and a send-back to the tasks.
        with self.assertRaisesRegex(InvalidRequestError, "--pass-over check"):
            Services(self.store).sprints.transition_sprint("s", target_status="completed")
        sent = Services(self.store).sprints.send_back_sprint("s", note="looking")
        self.assertEqual(sent["workflow"]["step"], "tasks")
        self.orchestrator(fixes=False).run_project("p")
        self.assertEqual(self.step(), "stuck")

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["sprint", "complete", "s", "--db", db]), 1)
        self.assertIn("--pass-over check", err.getvalue())
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["sprint", "send-back", "s", "--note", "again", "--db", db]), 0)
        self.assertIn("Sent the sprint back", out.getvalue())
        self.assertEqual(self.step(), "tasks")
        self.orchestrator(fixes=False).run_project("p")
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(
                main(["sprint", "complete", "s", "--pass-over", "check", "--note", "known", "--db", db]), 0
            )
        self.assertEqual(self.store.get_sprint("s").status, "completed")
        finish = [m for m in self.store.transitions("s", owner_kind="sprint") if m.to_step == "close"][-1]
        self.assertEqual((finish.made_by, finish.reason, finish.passed_over[0]["check"]), ("override", "known", "check"))

    def test_at_the_tests_cap_the_sprint_stops_at_the_gate(self) -> None:
        text = (default_workflows_dir() / "sprint_checked.toml").read_text(encoding="utf-8")
        text = text.replace("max_visits = 3", "max_visits = 2").replace("max_tasks = 2", "max_tasks = 5")
        self.project()
        save_workflow(self.store, "p", text, changed_by="olga")
        self.sprint()
        self.task("t1")
        self.activate()

        self.orchestrator(fixes=False).run_project("p")

        # Two runs of the tests, two fixes; the third entry into the tests is past their cap.
        self.assertEqual(self.step(), "stuck")
        self.assertEqual(self.moves()[-1], ("check", "stuck", "capped", "step"))
        self.assertEqual(len(self.sprint_facts("tests.result")), 2)
        self.assertEqual(len(self.created()), 2)
        self.assertIn("max_visits = 2", self.store.transitions("s", owner_kind="sprint")[-1].reason)

    # ── a creating step from templates ────────────────────────────────────

    def test_a_creating_step_makes_its_declared_tasks_and_at_its_cap_makes_none(self) -> None:
        self.project(sprint_workflow="sprint_templated", labels={"docs": "changes the docs"})
        save_workflow(self.store, "p", TEMPLATED, changed_by="olga")
        self.sprint()
        self.task("t1")
        self.activate()

        result = self.orchestrator(fixes=False).run_project("p")

        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertEqual(self.step(), "finish")
        made = sorted(self.created(), key=lambda t: t.title)
        self.assertEqual(
            [(t.title, t.task_type, t.description, t.acceptance_criteria, t.labels, t.status) for t in made],
            [
                ("Tidy the changelog", "chore", None, None, [], "done"),
                ("Write the guide's page", "docs", "The page says what the sprint did.", "The guide has the page.", ["docs"], "done"),
            ],
        )
        for task in made:
            origin = self.store.task_origin(task.id)
            self.assertEqual((origin.step, origin.made_from, origin.visit), ("more", "template", 1))
        # The second visit would make two more: past the cap, it makes none and ends capped.
        self.assertEqual(
            [m[:3] for m in self.moves()],
            [
                (None, "tasks", "start"),
                ("tasks", "more", "done"),
                ("more", "tasks", "created"),
                ("tasks", "more", "done"),
                ("more", "finish", "capped"),
            ],
        )
        self.assertEqual(len(self.store.list_tasks(sprint_id="s")), 3)

    # ── refused workflows ─────────────────────────────────────────────────

    def test_a_creating_step_without_its_cap_or_its_routes_is_refused(self) -> None:
        without_cap = TEMPLATED.replace("max_tasks = 2\n", "")
        with self.assertRaisesRegex(WorkflowLoadError, "has a cap on the tasks it creates"):
            load_workflow_text(without_cap, "x.toml")
        unrouted = TEMPLATED.replace(
            '[[transitions]]\nfrom = "more"\ntrigger = "completion:capped"\nto = "finish"\n', ""
        )
        self.assertNotEqual(unrouted, TEMPLATED)
        with self.assertRaisesRegex(WorkflowLoadError, "no route for its outcome 'capped'"):
            load_workflow_text(unrouted, "x.toml")
        checked = (default_workflows_dir() / "sprint_checked.toml").read_text(encoding="utf-8")
        with self.assertRaisesRegex(WorkflowLoadError, "no route for 'capped'"):
            load_workflow_text(
                checked.replace('[[transitions]]\nfrom = "check"\ntrigger = "completion:capped"\nto = "stuck"\n', ""),
                "x.toml",
            )
        with self.assertRaisesRegex(WorkflowLoadError, "entered only from 'check''s failure"):
            load_workflow_text(
                checked.replace(
                    'from = "check"\ntrigger = "completion:success"\nto = "finish"',
                    'from = "check"\ntrigger = "completion:success"\nto = "fix"',
                ),
                "x.toml",
            )
        task_workflow = textwrap.dedent(
            """
            [workflow]
            id = "t"
            name = "t"
            methodology = "x"

            [[steps]]
            id = "more"
            role = "_builtin:create_tasks"
            max_tasks = 1
            [[steps.tasks]]
            title = "x"

            [[steps]]
            id = "done"
            role = "_builtin:mark_done"

            [[transitions]]
            from = "more"
            trigger = "completion:created"
            to = "done"

            [[transitions]]
            from = "more"
            trigger = "completion:capped"
            to = "done"
            """
        )
        with self.assertRaisesRegex(WorkflowLoadError, "belongs to a sprint's workflow"):
            load_workflow_text(task_workflow, "t.toml")

    def test_a_template_with_a_label_the_project_does_not_name_is_refused_for_its_sprints(self) -> None:
        self.project(sprint_workflow="sprint_default")
        save_workflow(self.store, "p", TEMPLATED, changed_by="olga")
        sprint = self.sprint()
        with self.assertRaisesRegex(MutationError, "label 'docs'"):
            self.mutations().edit_sprint(sprint, {"workflow": "sprint_templated"})

    def test_a_sprint_workflows_test_and_command_steps_receive_no_task_base(self) -> None:
        probe = 'if [ -z "${FOREMAN_TASK_BASE+x}" ]; then echo UNSET; else echo "LEAK=$FOREMAN_TASK_BASE"; exit 2; fi'
        workflow_toml = sprint_text(
            f"""
            [[steps]]
            id = "tasks"
            role = "_builtin:run_tasks"

            [[steps]]
            id = "check_tests"
            role = "_builtin:run_tests"

            [[steps]]
            id = "check_cmd"
            role = "_builtin:command"
            command = "{probe.replace('"', '\\"')}; echo MARK=${{FOREMAN_AGENT_STEP-none}}"

            [[steps]]
            id = "finish"
            role = "_builtin:human_gate"

            [[steps]]
            id = "close"
            role = "_builtin:close_sprint"

            [[transitions]]
            from = "tasks"
            trigger = "completion:done"
            to = "check_tests"

            [[transitions]]
            from = "check_tests"
            trigger = "completion:success"
            to = "check_cmd"

            [[transitions]]
            from = "check_cmd"
            trigger = "completion:success"
            to = "finish"

            [[transitions]]
            from = "finish"
            trigger = "completion:approve"
            to = "close"
            """
        ).replace("{id}", "sprint_both_checks")
        # The tests are code agents wrote and carry the mark; the command step's line does not (FOR-F253).
        self.project(
            sprint_workflow="sprint_both_checks",
            test_command=f'{probe}; echo "MARK=${{FOREMAN_AGENT_STEP-none}}"',
        )
        save_workflow(self.store, "p", workflow_toml, changed_by="olga")
        self.sprint()
        self.task("t1")
        self.activate()

        with mock.patch.dict(os.environ, {"FOREMAN_TASK_BASE": "stale-outer-base"}):
            result = self.orchestrator(fixes=False).run_project("p")

        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertEqual(self.step(), "finish")
        [test_fact] = self.sprint_facts("tests.result")
        [cmd_fact] = self.sprint_facts("command.result")
        for fact, mark in ((test_fact, "1"), (cmd_fact, "none")):
            self.assertEqual(fact.value["exit_code"], 0)
            self.assertEqual(fact.value["output_tail"], f"UNSET\nMARK={mark}")
            self.assertNotIn("task_base", fact.value)


if __name__ == "__main__":
    unittest.main()

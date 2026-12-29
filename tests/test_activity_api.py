"""The reads of the workspace's home, a project's page and its Activity (FOR-402)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from foreman.domain.actors import person_actor
from foreman.domain.facts import ENGINE_RAN, make_fact
from foreman.domain.models import Event, Run
from foreman.domain.workers import WorkerStep
from foreman.mutations import Mutations
from foreman.services import Services
from foreman.services.running import SAID_CAP, said_event

from sign_in_support import add_signed_in_person
from test_dashboard_workspace_api import WorkspaceApiCase
from test_workers import _enrolled


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )  # fmt: skip
    return done.stdout.strip()


class ActivityCase(WorkspaceApiCase):
    def run_of(self, rid: str, tid: str, at: str, **kw) -> None:
        values = dict(
            id=rid, task_id=tid, project_id="p1", role_id="developer", workflow_step="develop",
            agent_backend="claude_code", status="completed", outcome="success", completed_at=at, created_at=at,
        )  # fmt: skip
        self.store.save_run(Run(**{**values, **kw}))

    def seed(self) -> None:
        self.project("p1")
        self.project("p2")
        self.sprint("s1", "p1", "Sprint 1", "active", started_at="2026-01-01T00:00:00Z")
        self.sprint("s2", "p2", "Sprint 2", "active", started_at="2026-01-01T00:00:00Z")
        self.task("t1", "s1", "p1", "done", task_key="P-1", created_by="agent:code_reviewer",
                  created_at="2026-01-01T01:00:00Z")
        self.task("t2", "s2", "p2", "todo", task_key="Q-1", created_by="ana", created_at="2026-01-01T02:00:00Z")
        self.run_of("r-dev", "t1", "2026-01-02T01:00:00Z", duration_ms=60_000, cost_usd=2.0)
        self.run_of("r-test", "t1", "2026-01-02T02:00:00Z", role_id="_builtin:run_tests", workflow_step="test",
                    agent_backend="builtin", duration_ms=30_000)
        self.run_of("r-review", "t1", "2026-01-02T03:00:00Z", role_id="code_reviewer", workflow_step="review",
                    outcome="steer", outcome_detail="A refund could go twice.", cost_usd=1.0)
        self.run_of("r-merge", "t1", "2026-01-02T04:00:00Z", role_id="_builtin:merge", workflow_step="merge",
                    agent_backend="builtin", outcome_detail="Merge made by the 'recursive' strategy.")
        self.store.save_event(
            Event(id="e-merge", run_id="r-merge", task_id="t1", project_id="p1", event_type="engine.merge",
                  timestamp="2026-01-02T04:00:00Z", payload={"sha": "abc1234def"})
        )

    def feed(self, path: str) -> dict:
        response = self.get(f"/api/v1{path}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


class FeedTests(ActivityCase):
    def test_a_projects_rows_are_newest_first_and_each_names_who_did_it(self) -> None:
        self.seed()
        body = self.feed("/projects/p1/activity")
        self.assertEqual(
            [(i["kind"], i["step"], i["part"], i["actor"]) for i in body["items"]],
            [
                ("run", "merge", "tasks", "foreman"),
                ("run", "review", "steps", "agent:code_reviewer"),
                ("run", "test", "steps", "foreman"),
                ("run", "develop", "steps", "agent:developer"),
                ("task_filed", None, "tasks", "agent:code_reviewer"),
                ("sprint_started", None, "sprints", "human"),
            ],
        )
        self.assertEqual(body["total"], 6)
        self.assertEqual(self.feed("/projects/p1/activity/who")["who"], ["agent:code_reviewer", "agent:developer", "foreman", "human"])

    def test_a_merge_says_its_commit_and_what_the_whole_task_took(self) -> None:
        self.seed()
        merged = self.feed("/projects/p1/activity")["items"][0]
        self.assertEqual(merged["commit_sha"], "abc1234def")
        self.assertEqual((merged["duration_ms"], merged["cost_usd"]), (90_000, 3.0))
        # What git printed is not a reason.
        self.assertIsNone(merged["detail"])

    def test_the_filters_and_the_pages(self) -> None:
        self.seed()

        def kinds(query: str) -> list[str]:
            return [i["step"] or i["kind"] for i in self.feed(f"/projects/p1/activity?{query}")["items"]]

        self.assertEqual(kinds("part=sprints"), ["sprint_started"])
        self.assertEqual(kinds("part=sprints&part=tasks"), ["merge", "task_filed", "sprint_started"])
        self.assertEqual(kinds("by=agent:code_reviewer"), ["review", "task_filed"])
        self.assertEqual(kinds("q=p-1&part=tasks"), ["merge", "task_filed"])
        self.assertEqual(kinds("q=100%25"), [])
        page = self.feed("/projects/p1/activity?limit=2&offset=2")
        self.assertEqual([i["step"] for i in page["items"]], ["test", "develop"])
        self.assertEqual(page["total"], 6)
        # A page after the last row still says how many there are, and nothing is counted that is not asked for.
        past = self.feed("/projects/p1/activity?limit=2&offset=20")
        self.assertEqual((past["items"], past["total"]), ([], 6))
        uncounted = self.feed("/activity?limit=2&count=false")
        self.assertEqual((len(uncounted["items"]), uncounted["total"]), (2, None))

    def test_an_unknown_part_or_project_is_refused(self) -> None:
        self.seed()
        refused = self.get("/api/v1/projects/p1/activity?part=nope")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("nope", refused.text)
        self.assertEqual(self.get("/api/v1/projects/nope/activity").status_code, 404)

    def test_the_workspace_has_every_project_and_a_member_only_theirs(self) -> None:
        self.seed()
        self.assertEqual({i["project_id"] for i in self.feed("/activity")["items"]}, {"p1", "p2"})
        add_signed_in_person(self.db_path, login="eve", administrator=False)
        eve = self.store.get_person_by_login("eve")
        seen = Services(self.store, person=eve).activity.list_activity()
        self.assertEqual((seen["items"], seen["total"]), ([], 0))

    def test_what_a_person_decides_of_a_finding_names_them_and_why(self) -> None:
        self.project("p1")
        add_signed_in_person(self.db_path, login="ana")
        person = Mutations(self.store, via="dashboard", actor=person_actor(self.store.get_person_by_login("ana").id))
        project = self.store.get_project("p1")
        finding = person.report_finding(project, title="An empty line", severity="S2").finding
        person.decline_finding(finding, "P-1 already fixed it")
        declined, reported = self.feed("/projects/p1/activity?part=findings")["items"]
        self.assertEqual((declined["kind"], declined["actor"], declined["detail"]),
                         ("finding.declined", "ana", "P-1 already fixed it"))
        self.assertEqual((reported["kind"], reported["finding_key"]), ("finding.reported", finding.finding_key))
        self.assertEqual(len(self.feed("/projects/p1/activity?by=ana&part=findings")["items"]), 2)

    def test_what_a_person_does_to_a_task_that_never_ran_is_one_row_with_their_name(self) -> None:
        self.project("p1")
        self.sprint("s1", "p1", "Sprint 1", "active", started_at="2026-01-01T00:00:00Z")
        self.task("t1", "s1", "p1", task_key="P-1")
        add_signed_in_person(self.db_path, login="ana")
        person = Mutations(self.store, via="dashboard", actor=person_actor(self.store.get_person_by_login("ana").id))
        person.block_task(self.store.get_task("t1"), "waits for the design")
        # The run that holds the block's event is there, and is no row of its own.
        self.assertEqual([run.agent_backend for run in self.store.list_runs(task_id="t1")], ["dashboard"])
        body = self.feed("/projects/p1/activity?part=tasks&part=steps")
        self.assertEqual(
            [(i["kind"], i["actor"], i["detail"]) for i in body["items"] if i["kind"] != "task_filed"],
            [("human.task_blocked", "ana", "waits for the design")],
        )
        # The sprint's own Activity says the same, once.
        person.unblock_task(self.store.get_task("t1"))
        items = self.feed("/sprints/s1/activity")["items"]
        self.assertEqual([(i["source"], i["outcome"], i["actor"]) for i in items], [("event", "unblocked", "ana"), ("event", "blocked", "ana")])

    def test_who_started_a_sprint_is_on_its_row(self) -> None:
        self.project("p1")
        self.sprint("s1", "p1", "Sprint 1")
        self.task("t1", "s1", "p1")
        add_signed_in_person(self.db_path, login="ana")
        person = Mutations(self.store, via="dashboard", actor=person_actor(self.store.get_person_by_login("ana").id))
        person.transition_sprint(self.store.get_sprint("s1"), "active")
        [started] = [i for i in self.feed("/projects/p1/activity")["items"] if i["kind"] == "sprint_started"]
        self.assertEqual(started["actor"], "ana")


class MachineTests(ActivityCase):
    def test_the_server_and_the_workers_with_what_each_runs(self) -> None:
        self.seed()
        worker, _ = _enrolled(self.store, "studio")
        _enrolled(self.store, "elsewhere", project_ids=["p2"])
        self.run_of("r-here", "t1", "2026-01-03T00:00:00Z", status="running", outcome=None, completed_at=None)
        self.task("t3", "s1", "p1", "in_progress", task_key="P-3", workflow_current_step="develop")
        self.run_of("r-there", "t3", "2026-01-03T00:00:00Z", status="running", outcome=None, completed_at=None)
        self.store.queue_worker_step(WorkerStep(id="ws-1", project_id="p1", task_id="t3", backend="claude_code"))
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE worker_steps SET state = 'running', worker_id = %s WHERE id = 'ws-1'", (worker.id,)
            )
        server, studio = self.feed("/projects/p1/machines")["machines"]
        self.assertEqual((server["kind"], server["name"], [s["task_key"] for s in server["steps"]]), ("server", None, ["P-1"]))
        self.assertEqual((studio["name"], [(s["task_key"], s["step"]) for s in studio["steps"]]), ("studio", [("P-3", "develop")]))
        self.assertEqual([m["name"] for m in self.feed("/machines")["machines"]], [None, "elsewhere", "studio"])
        # What the server runs for a project the reader does not see is counted, without its name.
        add_signed_in_person(self.db_path, login="eve", administrator=False)
        seen = Services(self.store, person=self.store.get_person_by_login("eve")).machines.list_machines()["machines"][0]
        self.assertEqual([(s["task_id"], s["project_id"], s["step"]) for s in seen["steps"]], [(None, None, None)])
        # The sprint's list says on which machine the step runs, and since when.
        rows = {row["id"]: row for row in self.feed("/sprints/s1/tasks")["tasks"]}
        where = {"role": self.store.get_run("r-there").role_id, "started_at": "2026-01-03T00:00:00Z",
                 "worker": "studio", "worker_seen_at": worker.last_seen_at, "queued": None}
        self.assertEqual(rows["t3"]["running"], {**where, "last": None, "said": None})
        # Projects says the same of the tasks that run, without what an agent did or said.
        entry = next(p for p in self.feed("/workspace")["projects"] if p["id"] == "p1")
        listed = {task["task_key"]: task for task in entry["active_sprint"]["running_tasks"]}
        self.assertEqual(sorted(listed), ["P-1", "P-3"])
        self.assertEqual((listed["P-3"]["running"], listed["P-3"]["workflow_current_step"]), (where, "develop"))

    def test_what_a_running_step_did_last_and_since_when_a_task_waits(self) -> None:
        self.seed()
        self.task("t3", "s1", "p1", "in_progress", task_key="P-3", workflow_current_step="develop")
        self.task("t4", "s1", "p1", "in_progress", task_key="P-4", workflow_current_step="test")
        self.run_of("r-now", "t3", "2026-01-03T00:00:00Z", status="running", outcome=None, completed_at=None)
        self.run_of("r-before", "t4", "2026-01-03T01:00:00Z")
        for number, (kind, payload) in enumerate(
            [("agent.message", {"text": "Reading the store."}), ("agent.file_change", {"tool": "Edit", "path": "/srv/p/.foreman/worktrees/P-3/a/b.py"}),
             ("agent.command", {"command": "pytest"})]
        ):
            self.store.save_event(
                Event(id=f"e-{number}", run_id="r-now", task_id="t3", project_id="p1", event_type=kind,
                      timestamp=f"2026-01-03T00:00:0{number}Z", payload=payload)
            )
        rows = {row["id"]: row for row in self.feed("/sprints/s1/tasks")["tasks"]}
        self.assertEqual(rows["t3"]["running"]["last"], {"kind": "agent.file_change", "tool": "Edit", "path": "a/b.py"})
        # What its agent said last stays, though it wrote a file since.
        self.assertEqual(rows["t3"]["running"]["said"], {"text": "Reading the store.", "at": "2026-01-03T00:00:00Z"})
        self.assertEqual(self.feed("/tasks/t3")["running"]["said"]["text"], "Reading the store.")
        self.assertIsNone(rows["t3"]["waits_since"])
        self.assertIsNone(rows["t4"]["running"])
        self.assertEqual(rows["t4"]["waits_since"], "2026-01-03T01:00:00Z")


    def test_an_agents_long_message_is_cut_with_a_sign_and_an_empty_one_is_none(self) -> None:
        def event(text: str) -> dict:
            return {"event_type": "agent.message", "timestamp": "2026-01-03T00:00:00Z", "payload_json": json.dumps({"text": text})}

        self.assertEqual(said_event(event("\nDone.\n\nNext, the page. ")), {"text": "Done.\n\nNext, the page.", "at": "2026-01-03T00:00:00Z"})
        long = said_event(event("a" * (SAID_CAP + 1)))
        self.assertEqual((len(long["text"]), long["text"][-2:]), (SAID_CAP + 1, "a…"))
        self.assertIsNone(said_event(event("  ")))


class SpendTests(ActivityCase):
    def test_what_was_spent_since_each_moment(self) -> None:
        self.seed()
        body = self.feed("/spend?since=2026-01-02T02:30:00Z&since=2026-01-01T00:00:00Z")
        self.assertEqual([entry["cost_usd"] for entry in body["spend"]], [1.0, 3.0])
        self.assertEqual(self.get("/api/v1/spend?since=soon").status_code, 400)


class DefaultBranchTests(ActivityCase):
    """Tests of the merged branch count for the default branch only when the merge has their very files."""

    def setUp(self) -> None:
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._temp.name = temp.name  # the project's repository
        self.repo = Path(temp.name)
        _git(self.repo, "init", "-q")
        _git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        self.commit("a.txt")
        self.project("p1")
        self.sprint("s1", "p1", "Sprint 1", "active")
        self.task("t1", "s1", "p1", "done", task_key="P-1")

    def commit(self, name: str) -> str:
        (self.repo / name).write_text(name)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-qm", name)
        return _git(self.repo, "rev-parse", "HEAD")

    def merge(self, *, exit_code: int = 0, behind: bool = False) -> str:
        """A tested branch that landed; ``behind``, when main went on before the merge."""

        _git(self.repo, "checkout", "-qb", "work")
        head = self.commit("b.txt")
        _git(self.repo, "checkout", "-q", "main")
        if behind:
            self.commit("c.txt")
        _git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "work")
        landed = _git(self.repo, "rev-parse", "HEAD")
        project, task = self.store.get_project("p1"), self.store.get_task("t1")
        facts = [
            ("tests.result", {"command": "true", "exit_code": exit_code, "timed_out": False,
                              "counts": {"tests": 3, "passed": 2, "failed": 0, "skipped": 1}}, head),
            ("merge.landed", {"sha": landed, "target": "main", "target_before": head, "branch_head": head,
                              "commits": []}, landed),
        ]
        self.store.record_facts([
            make_fact(project_id=project.id, owner_id=task.id, name=name, value=value, level=ENGINE_RAN,
                      actor="foreman", subject=subject)
            for name, value, subject in facts
        ])
        return landed

    def known(self) -> dict | None:
        body = self.feed("/projects/p1/default-branch")
        self.assertEqual(body["branch"], "main")
        return body["tests"]

    def test_nothing_is_said_when_nothing_is_known(self) -> None:
        self.assertIsNone(self.known())

    def test_a_merge_with_the_tested_files_passed_and_later_commits_are_counted(self) -> None:
        landed = self.merge()
        tests = self.known()
        self.assertEqual((tests["commit"], tests["passed"], tests["commits_since"]), (landed, True, 0))
        self.assertEqual((tests["task_key"], tests["counts"]["passed"]), ("P-1", 2))
        self.commit("later.txt")
        self.assertEqual(self.known()["commits_since"], 1)

    def test_a_failure_is_said(self) -> None:
        self.merge(exit_code=1)
        self.assertFalse(self.known()["passed"])

    def test_tests_of_other_files_say_nothing_of_the_branch(self) -> None:
        self.merge(behind=True)
        self.assertIsNone(self.known())


class NeedsYouFindingTests(ActivityCase):
    def test_the_findings_to_decide_name_the_most_severe_one(self) -> None:
        self.project("p1")
        add_signed_in_person(self.db_path, login="ana")
        person = Mutations(self.store, via="dashboard", actor=person_actor(self.store.get_person_by_login("ana").id))
        project = self.store.get_project("p1")
        person.report_finding(project, title="Later", severity="S2")
        worst = person.report_finding(project, title="It loses data", severity="S1").finding
        [item] = self.feed("/projects/p1/needs-you")["items"]
        self.assertEqual((item["kind"], item["count"]), ("decide_findings", 2))
        self.assertEqual(
            item["finding"],
            {"id": worst.id, "finding_key": worst.finding_key, "title": "It loses data", "severity": "S1"},
        )


del ActivityCase, WorkspaceApiCase  # their tests are their own modules'

if __name__ == "__main__":
    unittest.main()

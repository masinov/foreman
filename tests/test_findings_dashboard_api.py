"""API and service tests for FOR-132: Findings tab, Needs you line, and task findings."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timezone

import httpx

from foreman.domain.models import Event, Project, Run, Sprint
from foreman.mutations import Mutations
from foreman.services.sprints import SprintService
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class FindingsDashboardApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = self.new_database()
        self.store = ForemanStore(self.db_path)
        self.store.initialize()
        self.project = Project(
            id="p1",
            name="Foreman",
            repo_path=self.tmp.name,
            default_branch="main",
            workflow_id="development",
        )
        self.store.save_project(self.project)
        self.store.save_sprint(Sprint(id="p1-backlog", project_id="p1", title="Backlog", kind="backlog"))
        self.person = Mutations(self.store, via="cli", actor="mario")
        self.app = signed_in_dashboard_app(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def go() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, "/api/v1" + path, **kwargs)

        return asyncio.run(go())

    def _merge(self, task_id: str, merged_at: str = "2026-11-28T10:00:00+00:00") -> None:
        run = Run(
            id=f"run-{task_id}-merge",
            task_id=task_id,
            project_id="p1",
            role_id="_builtin:merge",
            workflow_step="merge",
            agent_backend="builtin",
            status="completed",
            created_at=merged_at,
            started_at=merged_at,
            completed_at=merged_at,
        )
        self.store.save_run(run)
        self.store.save_event(
            Event(
                id=f"evt-{task_id}-merge",
                run_id=run.id,
                task_id=task_id,
                project_id="p1",
                event_type="engine.merge",
                role_id="_builtin:merge",
                timestamp=merged_at,
                payload={"sha": "abc1234", "target_before": "0001111"},
            )
        )
        task = self.store.get_task(task_id)
        assert task is not None
        task.status = "done"
        self.store.save_task(task)
        self.store.mark_review_collected(
            "p1", task.task_key, at=merged_at, reported=0, sighted=0
        )

    def test_findings_order_only_escapes_and_can_decide(self) -> None:
        intro = self.person.file_task(self.project, title="Earlier feature").task
        self._merge(intro.id, "2026-11-20T10:00:00+00:00")

        low_open = self.person.report_finding(self.project, title="Low open nit", severity="S4").finding
        decided_s1 = self.person.report_finding(self.project, title="Decided critical", severity="S1").finding
        self.person.decline_finding(decided_s1, "duplicate environment issue")
        escape_s2 = self.person.report_finding(
            self.project,
            title="Escaped regression",
            severity="S2",
            introduced_by=intro.task_key,
            missed_by="tests",
            missing_check="Add regression test.",
        ).finding
        crit_open = self.person.report_finding(self.project, title="Open crash", severity="S1").finding

        listing = self.call("GET", "/projects/p1/findings").json()
        self.assertTrue(listing["can_decide"])
        # Open findings come before decided ones, ordered S1 -> S2 -> S4.
        self.assertEqual(
            [item["finding_key"] for item in listing["findings"]],
            [crit_open.finding_key, escape_s2.finding_key, low_open.finding_key, decided_s1.finding_key],
        )

        escapes_only = self.call("GET", "/projects/p1/findings?only_escapes=true").json()
        self.assertEqual([item["finding_key"] for item in escapes_only["findings"]], [escape_s2.finding_key])

        detail = self.call("GET", f"/projects/p1/findings/{crit_open.finding_key}").json()
        self.assertTrue(detail["can_decide"])

    def test_a_brief_list_leaves_out_the_long_texts_and_counts_what_waits(self) -> None:
        report = self.person.report_finding
        report(self.project, title="One", severity="S1", detail="Long.", evidence="Output.")
        report(self.project, title="Two", severity="S2")
        report(self.project, title="Three", severity="S3")
        declined = report(self.project, title="Four", severity="S1").finding
        self.person.decline_finding(declined, "no")

        full = self.call("GET", "/projects/p1/findings").json()
        self.assertEqual(full["to_decide"], {"first": 2, "later": 1})
        self.assertEqual((full["findings"][0]["detail"], full["findings"][0]["evidence"]), ("Long.", "Output."))

        brief = self.call("GET", "/projects/p1/findings?brief=true&severity=S1&limit=1").json()
        # The counts are of every match, not of the page.
        self.assertEqual((brief["to_decide"], brief["total"]), ({"first": 1, "later": 0}, 2))
        full_row = {k: v for k, v in full["findings"][0].items() if k not in ("detail", "evidence")}
        self.assertEqual(brief["findings"], [full_row])

    def test_needs_you_and_workspace_counts_s1_s2_only(self) -> None:
        # S3 and S4 open findings never show in Needs you, but open_findings counts all open.
        self.person.report_finding(self.project, title="Minor wording", severity="S3")
        self.person.report_finding(self.project, title="Tiny nit", severity="S4")
        ws = self.call("GET", "/workspace").json()
        self.assertEqual(ws["projects"][0]["open_findings"], 2)
        self.assertEqual(ws["projects"][0]["needs_you"], 0)
        self.assertEqual(ws["projects"][0]["backlog_needs_you"], 0)
        self.assertEqual(self.call("GET", "/needs-you").json()["items"], [])
        self.assertEqual(self.call("GET", "/projects/p1/needs-you").json()["items"], [])

        # Add one S1 and one S2 -> one line in Needs you with count=2.
        f1 = self.person.report_finding(self.project, title="Crash on empty input", severity="S1").finding
        f2 = self.person.report_finding(self.project, title="Wrong exit status", severity="S2").finding
        ws = self.call("GET", "/workspace").json()
        self.assertEqual(ws["projects"][0]["open_findings"], 4)
        self.assertEqual(ws["projects"][0]["needs_you"], 1)
        # One line of Needs you, two findings to decide on the backlog's page.
        self.assertEqual(ws["projects"][0]["backlog_needs_you"], 2)
        # They are on the tab Findings, not on the backlog's tasks.
        self.assertEqual(ws["projects"][0]["findings_to_decide"], 2)
        self.assertEqual(ws["projects"][0]["requests_to_answer"], 0)

        all_ny = self.call("GET", "/needs-you").json()["items"]
        proj_ny = self.call("GET", "/projects/p1/needs-you").json()["items"]
        self.assertEqual(len(all_ny), 1)
        self.assertEqual(len(proj_ny), 1)
        self.assertEqual(all_ny[0]["kind"], "decide_findings")
        self.assertEqual(all_ny[0]["count"], 2)
        self.assertEqual(all_ny[0]["project_id"], "p1")

        # Deciding both S1 and S2 clears the Needs you line while S3/S4 stay open.
        self.person.accept_findings([f1, f2])
        self.assertEqual(self.call("GET", "/needs-you").json()["items"], [])

    def test_task_detail_includes_fixed_and_reported_findings_and_stream_has_finding_id(self) -> None:
        work_task = self.person.file_task(self.project, title="Implement parser").task
        reported = self.person.report_finding(
            self.project,
            title="Unrelated memory leak",
            severity="S2",
            found_task=work_task,
        ).finding
        self.person.report_finding(
            self.project,
            title="Unrelated memory leak",
            severity="S2",
            found_task=work_task,
        )
        fix_task = self.person.accept_findings([reported]).task

        reported_task_detail = self.call("GET", f"/tasks/{work_task.id}").json()
        self.assertEqual(reported_task_detail["findings"], [])
        self.assertEqual(len(reported_task_detail["reported_findings"]), 1)
        self.assertEqual(reported_task_detail["reported_findings"][0]["finding_key"], reported.finding_key)
        self.assertEqual(reported_task_detail["reported_findings"][0]["sightings"], 1)
        self.assertEqual(reported_task_detail["reported_findings"][0]["state_words"], "being fixed")

        fix_task_detail = self.call("GET", f"/tasks/{fix_task.id}").json()
        self.assertEqual(len(fix_task_detail["findings"]), 1)
        self.assertEqual(fix_task_detail["findings"][0]["finding_key"], reported.finding_key)
        self.assertEqual(fix_task_detail["findings"][0]["state_words"], "being fixed")
        self.assertEqual(fix_task_detail["reported_findings"], [])

        stream_msgs = SprintService(self.store).list_project_stream_messages("p1")
        finding_events = [m["payload"]["event"] for m in stream_msgs if m["payload"]["event"].get("finding_id")]
        self.assertTrue(any(e["finding_id"] == reported.id for e in finding_events))

"""Agents report findings as they work, and reviews' small findings are collected at the merge (ADR-0045 section 2)."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from foreman.definitions.roles import (
    FINDING_SIGNAL_NOTE,
    default_roles_dir,
    load_roles,
    render_prompt,
    signal_format_doc,
)
from foreman.domain.findings import (
    FIELD_LIMITS,
    collectable_verdicts,
    repo_relative_path,
    review_title,
)
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.engine.review_findings import COLLECTED_EVENT, FAILED_EVENT, ReviewFindings
from foreman.history.records import RunRecords
from foreman.mutations import MutationError, Mutations
from foreman.mutations.findings import FindingMutations
from foreman.notifications.delivery import NotificationDispatcher
from foreman.repo.worktrees import worktree_root
from foreman.runner.base import AgentEvent
from foreman.runner.signals import extract_signal_events
from foreman.store import ForemanStore

from engine_support import DEV_REPORT, SEEDED_CRITERIA, OrchestratorTestCase, ScriptedNativeRunner, scripted_review


def finding_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "title": "The retention pass never prunes sandboxes",
        "severity": "S3",
        "detail": "remove_stale_sandboxes is skipped when the project has no runs.",
        "evidence": "Read foreman/engine/retention.py; ran the retention tests.",
        "path": "foreman/engine/retention.py:40",
    }
    payload.update(overrides)
    return {key: value for key, value in payload.items() if value is not None}


def signal_line(payload: dict[str, object]) -> str:
    return "FOREMAN_SIGNAL: " + json.dumps({"type": "finding", **payload})


def verdict(decision: str, findings: list[tuple[str, str]]) -> str:
    """A reviewer's final message: its verdict record, then its decision."""

    record = {
        "criteria": [
            {
                "criterion": SEEDED_CRITERIA, "status": "judgement", "evidence": "scripted",
                "ran": [], "read": [], "from_report": False,
            }
        ],
        "findings": [{"severity": severity, "finding": text} for severity, text in findings],
    }
    return "```foreman-record\n" + json.dumps(record) + "\n```\n" + decision


def message(text: str) -> AgentEvent:
    return AgentEvent("agent.message", payload={"text": text, "phase": "result"})


def completed(session: str = "s") -> AgentEvent:
    return AgentEvent("agent.completed", payload={"session_id": session, "cost_usd": 0.0})


# ── the signal as an agent writes it ──────────────────────────────────────


class FindingSignalParsingTests(unittest.TestCase):
    def parse(self, payload: dict[str, object]) -> AgentEvent:
        _, events = extract_signal_events(signal_line(payload))
        (event,) = events
        return event

    def test_a_good_signal_is_a_finding_signal(self) -> None:
        event = self.parse(finding_payload())
        self.assertEqual(event.event_type, "signal.finding")
        self.assertEqual(event.payload["severity"], "S3")
        self.assertNotIn("type", event.payload)
        # The path is optional.
        self.assertEqual(self.parse(finding_payload(path=None)).event_type, "signal.finding")

    def test_a_malformed_signal_is_invalid_and_says_why(self) -> None:
        cases = {
            "missing title": (finding_payload(title=None), "'title'"),
            "invisible title": (finding_payload(title="​ \t"), "nothing visible"),
            "no detail": (finding_payload(detail=""), "'detail'"),
            "no evidence": (finding_payload(evidence=None), "'evidence'"),
            "bad severity": (finding_payload(severity="S5"), "severity"),
            "not text": (finding_payload(title=["a"]), "must be text"),
            "path not text": (finding_payload(path=12), "must be text"),
        }
        for name, (payload, words) in cases.items():
            with self.subTest(name):
                event = self.parse(payload)
                self.assertEqual(event.event_type, "signal.invalid")
                self.assertEqual(event.payload["signal"], "finding")
                self.assertIn(words, event.payload["reason"])

    def test_each_text_field_has_a_limit_that_the_signal_names(self) -> None:
        self.assertEqual(FIELD_LIMITS, {"title": 300, "path": 500, "detail": 20_000, "evidence": 20_000})
        for field, limit in FIELD_LIMITS.items():
            with self.subTest(field):
                at_limit = self.parse(finding_payload(**{field: "x" * limit}))
                self.assertEqual(at_limit.event_type, "signal.finding")
                past = self.parse(finding_payload(**{field: "x" * (limit + 1)}))
                self.assertEqual(past.event_type, "signal.invalid")
                self.assertIn(f"'{field}'", past.payload["reason"])
                self.assertIn(f"the limit is {limit}", past.payload["reason"])

    def test_the_generated_signal_documentation_lists_the_signal(self) -> None:
        text = signal_format_doc(("progress", "blocker", "finding"))
        self.assertIn('"type": "finding"', text)
        self.assertIn(FINDING_SIGNAL_NOTE, text)
        self.assertNotIn("task_created", text.split("\n\n")[0])
        self.assertNotIn('"type": "finding"', signal_format_doc(("progress",)))


# ── what the shipped roles are told ───────────────────────────────────────


class ShippedPromptTests(unittest.TestCase):
    def test_every_shipped_agent_role_may_report_and_is_told_which_report_to_use(self) -> None:
        roles = load_roles(default_roles_dir())
        self.assertEqual(
            {role_id for role_id, role in roles.items() if "finding" in role.signals},
            set(roles),
        )
        own_change = {
            "developer": "in this task's own change: fix it in this task; do not report it",
            "planner": "make it a criterion and a check of this\n    task's plan; do not report it",
            "code_reviewer": "a defect in it goes\nin the verdict",
            "frontier_reviewer": "a defect in it goes\nin the verdict",
            "security_reviewer": "a defect in it goes\nin the verdict",
            "triage_reviewer": "a defect in it goes\nin the verdict",
        }
        self.assertEqual(set(own_change), set(roles))
        for role_id, role in roles.items():
            with self.subTest(role_id):
                prompt = render_prompt(role, {})
                self.assertIn('"type": "finding"', prompt)
                self.assertIn(FINDING_SIGNAL_NOTE, prompt)
                self.assertIn(own_change[role_id], prompt)
                if "task_created" in role.signals:
                    self.assertIn("Work that is not a defect is a task (task_created)", prompt)
                else:
                    self.assertIn("not a reason to deny or steer", prompt)

    def test_a_role_that_names_its_signals_without_finding_is_told_nothing_of_it(self) -> None:
        roles = load_roles(default_roles_dir())
        narrowed = replace(roles["code_reviewer"], signals=("progress", "blocker"))
        self.assertNotIn('"type": "finding"', render_prompt(narrowed, {}))


# ── paths, whichever checkout they come from ──────────────────────────────


class RepoRelativePathTests(unittest.TestCase):
    def test_the_three_checkouts_name_the_same_file(self) -> None:
        repo, root = "/w/repo", "/w/repo/.foreman/worktrees"
        for path in (
            "/w/repo/pkg/mod.py:3",
            "/w/repo/.foreman/worktrees/FOR-7/pkg/mod.py:3",
            "/w/repo/.foreman/worktrees/sandbox-FOR-7/pkg/mod.py:3",
            "pkg/mod.py:3",
            "./pkg/mod.py:3",
        ):
            with self.subTest(path):
                self.assertEqual(repo_relative_path(path, repo=repo, worktree_root=root), ("pkg/mod.py:3", True))

    def test_a_path_outside_the_repository_is_not_a_path(self) -> None:
        for path in ("/etc/passwd", "~/notes.txt", "../other/x.py", "/w/repo/../x.py", "/w/repo/.foreman/worktrees/FOR-7"):
            with self.subTest(path):
                self.assertEqual(repo_relative_path(path, repo="/w/repo", worktree_root="/w/repo/.foreman/worktrees"), (None, False))
        self.assertEqual(repo_relative_path(None, repo="/w/repo"), (None, True))


# ── the engine records what an agent reports ──────────────────────────────


class FindingSignalEngineTests(OrchestratorTestCase):
    def setUp(self) -> None:
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project, _, self.task = self.seed_project(self.store, repo_path=self.repo_path)

    def work(self, tree: Path) -> None:
        self.write_text(tree / "feature.txt", "x\n")
        self.write_text(tree / "ready.txt", "ready\n")
        self.commit_all(tree, "feat: slice")

    def run_project(self, developer_events, reviewer_events, *, roles=None) -> ScriptedNativeRunner:
        def developer(config):
            self.work(Path(config.working_dir))
            return (*developer_events, message("Did it.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))

        def reviewer(config):
            return (*reviewer_events, *scripted_review(config, verdict("APPROVE", [])), completed("rev"))

        runner = ScriptedNativeRunner({1: developer, 2: reviewer})
        ForemanOrchestrator(
            self.store, roles=roles or self.roles, workflows=self.workflows, agent_runners={"claude_code": runner}
        ).run_project(self.project.id)
        return runner

    def run_of(self, step: str) -> Run:
        (run,) = [r for r in self.store.list_runs(task_id=self.task.id) if r.workflow_step == step]
        return run

    def events(self, event_type: str) -> list[Event]:
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == event_type]

    def test_a_good_signal_becomes_a_finding_with_its_task_run_and_commit(self) -> None:
        good = AgentEvent("signal.finding", payload=finding_payload())
        bad = AgentEvent("signal.invalid", payload={"signal": "finding", "reason": "the finding's 'title' is 301 characters long; the limit is 300"})
        from_review = AgentEvent("signal.finding", payload=finding_payload(
            title="The sandbox keeps its temp folder", severity="S4",
            path=f"{worktree_root(self.project)}/sandbox-FOR-1/foreman/repo/worktrees.py#L12",
        ))
        self.run_project((good, good, bad), (from_review,))

        task = self.store.get_task(self.task.id)
        assert task is not None
        self.assertEqual(task.status, "done")  # the step carried on
        findings = sorted(self.store.list_findings(self.project.id), key=lambda f: f.finding_key)
        self.assertEqual(len(findings), 2)
        developed, reviewed = findings
        develop_run, review_run = self.run_of("develop"), self.run_of("review")
        self.assertEqual(developed.source, "agent")
        self.assertEqual(developed.reported_by, "agent:developer")
        self.assertEqual(developed.found_task_key, task.task_key)
        self.assertEqual(developed.found_run_id, develop_run.id)
        # The branch head when the signal came: the developer's commit.
        self.assertEqual(developed.found_commit, develop_run.commit_sha)
        self.assertIsNotNone(developed.found_commit)
        self.assertEqual(developed.path, "foreman/engine/retention.py:40")
        # The reviewer in its sandbox reaches the same path, and the path is the repository's.
        self.assertEqual(reviewed.found_run_id, review_run.id)
        self.assertEqual(reviewed.reported_by, "agent:code_reviewer")
        self.assertEqual(reviewed.path, "foreman/repo/worktrees.py#L12")
        self.assertEqual(reviewed.found_commit, review_run.commit_sha)
        # The same signal twice in a stream is one finding, with no sighting.
        self.assertEqual(self.store.sighting_counts([developed.id]), {})
        reported = self.events("engine.finding_reported")
        self.assertEqual([e.payload["finding_key"] for e in reported], [developed.finding_key, reviewed.finding_key])
        self.assertEqual(reported[0].run_id, develop_run.id)
        # The malformed one is recorded, as it came.
        (invalid,) = self.events("signal.invalid")
        self.assertIn("the limit is 300", invalid.payload["reason"])

    def test_a_role_that_may_not_send_it_is_refused_and_the_step_carries_on(self) -> None:
        roles = dict(self.roles)
        roles["developer"] = replace(roles["developer"], signals=("task_created", "progress", "blocker"))
        self.run_project((AgentEvent("signal.finding", payload=finding_payload()),), (), roles=roles)
        self.assertEqual(self.store.get_task(self.task.id).status, "done")
        self.assertEqual(self.store.list_findings(self.project.id), [])
        (rejected,) = self.events("signal.rejected")
        self.assertEqual(rejected.payload["signal"], "finding")
        self.assertIn("may not emit finding", rejected.payload["reason"])

    def handler_and_run(self, step: str = "develop", role_id: str = "developer"):
        orchestrator = ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows)
        self.git(self.repo_path, "branch", "feat/task-1")
        self.task.branch_name = "feat/task-1"
        self.store.save_task(self.task)
        task = self.store.get_task(self.task.id)
        run = orchestrator.records.create_running_run(task, role_id=role_id, workflow_step=step, agent_backend="claude_code")
        return orchestrator.signals, run, task

    def apply(self, signals, run, task, payload, role_id="developer") -> None:
        signals.persist_agent_event(
            run, task, self.project, role_id, AgentEventRecord("signal.finding", payload=payload)
        )

    def test_a_signal_seen_again_by_a_retried_step_is_one_finding(self) -> None:
        signals, first, task = self.handler_and_run()
        self.apply(signals, first, task, finding_payload())
        # The step is retried (an infrastructure retry, a resumed session) in a new run.
        retried = ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows).records.create_running_run(
            task, role_id="developer", workflow_step="develop", agent_backend="claude_code"
        )
        self.apply(signals, retried, task, finding_payload())
        (finding,) = self.store.list_findings(self.project.id)
        self.assertEqual(finding.found_run_id, first.id)
        self.assertEqual(self.store.sighting_counts([finding.id]), {})
        self.assertEqual(len(self.events("engine.finding_reported")), 1)
        self.assertEqual(self.events("engine.finding_sighted"), [])
        # Another step reporting the same defect is a sighting on it.
        review = ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows).records.create_running_run(
            task, role_id="code_reviewer", workflow_step="review", agent_backend="claude_code"
        )
        self.apply(signals, review, task, finding_payload(), role_id="code_reviewer")
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)
        self.assertEqual(self.store.sighting_counts([finding.id]), {finding.id: 1})
        (sighted,) = self.events("engine.finding_sighted")
        self.assertEqual(sighted.payload["finding_key"], finding.finding_key)

    def test_the_three_checkouts_report_one_finding(self) -> None:
        signals, run, task = self.handler_and_run()
        root = worktree_root(self.project)
        for where in (self.repo_path, root / "FOR-1", root / "sandbox-FOR-1"):
            self.apply(signals, run, task, finding_payload(path=f"{where}/pkg/mod.py:3"))
        (finding,) = self.store.list_findings(self.project.id)
        self.assertEqual(finding.path, "pkg/mod.py:3")
        self.assertEqual(self.store.sighting_counts([finding.id]), {finding.id: 2})

    def test_a_path_outside_the_repository_is_kept_in_the_detail(self) -> None:
        signals, run, task = self.handler_and_run()
        self.apply(signals, run, task, finding_payload(path="/etc/foreman/config.toml"))
        (finding,) = self.store.list_findings(self.project.id)
        self.assertIsNone(finding.path)
        self.assertIn("outside the repository: /etc/foreman/config.toml", finding.detail)

    def test_a_report_the_mutation_refuses_is_recorded_and_the_step_carries_on(self) -> None:
        signals, run, task = self.handler_and_run()
        # Past the parser (a backend that hands over events itself): the mutation refuses it.
        self.apply(signals, run, task, finding_payload(severity="S9"))
        self.assertEqual(self.store.list_findings(self.project.id), [])
        (rejected,) = self.events("signal.rejected")
        self.assertIn("Unknown severity", rejected.payload["reason"])


class FindingLimitMutationTests(unittest.TestCase):
    def test_every_surface_refuses_a_field_past_its_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ForemanStore(Path(tmp) / "f.db") as store:
            store.initialize()
            project = store.save_project(Project(id="p1", name="P", repo_path=tmp, workflow_id="development"))
            mutations = Mutations(store, via="cli", actor="ada", role="human")
            for field, limit in FIELD_LIMITS.items():
                with self.subTest(field):
                    fields = {"title": "A title", "severity": "S3", field: "y" * (limit + 1)}
                    with self.assertRaises(MutationError) as caught:
                        mutations.report_finding(project, **fields)
                    self.assertIn(f"the limit is {limit}", str(caught.exception))
            self.assertEqual(store.list_findings("p1"), [])


# ── a review's findings, collected at the merge ───────────────────────────


def verdict_run(task: Task, run_id: str, step: str, outcome: str, findings, *, at: str, status: str = "completed", role: str = "code_reviewer") -> Run:
    return Run(
        id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
        agent_backend="claude_code", status=status, outcome=outcome, commit_sha=f"c-{run_id}",
        record={"kind": "review_verdict", "fields": {
            "criteria": [], "findings": [{"severity": s, "finding": t} for s, t in findings]}},
        created_at=at,
    )


class CollectableVerdictTests(unittest.TestCase):
    def test_only_the_verdict_each_step_stands_on_is_used_where_it_approved(self) -> None:
        task = Task(id="t", sprint_id="s", project_id="p", title="T", created_at="2026-11-01T00:00:00Z")
        runs = [
            verdict_run(task, "old", "review", "approve", [("S3", "a")], at="2026-11-02T00:00:00Z"),
            verdict_run(task, "new", "review", "approve", [("S3", "b")], at="2026-11-03T00:00:00Z"),
            # Failed: not a verdict, and supersedes nothing.
            verdict_run(task, "fail", "review", "error", [], at="2026-11-04T00:00:00Z", status="failed"),
            verdict_run(task, "ok2", "security", "approve", [("S4", "c")], at="2026-11-02T00:00:00Z", role="security_reviewer"),
            # A later deny of the security step does not cancel its approval (ADR-0045 section 2).
            verdict_run(task, "deny", "security", "deny", [("S2", "d")], at="2026-11-03T00:00:00Z", role="security_reviewer"),
            verdict_run(task, "esc", "triage", "escalate", [("S3", "e")], at="2026-11-03T00:00:00Z", role="triage_reviewer"),
            # After the merge: not what merged.
            verdict_run(task, "after", "review", "approve", [("S3", "f")], at="2026-11-09T00:00:00Z"),
            # Before the task was made: a deleted task's, which had its id.
            verdict_run(task, "before", "other", "approve", [("S3", "g")], at="2026-10-01T00:00:00Z"),
        ]
        chosen = collectable_verdicts(runs, merged_at="2026-11-05T00:00:00Z", task_created_at=task.created_at)
        self.assertEqual([run.id for run in chosen], ["new", "ok2"])
        steered = [*runs[:2], verdict_run(task, "steer", "review", "steer", [("S2", "x")], at="2026-11-04T00:00:00Z")]
        self.assertEqual([r.id for r in collectable_verdicts(steered, merged_at="2026-11-05T00:00:00Z")], ["new"])
        # Work redone after the approval is not asked about: an outdated finding costs one decline.
        redone = Run(id="dev", task_id="t", project_id="p", role_id="developer", workflow_step="develop",
                     agent_backend="claude_code", status="completed", outcome="done",
                     created_at="2026-11-04T01:00:00Z", completed_at="2026-11-04T02:00:00Z")
        self.assertEqual(
            [r.id for r in collectable_verdicts([*steered, redone], merged_at="2026-11-05T00:00:00Z")], ["new"])

    def test_a_long_first_line_is_cut_to_the_title_limit(self) -> None:
        title = review_title("- " + "word " * 200 + "\nmore")
        self.assertEqual(len(title), FIELD_LIMITS["title"])
        self.assertTrue(title.endswith("…"))
        self.assertTrue(title.startswith("word word"))


class ReviewCollectionStoreTests(unittest.TestCase):
    """The collecting at the mutation and engine seams, without a workflow."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ForemanStore(Path(tmp.name) / "f.db")
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.store.save_project(Project(id="p1", name="P", repo_path=tmp.name, workflow_id="development"))
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.records = RunRecords(self.store, NotificationDispatcher(self.store))
        self.collector = ReviewFindings(self.store, self.records)

    def task_with_review(self, task_id: str, title: str, findings, *, at: str) -> Task:
        task = self.store.save_task(Task(id=task_id, sprint_id="s1", project_id="p1", title=title, created_at=at))
        self.store.save_run(verdict_run(task, f"{task_id}-{task.task_key}-review", "review", "approve", findings, at=at))
        return task

    def merge(self, task: Task, event_id: str, at: str) -> None:
        run = Run(id=f"{event_id}-run", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed", outcome="success", created_at=at)
        self.store.save_run(run)
        self.store.save_event(Event(id=event_id, run_id=run.id, task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp=at, payload={"sha": "m"}))

    def test_a_deleted_task_whose_title_is_used_again_collects_only_its_own(self) -> None:
        first = self.task_with_review("same", "Same title", [("S3", "From the first task")], at="2026-11-01T00:00:00Z")
        self.merge(first, "e1", "2026-11-02T00:00:00Z")
        (made,) = self.collector.collect(self.project, first.task_key).results
        self.assertEqual(made.finding.found_task_key, first.task_key)
        self.store.delete_task(first.id)

        second = self.task_with_review("same", "Same title", [("S4", "From the second task")], at="2026-11-03T00:00:00Z")
        self.assertEqual(second.id, first.id)
        self.assertNotEqual(second.task_key, first.task_key)
        self.merge(second, "e2", "2026-11-04T00:00:00Z")
        (again,) = self.collector.collect(self.project, second.task_key).results
        self.assertEqual(again.finding.title, "From the second task")
        self.assertEqual(again.finding.found_task_key, second.task_key)
        self.assertFalse(again.sighting)
        self.assertEqual(len(self.store.list_findings("p1")), 2)
        # Each key collected once; the first's record outlives its task.
        self.assertIsNotNone(self.store.review_collection("p1", first.task_key).collected_at)
        self.assertIsNone(self.collector.collect(self.project, second.task_key))

    def test_a_second_merge_of_the_task_collects_nothing_more(self) -> None:
        task = self.task_with_review("t", "T", [("S3", "One")], at="2026-11-01T00:00:00Z")
        self.merge(task, "e1", "2026-11-02T00:00:00Z")
        self.collector.collect(self.project, task.task_key)
        self.store.save_run(verdict_run(task, "later", "review", "approve", [("S3", "Two")], at="2026-11-03T00:00:00Z"))
        self.merge(task, "e2", "2026-11-04T00:00:00Z")
        self.assertIsNone(self.collector.collect(self.project, task.task_key))
        self.assertEqual([f.title for f in self.store.list_findings("p1")], ["One"])
        self.assertEqual(self.store.review_collection("p1", task.task_key).merge_event_id, "e1")

    def test_review_text_past_a_limit_is_cut_with_a_note_and_never_lost(self) -> None:
        text = ("A" * 400) + "\n" + ("detail " * 4000)
        task = self.task_with_review("t", "T", [("S3", text)], at="2026-11-01T00:00:00Z")
        self.merge(task, "e1", "2026-11-02T00:00:00Z")
        (made,) = self.collector.collect(self.project, task.task_key).results
        finding = made.finding
        self.assertEqual(len(finding.title), FIELD_LIMITS["title"])
        self.assertEqual(len(finding.detail), FIELD_LIMITS["detail"])
        self.assertTrue(finding.detail.endswith("the review keeps the whole text]"))
        self.assertEqual(finding.source, "review")
        self.assertEqual(finding.reported_by, "code_reviewer")

    def test_a_task_marked_done_by_hand_collects_nothing(self) -> None:
        task = self.task_with_review("t", "T", [("S3", "One")], at="2026-11-01T00:00:00Z")
        task.status = "in_progress"
        self.store.save_task(task)
        Mutations(self.store, via="cli", actor="ada", role="human").complete_task(self.store.get_task(task.id), "Done elsewhere.")
        self.assertEqual(self.store.get_task(task.id).status, "done")
        self.assertIsNone(self.store.review_collection("p1", task.task_key))
        self.assertEqual(self.collector.collect_waiting(self.project), [])
        self.assertEqual(self.store.list_findings("p1"), [])


class ReviewCollectionEngineTests(OrchestratorTestCase):
    """Collecting at the merge, through the engine on a real git branch."""

    def setUp(self) -> None:
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.write_text(self.repo_path / "docs" / "notes.md", "base\n")
        self.commit_all(self.repo_path, "docs: base")
        self.store = ForemanStore(db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()

    def seed(self, workflow_id: str = "development", *, human_merge: bool = False) -> Task:
        project, _, task = self.seed_project(self.store, repo_path=self.repo_path, workflow_id=workflow_id)
        project.settings["completion_guard_enabled"] = False
        if human_merge:
            project.settings["merge_approval"] = "human"
        self.store.save_project(project)
        self.project = project
        return task

    def developer(self, text: str = "branch update\n"):
        def handler(config):
            tree = Path(config.working_dir)
            self.write_text(tree / "docs" / "notes.md", text)
            self.write_text(tree / "ready.txt", "ready\n")
            self.commit_all(tree, "docs: branch update")
            return (message("Did it.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))

        return handler

    def reviewer(self, findings):
        def handler(config):
            return (*scripted_review(config, verdict("APPROVE", findings)), completed("rev"))

        return handler

    def orchestrator(self, runner) -> ForemanOrchestrator:
        return ForemanOrchestrator(
            self.store, roles=self.roles, workflows=self.workflows, agent_runners={"claude_code": runner}
        )

    def titles(self) -> list[str]:
        return sorted(f.title for f in self.store.list_findings(self.project.id))

    def collected_events(self, task: Task) -> list[Event]:
        return [e for e in self.store.list_events(task_id=task.id) if e.event_type == COLLECTED_EVENT]

    def test_two_review_rounds_collect_only_the_last_approvals_s3_and_s4_once(self) -> None:
        task = self.seed(human_merge=True)

        def resolve(config):
            tree = Path(config.working_dir)
            merged = subprocess.run(["git", "merge", "main"], cwd=tree, capture_output=True, text=True, check=False)
            self.assertNotEqual(merged.returncode, 0)
            self.write_text(tree / "docs" / "notes.md", "resolved\n")
            self.commit_all(tree, "docs: resolve the conflict")
            return (message("Resolved.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))

        runner = ScriptedNativeRunner({
            1: self.developer(),
            2: self.reviewer([("S3", "Round one: the loop is quadratic"), ("S4", "Round one: a typo")]),
            3: resolve,
            4: self.reviewer([("S3", "Round two: the lock is held too long"), ("S4", "Round two: a stray print"), ("S3", "Round two: no log")]),
        })
        orchestrator = self.orchestrator(runner)
        orchestrator.run_project(self.project.id)
        self.assertEqual(self.store.get_task(task.id).workflow_current_step, "merge_approval")
        # The default branch moves while the task waits: the merge conflicts.
        self.write_text(self.repo_path / "docs" / "notes.md", "main update\n")
        self.commit_all(self.repo_path, "docs: main moves")
        orchestrator.resume_human_gate(task.id, outcome="approve")
        self.assertEqual(self.titles(), [])  # an approval is not collected until the merge
        orchestrator.resume_human_gate(task.id, outcome="approve")

        done = self.store.get_task(task.id)
        self.assertEqual(done.status, "done")
        self.assertEqual(
            [r.outcome for r in self.store.list_runs(task_id=task.id) if r.workflow_step in {"review", "merge"}],
            ["approve", "conflict", "approve", "success"],
        )
        self.assertEqual(self.titles(), [
            "Round two: a stray print", "Round two: no log", "Round two: the lock is held too long",
        ])
        second_review = [r for r in self.store.list_runs(task_id=task.id) if r.workflow_step == "review"][-1]
        for finding in self.store.list_findings(self.project.id):
            self.assertEqual(finding.source, "review")
            self.assertEqual(finding.found_task_key, done.task_key)
            self.assertEqual(finding.found_run_id, second_review.id)
        (event,) = self.collected_events(task)
        self.assertEqual(event.payload["count"], 3)
        merge_run = [r for r in self.store.list_runs(task_id=task.id) if r.workflow_step == "merge"][-1]
        self.assertEqual(event.run_id, merge_run.id)
        # Once: a later start, and the collector run again, add nothing.
        self.orchestrator(ScriptedNativeRunner({})).run_project(self.project.id)
        ReviewFindings(self.store, orchestrator.records).collect(self.project, done.task_key)
        self.assertEqual(len(self.titles()), 3)
        self.assertEqual(len(self.collected_events(task)), 1)

    def test_a_restart_between_the_merge_and_the_collecting_neither_loses_nor_repeats(self) -> None:
        task = self.seed()
        runner = ScriptedNativeRunner({1: self.developer(), 2: self.reviewer([("S3", "Kept")])})
        # The engine stops right after the merge was recorded.
        with mock.patch.object(ReviewFindings, "collect", return_value=None):
            self.orchestrator(runner).run_project(self.project.id)
        done = self.store.get_task(task.id)
        self.assertEqual(done.status, "done")
        self.assertTrue(self.store.review_collection(self.project.id, done.task_key).waiting)
        self.assertEqual(self.titles(), [])
        # The next start collects it, once.
        self.orchestrator(ScriptedNativeRunner({})).run_project(self.project.id)
        self.assertEqual(self.titles(), ["Kept"])
        self.orchestrator(ScriptedNativeRunner({})).run_project(self.project.id)
        self.assertEqual(self.titles(), ["Kept"])
        self.assertEqual(len(self.collected_events(task)), 1)

    def test_a_restart_inside_the_collecting_leaves_it_waiting(self) -> None:
        task = self.seed()
        runner = ScriptedNativeRunner({1: self.developer(), 2: self.reviewer([("S3", "First"), ("S4", "Second")])})
        original = FindingMutations.report_finding
        calls = {"n": 0}

        def crash_on_second(self_, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt("the engine is killed")
            return original(self_, *args, **kwargs)

        with mock.patch.object(FindingMutations, "report_finding", crash_on_second):
            with self.assertRaises(KeyboardInterrupt):
                self.orchestrator(runner).run_project(self.project.id)
        key = self.store.get_task(task.id).task_key
        # The first finding rolled back with the rest.
        self.assertEqual(self.titles(), [])
        self.assertTrue(self.store.review_collection(self.project.id, key).waiting)
        ReviewFindings(self.store, RunRecords(self.store, NotificationDispatcher(self.store))).collect_waiting(self.project)
        self.assertEqual(self.titles(), ["First", "Second"])

    def test_a_failure_to_collect_leaves_the_task_merged_with_the_event_recorded(self) -> None:
        task = self.seed()
        runner = ScriptedNativeRunner({1: self.developer(), 2: self.reviewer([("S3", "Kept")])})
        with mock.patch.object(FindingMutations, "collect_review_findings", side_effect=RuntimeError("disk full")):
            self.orchestrator(runner).run_project(self.project.id)
        done = self.store.get_task(task.id)
        self.assertEqual(done.status, "done")
        (merge,) = self.store.task_merges(self.project.id, done.task_key)
        self.assertEqual(merge.sha, self.git(self.repo_path, "rev-parse", "main").stdout.strip())
        (failed,) = [e for e in self.store.list_events(task_id=task.id) if e.event_type == FAILED_EVENT]
        self.assertIn("RuntimeError: disk full", failed.payload["error"])
        merge_run = [r for r in self.store.list_runs(task_id=task.id) if r.workflow_step == "merge"][-1]
        self.assertEqual(failed.run_id, merge_run.id)
        self.assertEqual(merge_run.outcome, "success")
        collection = self.store.review_collection(self.project.id, done.task_key)
        self.assertIsNotNone(collection.failed_at)
        # Not tried again by itself.
        self.orchestrator(ScriptedNativeRunner({})).run_project(self.project.id)
        self.assertEqual(self.titles(), [])
        self.assertEqual(len([e for e in self.store.list_events(task_id=task.id) if e.event_type == FAILED_EVENT]), 1)

    def test_a_workflow_with_two_review_roles_collects_from_both(self) -> None:
        task = self.seed("development_secure")
        runner = ScriptedNativeRunner({
            1: self.developer(),
            2: self.reviewer([("S3", "Code: a slow query")]),
            3: self.reviewer([("S4", "Security: a log line names the token's length")]),
        })
        self.orchestrator(runner).run_project(self.project.id)
        self.assertEqual(self.store.get_task(task.id).status, "done")
        found = {f.title: f for f in self.store.list_findings(self.project.id)}
        self.assertEqual(set(found), {"Code: a slow query", "Security: a log line names the token's length"})
        runs = {r.id: r for r in self.store.list_runs(task_id=task.id)}
        self.assertEqual(runs[found["Code: a slow query"].found_run_id].role_id, "code_reviewer")
        self.assertEqual(runs[found["Security: a log line names the token's length"].found_run_id].role_id, "security_reviewer")
        self.assertEqual(found["Code: a slow query"].reported_by, "code_reviewer")


if __name__ == "__main__":
    unittest.main()

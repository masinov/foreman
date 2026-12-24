"""The timeline reads a visit's runs (FOR-299; FOR-F161, FOR-F162, FOR-F163).

A visit of a step has one or more runs (a corrective retry is a second run of
the same visit), and what was handed over (``step.given``, ``step.sent``)
belongs to a run. A visit starts at its own first record, not at the move
that brought the task to the step, and the text says what the record says.
"""

from __future__ import annotations

import json
import subprocess
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path

import test_ask_a_person as ask_tests
import test_workflow_gates as gates_tests
from engine_support import DEV_REPORT, OrchestratorTestCase, reviewed
from test_facts import _reviewer_runs_its_tests_then_approves
from test_given_is_what_was_sent import _Recorder
from test_task_responsible import _as, _client, _team

from foreman.cli import main
from foreman.cli.tasks.timeline import describe_timeline
from foreman.domain.facts import AGENT_SAID, ENGINE_RAN, PERSON_SAID, record_fact
from foreman.domain.models import Event, Run
from foreman.domain.transitions import OVERRIDE, STEP, move_task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.history.records import RunRecords
from foreman.mutations import Mutations
from foreman.notifications.delivery import NotificationDispatcher
from foreman.runner.base import AgentEvent, AgentRunConfig, InfrastructureError
from foreman.services import Services
from foreman.store import ForemanStore


def _timeline(store: ForemanStore, task_id: str) -> dict:
    return Services(store).reports.timeline(task_id)


def _visits(timeline: dict, step: str | None = None) -> list[dict]:
    return [
        entry
        for entry in timeline["entries"]
        if entry["kind"] == "visit" and (step is None or entry["step"] == step)
    ]


def _text(timeline: dict) -> str:
    return "\n".join(describe_timeline(timeline))


def _cli(database: str, task_id: str, *, as_json: bool) -> str:
    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task_id, *(["--json"] if as_json else []), "--db", database]) == 0
    return out.getvalue()


# --- Through the engine -------------------------------------------------------


def _no_decision(config: AgentRunConfig):
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent("agent.message", payload={"text": "Looks fine to me.", "phase": "result"})
    yield AgentEvent("agent.completed", payload={"session_id": "review-session"})


def _session_refused(config: AgentRunConfig):
    assert config.session_id == "review-session"
    raise InfrastructureError("No conversation found with session ID: review-session")


def _denies(config: AgentRunConfig):
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent("agent.message", payload={"text": reviewed("DENY: a test is missing."), "phase": "result"})
    yield AgentEvent("agent.completed", payload={"session_id": "review-session"})


def _developer_again(config: AgentRunConfig):
    work_dir = Path(config.working_dir)
    (work_dir / "feature_test.py").write_text("def test_feature():\n    pass\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "test: the feature"], cwd=work_dir, check=True, capture_output=True)
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent("agent.message", payload={"text": "Added the test.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "result"})
    yield AgentEvent("agent.completed", payload={"session_id": "s"})


class ARetryWithinItsVisit(unittest.TestCase):
    _workspace = gates_tests.MergeGateFlowTests._workspace
    _seed = gates_tests.MergeGateFlowTests._seed
    _developer = gates_tests.MergeGateFlowTests._developer

    def test_both_runs_given_and_sent_are_listed_and_the_next_visit_is_compared_with_the_whole_prompt(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            # The review answers with no decision: a corrective retry, a second run
            # of the visit, resumes its session; the backend refuses the session and
            # the retry starts afresh with its fallback (step.sent); it denies. The
            # developer adds a test, and the review's next visit approves.
            runner = _Recorder(
                [
                    self._developer(repo),
                    _no_decision,
                    _session_refused,
                    _denies,
                    _developer_again,
                    _reviewer_runs_its_tests_then_approves,
                ]
            )
            ForemanOrchestrator(
                store, agent_runners={"claude_code": runner}, runner_sleep=lambda _seconds: None
            ).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")

            timeline = _timeline(store, task.id)
            first, second = _visits(timeline, "review")
            self.assertEqual((first["visit"], second["visit"]), (1, 2))

            # The first visit has two runs, each with what it was given and sent.
            whole, retry = first["runs"]
            self.assertEqual((whole["role_id"], retry["role_id"]), ("code_reviewer", "code_reviewer"))
            [whole_given] = whole["given"]
            [retry_given] = retry["given"]
            self.assertEqual(whole["sent"], [])
            [retry_sent] = retry["sent"]
            facts = {fact.id: fact for fact in store.facts(task.id)}
            for shown in (whole_given, retry_given, retry_sent):
                self.assertEqual(shown["value"], facts[shown["id"]].value)
            self.assertFalse(whole_given["value"].get("resumes_session"))
            self.assertTrue(retry_given["value"]["resumes_session"])
            self.assertEqual([p["name"] for p in retry_given["value"]["parts"]], ["retry_instruction"])
            self.assertEqual(
                [a["sends"] for a in retry_sent["value"]["attempts"]], ["prompt", "fallback"]
            )
            # Every step.given and step.sent of the task is in the JSON.
            listed = {
                shown["id"]
                for visit in _visits(timeline)
                for run in visit["runs"]
                for shown in [*run["given"], *run["sent"]]
            }
            self.assertEqual(
                listed, {f.id for f in facts.values() if f.name in ("step.given", "step.sent")}
            )

            # The next visit is compared with the step's last whole hand-over: the
            # first run's prompt, not the retry's one-part message.
            compared = second["given"]
            self.assertEqual((compared["compared_with_visit"], compared["compared_with_run"]), (1, whole["id"]))
            self.assertEqual(compared["read_from"], "prompt")
            changes = {part["name"]: part["change"] for part in compared["parts"]}
            self.assertEqual(changes["template"], "same")
            self.assertNotIn("added", {changes[name] for name in changes if name in {p["name"] for p in whole_given["value"]["parts"]}})
            self.assertNotIn("retry_instruction", compared["removed"])

            # The developer's next visit, after the deny, resumes its session with
            # the whole prompt (no fallback): it is read whole by its own prompt and
            # compared with the developer's first visit, not with nothing.
            develop_first, develop_again = _visits(timeline, "develop")
            [again_given] = develop_again["runs"][0]["given"]
            self.assertTrue(again_given["value"]["resumes_session"])
            self.assertNotIn("fallback", again_given["value"])
            develop_compared = develop_again["given"]
            self.assertEqual(develop_compared["read_from"], "prompt")
            self.assertEqual(
                (develop_compared["compared_with_visit"], develop_compared["compared_with_run"]),
                (1, develop_first["runs"][0]["id"]),
            )
            develop_changes = {part["name"]: part["change"] for part in develop_compared["parts"]}
            self.assertEqual(develop_changes["template"], "same")
            self.assertEqual(develop_changes["previous_feedback"], "changed")
            self.assertNotIn(None, develop_changes.values())

            # The text says the same, as task show printed it.
            text = _cli(str(db_path), task.id, as_json=False)
            self.assertIn(f"  Run {whole['id']} (code_reviewer), started ", text)
            self.assertIn(f"  Run {retry['id']} (code_reviewer), started ", text)
            self.assertIn(
                f"    Given: prompt {whole_given['value']['digest'][:12]} ({whole_given['value']['size']} bytes);",
                text,
            )
            self.assertIn(
                f"    Given: prompt {retry_given['value']['digest'][:12]} "
                f"({retry_given['value']['size']} bytes) resumes its session;",
                text,
            )
            fallback = retry_given["value"]["fallback"]
            self.assertIn(f"    Fallback: prompt {fallback['digest'][:12]} ({fallback['size']} bytes);", text)
            attempts = retry_sent["value"]["attempts"]
            self.assertIn(
                f"    Sent: attempts 1: prompt {attempts[0]['digest'][:12]} ({attempts[0]['size']} bytes); "
                f"2: fallback {attempts[1]['digest'][:12]} ({attempts[1]['size']} bytes)",
                text,
            )
            self.assertIn(f"[against visit 1, run {whole['id']}]", text)
            self.assertIn(f"[against visit 1, run {develop_first['runs'][0]['id']}]", text)
            # Only the first visit of each step is said to be the first.
            self.assertEqual(text.count("[the step's first hand-over]"), 2)

            # --json is the API's body.
            printed = json.loads(_cli(str(db_path), task.id, as_json=True))
            self.assertEqual(printed, json.loads(json.dumps(_timeline(store, task.id))))


class AQuestionAndItsAnswer(OrchestratorTestCase):
    # The question tests' task and engine, not their tests.
    _start = ask_tests.AskedAndAnsweredTests._start
    _developer_asks = ask_tests.AskedAndAnsweredTests._developer_asks
    _developer_finishes = ask_tests.AskedAndAnsweredTests._developer_finishes
    _run = ask_tests.AskedAndAnsweredTests._run
    _ask = ask_tests.AskedAndAnsweredTests._ask
    _run_after_answer = ask_tests.AskedAndAnsweredTests._run_after_answer

    def test_the_visit_after_the_answer_starts_after_the_block_and_the_block_is_listed_before_it(self) -> None:
        store, project, task = self._ask(True)
        Mutations(store, via="cli", actor="mario").answer_question(store.get_task(task.id), option=2)
        self._run_after_answer(store, project)

        timeline = _timeline(store, task.id)
        entries = timeline["entries"]
        asked, resumed = _visits(timeline, "develop")
        [block] = [entry for entry in entries if entry["kind"] == "block"]
        self.assertEqual(block["block_kind"], "question")
        # The second visit starts at its own first record: its run's step start.
        [started] = [
            event
            for event in store.list_events(run_id=resumed["run_id"])
            if event.event_type == "workflow.step_started"
        ]
        self.assertEqual(resumed["started_at"], started.timestamp)
        self.assertEqual(resumed["start_read_from"], "step_started")
        self.assertGreater(resumed["started_at"], block["ended"]["at"])
        # In the order they happened: the visit that asked, the block, the visit after it.
        self.assertLess(entries.index(asked), entries.index(block))
        self.assertLess(entries.index(block), entries.index(resumed))
        # The question's visit ends with the answer; the next is compared whole (its fallback).
        self.assertEqual(asked["move_out"]["outcome"], "answered")
        self.assertEqual(resumed["given"]["read_from"], "fallback")
        self.assertEqual(resumed["given"]["compared_with_visit"], 1)
        self.assertEqual(
            {p["name"]: p["change"] for p in resumed["given"]["parts"]}["answer"], "added"
        )


# --- Stored rows ----------------------------------------------------------------


def _at(second: int) -> str:
    return f"2026-01-01T00:{second // 60:02d}:{second % 60:02d}Z"


def _task(store: ForemanStore):
    project, olga, mia, _ = _team(store)
    sprint = _as(store, olga).create_sprint(project, title="First")
    task = store.get_task(_as(store, mia).add_task(sprint, title="Rows").id)
    task.status = "in_progress"
    task.branch_name = "feat/rows"
    return project, store.save_task(task)


def _move(task, from_step, to_step, outcome, at, visit, *, made_by=STEP, actor=None, run_id=None, subject=None):
    """Queue a move with the time and number given, as a row of the ledger would be."""

    task.workflow_current_step = from_step
    move = move_task(
        task, to_step, made_by=made_by, outcome=outcome, actor=actor, run_id=run_id,
        subject=subject, again=True,
    )
    task.pending_moves[-1] = replace(move, at=at, visit=visit)


def _fact(task, name, value, at, step, visit, *, level=ENGINE_RAN, actor="foreman", run_id=None, subject=None):
    record_fact(task, name, value, level=level, actor=actor, step=step, visit=visit, run_id=run_id,
                subject=subject, at=at)


def _given(*parts: tuple[str, str, int], resumes: bool = False, fallback: dict | None = None) -> dict:
    value = {
        "digest": "d-" + "-".join(digest for _, digest, _ in parts),
        "size": sum(size for _, _, size in parts),
        "parts": [{"name": n, "place": "section", "digest": d, "size": s} for n, d, s in parts],
        "files": [],
        "resumes_session": resumes,
    }
    if fallback is not None:
        value["fallback"] = fallback
    return value


def _save_run(store, task, run_id, step, role, started_at, *, step_started_at=None):
    store.save_run(
        Run(
            id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
            agent_backend="claude_code", status="completed", started_at=started_at, created_at=started_at,
            completed_at=started_at, prompt_text=None if role.startswith("_builtin:") else "p",
        )
    )
    if step_started_at:
        store.save_event(
            Event(
                id=f"ev-{run_id}", run_id=run_id, task_id=task.id, project_id=task.project_id,
                event_type="workflow.step_started", timestamp=step_started_at, payload={"step": step},
            )
        )


def test_a_cap_and_an_unblock_after_it_read_in_order(store: ForemanStore) -> None:
    """The rows a cap leaves: the block at the step whose visit is over, a person's unblock, the next visit."""

    _, task = _task(store)
    _move(task, None, "review", "start", _at(0), None)
    for number, base in ((1, 1), (2, 10)):
        _fact(task, "step.given", _given(("template", "t", 5)), _at(base), "review", number, run_id=f"rv-{number}")
        _fact(task, "review.verdict", {"outcome": "deny"}, _at(base + 1), "review", number,
              level=AGENT_SAID, actor="code_reviewer", run_id=f"rv-{number}")
        _move(task, "review", "review", "deny", _at(base + 2), number, run_id=f"rv-{number}")
    # The cap blocks before a third visit starts: the block is written under visit 2.
    _fact(task, "block.started", {"kind": "step_cap", "scope": "task", "reason": "Review ran twice."},
          _at(20), "review", 2)
    _move(task, "review", "review", "unblock", _at(30), 2, made_by=OVERRIDE, actor="olga")
    _fact(task, "block.ended", {"kind": "step_cap", "status": "todo", "how": "unblock"}, _at(30), "review", 2,
          level=PERSON_SAID, actor="olga")
    _fact(task, "step.given", _given(("template", "t", 5)), _at(40), "review", 3, run_id="rv-3")
    _move(task, "review", "merge", "approve", _at(41), 3, run_id="rv-3")
    store.save_task(task)

    entries = _timeline(store, task.id)["entries"]
    shown = [(e["kind"], e.get("step") or e.get("outcome"), e.get("visit")) for e in entries]
    assert shown == [
        ("move", "start", None),
        ("visit", "review", 1),
        ("visit", "review", 2),
        ("block", None, None),
        ("move", "unblock", 2),
        ("visit", "review", 3),
    ]
    third = entries[-1]
    assert third["given"]["compared_with_visit"] == 2 and not third["shares_number"]


def test_reset_counts_leave_the_numbers_and_the_visits_apart(store: ForemanStore) -> None:
    """``--reset-visits`` sets the cap's count back, never the visit's number: the next is 3, after the block."""

    _, task = _task(store)
    _move(task, None, "develop", "start", _at(0), None)
    for number, base in ((1, 1), (2, 10)):
        _fact(task, "step.given", _given(("task", f"t{number}", 5)), _at(base), "develop", number,
              run_id=f"dev-{number}")
        _move(task, "develop", "develop", "retry", _at(base + 2), number, run_id=f"dev-{number}")
    _fact(task, "block.started", {"kind": "step_cap", "scope": "task"}, _at(20), "develop", 2)
    _fact(task, "block.ended", {"kind": "step_cap", "status": "todo", "how": "unblock"}, _at(25), "develop", 2,
          level=PERSON_SAID, actor="olga")
    _fact(task, "step.given", _given(("task", "t3", 5)), _at(30), "develop", 3, run_id="dev-3")
    store.save_task(task)
    task = store.get_task(task.id)
    task.step_visit_counts = {}
    store.save_task(task)

    timeline = _timeline(store, task.id)
    visits = _visits(timeline)
    assert [v["visit"] for v in visits] == [1, 2, 3]
    assert not any(v["shares_number"] for v in visits)
    kinds = [e["kind"] for e in timeline["entries"]]
    assert kinds.index("block") < timeline["entries"].index(visits[2])
    assert visits[2]["given"]["compared_with_visit"] == 2
    assert [(p["name"], p["change"]) for p in visits[2]["given"]["parts"]] == [("task", "changed")]


def test_rows_numbered_before_migration_70_are_read_apart_and_marked_when_two_fold_together(
    store: ForemanStore, database: str
) -> None:
    """Before migration 70 a question gave the count back: the visit after it was written under the same number."""

    _, task = _task(store)
    _move(task, None, "develop", "start", _at(0), None)
    _fact(task, "step.given", _given(("task", "t", 5)), _at(1), "develop", 1, run_id="dev-a")
    _fact(task, "block.started", {"kind": "question", "scope": "task"}, _at(2), "develop", 1,
          level=AGENT_SAID, actor="developer")
    _fact(task, "block.ended", {"kind": "question", "status": "in_progress", "how": "answered"}, _at(9),
          "develop", 1, level=PERSON_SAID, actor="mario")
    _fact(task, "step.given", _given(("task", "t", 5), ("answer", "a", 3)), _at(10), "develop", 1, run_id="dev-b")
    _fact(task, "step.changes", {"from_sha": "c0", "to_sha": "c1", "files": [], "files_total": 0, "added": 0,
                                 "removed": 0}, _at(11), "develop", 1, level="engine_saw", actor="developer",
          run_id="dev-b", subject="c1")
    _move(task, "develop", "review", "done", _at(12), 1, run_id="dev-b")
    # Then the review, the developer again under number 1 (the count given back again), and out.
    _fact(task, "step.given", _given(("task", "t", 5)), _at(20), "develop", 1, run_id="dev-c")
    _move(task, "develop", "review", "done", _at(21), 1, run_id="dev-c")
    store.save_task(task)

    timeline = _timeline(store, task.id)
    asked, answered, again = _visits(timeline, "develop")
    assert [v["visit"] for v in (asked, answered, again)] == [1, 1, 1]
    assert all(v["shares_number"] for v in (asked, answered, again))
    assert [[run["id"] for run in v["runs"]] for v in (asked, answered, again)] == [["dev-a"], ["dev-b"], ["dev-c"]]
    entries = timeline["entries"]
    [block] = [e for e in entries if e["kind"] == "block"]
    assert entries.index(asked) < entries.index(block) < entries.index(answered) < entries.index(again)
    assert answered["move_out"]["at"] == _at(12) and asked["move_out"] is None
    text = _cli(database, task.id, as_json=False)
    assert text.count("Numbered before migration 70: another visit of develop has this number too") == 3

    # One visit to a number is not marked.
    assert "Numbered before migration 70" not in "\n".join(
        describe_timeline({**timeline, "entries": [{**asked, "shares_number": False}]})
    )


def test_a_visit_after_a_quota_pause_starts_at_its_own_first_record(store: ForemanStore) -> None:
    """A quota pause leaves the task at the step with no move: the visit after it is not dated by the first arrival."""

    _, task = _task(store)
    _move(task, None, "develop", "start", _at(0), None)
    _save_run(store, task, "dev-1", "develop", "developer", _at(1), step_started_at=_at(2))
    _fact(task, "step.given", _given(("task", "t", 5)), _at(2), "develop", 1, run_id="dev-1")
    _save_run(store, task, "dev-2", "develop", "developer", _at(50), step_started_at=_at(51))
    _fact(task, "step.given", _given(("task", "t", 5)), _at(51), "develop", 2, run_id="dev-2")
    _move(task, "develop", "review", "done", _at(60), 2, run_id="dev-2")
    store.save_task(task)

    first, second = _visits(_timeline(store, task.id))
    assert (first["started_at"], first["start_read_from"]) == (_at(2), "step_started")
    assert (second["started_at"], second["start_read_from"]) == (_at(51), "step_started")
    assert first["ended_at"] is None and not first["open"]


def test_an_empty_ledger_on_a_task_with_runs_says_so_and_lists_them(
    store: ForemanStore, database: str
) -> None:
    _, task = _task(store)
    _save_run(store, task, "old-dev", "develop", "developer", _at(1))
    _save_run(store, task, "old-test", "test", "_builtin:run_tests", _at(5))

    timeline = _timeline(store, task.id)
    assert timeline["entries"] == []
    assert [(run["id"], run["as"]) for run in timeline["runs_apart"]] == [
        ("old-dev", "before_ledger"), ("old-test", "before_ledger"),
    ]
    assert timeline["runs_apart"][0] == {
        "id": "old-dev", "role_id": "developer", "step": "develop", "status": "completed", "started_at": _at(1),
        "as": "before_ledger", "named_by": [], "kept": {"run": True, "prompt": True, "events": False},
    }
    text = _cli(database, task.id, as_json=False)
    assert "Nothing on record yet." not in text
    assert "No move or fact of this task is on record; 2 runs of it are:" in text
    assert "Not started" not in text
    assert "  old-dev develop (developer) completed, started " in text
    assert f"foreman task show {task.task_key}" in text and "foreman transcript <run>" in text
    assert "Workflow: none on record" in text and "no step has started" not in text

    # A task with no run and no record has nothing yet.
    _, other = _task_without_runs(store)
    assert "Nothing on record yet." in _cli(database, other.id, as_json=False)
    # And --json is the API's body.
    response = _client(database, "olga").get(f"/api/v1/tasks/{task.id}/timeline")
    assert response.status_code == 200, response.text
    assert response.json() == json.loads(_cli(database, task.id, as_json=True))


def test_a_task_with_only_foremans_own_record_reads_as_not_started(store: ForemanStore, database: str) -> None:
    """FOR-F283: a document it rests on changed. That is no step, so the task has not run."""

    project, _ = _task(store)
    filed = Mutations(store, via="cli", actor="olga").file_task(
        project, title="Filed", into=store.list_sprints(project.id)[0], accept=True
    ).task
    noted = RunRecords(store, NotificationDispatcher(store)).create_system_run(
        filed, workflow_step="document_changed", outcome="noted", detail="docs/a.md changed"
    )

    timeline = _timeline(store, filed.id)
    assert timeline["entries"] == []
    assert [run["as"] for run in timeline["runs_apart"]] == ["filing", "before_ledger"]
    text = _cli(database, filed.id, as_json=False)
    assert "Not started: nothing in the ledger yet." in text
    assert "Workflow: not pinned (no step has started)" in text
    assert "Foreman made 1 record about this task:" in text
    assert f"  {noted.id} document_changed (_builtin:orchestrator)" in text
    assert " ran " not in text and "Nothing on record yet." not in text


def test_foremans_own_record_before_the_first_move_is_not_said_to_have_run(store: ForemanStore, database: str) -> None:
    _, task = _task(store)
    _save_run(store, task, "doc", "document_changed", "_builtin:orchestrator", _at(0))
    _move(task, None, "develop", "start", _at(2), None)
    store.save_task(task)
    text = _cli(database, task.id, as_json=False)
    assert "Before the ledger: 1 run of this task started before its first record" in text
    assert "ran before" not in text and "Not started" not in text


def _task_without_runs(store: ForemanStore):
    project = store.list_projects()[0]
    sprint = store.list_sprints(project.id)[0]
    task = store.get_task(Mutations(store, via="cli", actor="olga").add_task(sprint, title="Untouched").id)
    return project, task


def test_two_step_given_in_one_visit_are_each_listed_with_their_run(store: ForemanStore) -> None:
    _, task = _task(store)
    _move(task, None, "develop", "start", _at(0), None)
    _fact(task, "step.given", _given(("task", "t", 5)), _at(1), "develop", 1, run_id="dev-1")
    retry = _given(("retry_instruction", "r", 7), resumes=True,
                   fallback={"digest": "fb", "size": 12, "parts": [
                       {"name": "task", "digest": "t", "size": 5}, {"name": "retry_instruction", "digest": "r",
                                                                    "size": 7}]})
    _fact(task, "step.given", retry, _at(5), "develop", 1, run_id="dev-1b")
    sent = {"attempts": [{"attempt": 1, "sends": "prompt", "digest": "d-r", "size": 7},
                         {"attempt": 2, "sends": "resume_message", "digest": "rm", "size": 40}]}
    _fact(task, "step.sent", sent, _at(6), "develop", 1, run_id="dev-1b")
    # Even a second hand-over of one run (none is written today) is not left out.
    _fact(task, "step.given", _given(("task", "t2", 5)), _at(7), "develop", 1, run_id="dev-1b")
    _move(task, "develop", "review", "done", _at(8), 1, run_id="dev-1b")
    store.save_task(task)

    [visit] = _visits(_timeline(store, task.id))
    first, second = visit["runs"]
    assert [g["value"] for g in first["given"]] == [_given(("task", "t", 5))]
    assert [g["value"] for g in second["given"]] == [retry, _given(("task", "t2", 5))]
    assert [s["value"] for s in second["sent"]] == [sent]
    # The visit's hand-over is its first run's.
    assert visit["given"]["run_id"] == "dev-1"
    text = _text(_timeline(store, task.id))
    assert text.count("    Given: prompt ") == 3
    assert "    Fallback: prompt fb (12 bytes); parts: task, retry_instruction" in text
    assert "    Sent: attempts 1: prompt d-r (7 bytes); 2: resume_message rm (40 bytes)" in text


# --- The text -------------------------------------------------------------------


def _one_visit(name, value, *, level=ENGINE_RAN, actor="_builtin:run_tests", step="test", subject="c1"):
    from foreman.domain.facts import make_fact
    from foreman.domain.timeline import RunOnRecord, build_timeline

    fact = make_fact(project_id="p", owner_id="t", name=name, value=value, level=level, actor=actor,
                     step=step, visit=1, run_id="run-1", subject=subject, at=_at(1))
    timeline = build_timeline(
        task={"id": "t", "title": "T", "status": "done", "open_visit": None},
        instance=None, transitions=[], facts=[fact],
        runs=[RunOnRecord(id="run-1", role_id=actor if actor.startswith("_builtin:") else "developer",
                          started_at=_at(0), prompt=not actor.startswith("_builtin:"), events=True)],
    )
    return "\n".join(describe_timeline({**timeline, "database": "postgresql://x"}))


def test_an_engine_s_test_result_shows_its_exit_code_and_whether_it_timed_out() -> None:
    command = "./venv/bin/python -m pytest tests -n auto -q " + "--deselect tests/test_slow.py::test_x " * 10
    text = _one_visit(
        "tests.result",
        {"command": command, "exit_code": 2, "timed_out": False, "duration_seconds": 412.5,
         "counts": {"passed": 100, "failed": 2, "skipped": 0, "errors": 0}, "on": "server"},
    )
    line = next(line for line in text.splitlines() if "tests.result" in line)
    assert "exit_code=2, timed_out=false" in line
    assert '"./venv/bin/python -m pytest' in line and "..." in line


def test_a_merge_shows_its_commit_and_target_and_a_value_cut_short_says_so() -> None:
    sha = "e695367f080920186076bce7f5a5d99d9012cdba"
    text = _one_visit(
        "merge.landed",
        {"sha": sha, "target": "main", "branch": "feat/x", "branch_head": "a" * 40,
         "commits": [{"sha": "b" * 40, "subject": "feat: x " * 20}] * 5, "commits_total": 5,
         "changes": {"files": [{"path": f"f{n}.py"} for n in range(50)]}},
        actor="_builtin:merge", step="merge", subject=sha,
    )
    line = next(line for line in text.splitlines() if "merge.landed" in line)
    assert f'merge.landed [engine_ran by _builtin:merge] about commit {sha[:12]}: sha="{sha}", target="main"' in line
    assert "[cut: " in line and "--json has it whole]" in line


def test_an_empty_part_is_not_listed_as_given() -> None:
    from foreman.domain.facts import make_fact
    from foreman.domain.timeline import build_timeline

    value = _given(("template", "t", 50), ("previous_feedback", "e3b0c44298fc", 0), ("task", "k", 9))
    fact = make_fact(project_id="p", owner_id="t", name="step.given", value=value, level=ENGINE_RAN,
                     actor="foreman", step="develop", visit=1, run_id="run-1", subject="c1", at=_at(1))
    timeline = build_timeline(
        task={"id": "t", "title": "T", "status": "done", "open_visit": None},
        instance=None, transitions=[], facts=[fact],
    )
    text = "\n".join(describe_timeline({**timeline, "database": "postgresql://x"}))
    assert "previous_feedback" not in text
    assert "  Given: template, task [the step's first hand-over]" in text
    assert "parts: template, task" in text
    # The JSON keeps every part.
    assert [p["name"] for p in _visits(timeline)[0]["runs"][0]["given"][0]["value"]["parts"]] == [
        "template", "previous_feedback", "task",
    ]


def test_a_built_in_step_is_not_marked_as_pruned() -> None:
    text = _one_visit("tests.result", {"command": "true", "exit_code": 0, "timed_out": False})
    assert "No longer kept" not in text
    assert "  Run run-1 (_builtin:run_tests), started " in text

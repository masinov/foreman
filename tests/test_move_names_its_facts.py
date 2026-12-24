"""A move names the records of the ledger its outcome was read from, and the timeline shows them (FOR-301)."""

from __future__ import annotations

import subprocess
import unittest
from dataclasses import replace
from pathlib import Path

import test_workflow_gates as gates_tests
from foreman.cli.tasks.timeline import describe_timeline
from foreman.domain.facts import AGENT_SAID, ENGINE_RAN, PERSON_SAID, Fact, make_fact, record_fact
from foreman.domain.outcome_facts import merge_records
from foreman.domain.transitions import Transition, fact_ref, move_ref, move_task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.runner.base import AgentEvent
from foreman.services import Services
from foreman.store import ForemanStore
from test_facts import _reviewer_runs_its_tests_then_approves
from test_transitions import _under_way

HEAD, OTHER, MERGED = "a" * 40, "b" * 40, "c" * 40


def _reviewer_denies(config):
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent(
        "agent.message",
        payload={
            "text": gates_tests.reviewed("DENY: app.py loses the last line."),
            "phase": "result",
        },
    )
    yield AgentEvent("agent.completed", payload={"session_id": "s"})


class MovesNameTheirFacts(unittest.TestCase):
    """Tasks run end to end through the development workflow, read back from the ledger."""

    _workspace = gates_tests.MergeGateFlowTests._workspace
    _developer = gates_tests.MergeGateFlowTests._developer
    _seed = gates_tests.MergeGateFlowTests._seed
    _commit_on_task_branch = gates_tests.MergeGateFlowTests._commit_on_task_branch

    def _start(self, agents=None, *, task_type: str = "feature", **settings):
        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo, settings=settings)
        task.task_type = task_type
        store.save_task(task)
        scripted = agents(repo) if agents else [self._developer(repo), _reviewer_runs_its_tests_then_approves]
        engine = ForemanOrchestrator(
            store, agent_runners={"claude_code": gates_tests._ScriptedRunner(scripted)}
        )
        engine.run_project(project.id)
        return store, repo, project, task, engine

    def _named(self, store: ForemanStore, task_id: str) -> dict[tuple, list[str]]:
        """What each move out of a step names, as names of facts and outcomes of moves."""

        records = {fact.id: fact.name for fact in store.facts(task_id)}
        records |= {move.id: f"{move.made_by}:{move.outcome}" for move in store.transitions(task_id)}
        return {
            (move.from_step, move.visit, move.outcome): [records[ref["id"]] for ref in move.rested_on]
            for move in store.transitions(task_id)
        }

    def test_each_steps_move_names_the_facts_its_outcome_was_read_from(self) -> None:
        store, _, _, task, _ = self._start()
        self.assertEqual(store.get_task(task.id).status, "done")
        self.assertEqual(
            self._named(store, task.id),
            {
                (None, None, "start"): [],
                ("develop", 1, "done"): ["report.claims"],
                ("test", 1, "success"): ["tests.result"],
                ("review", 1, "approve"): ["review.verdict", "review.command"],
                # A setting answered: the move names it as its actor, and no fact was read.
                ("merge_approval", 1, "approve"): [],
                ("merge", 1, "success"): [
                    "merge.landed", "policy:approve", "tests.result", "review.verdict", "merge.guard",
                ],
                ("done", 1, "success"): ["merge.landed"],
            },
        )
        # They are ids in the ledger's own column, and each fact is of the run whose outcome it was.
        review = next(m for m in store.transitions(task.id) if m.from_step == "review")
        self.assertEqual({ref["kind"] for ref in review.rested_on}, {"fact"})
        facts = {fact.id: fact for fact in store.facts(task.id)}
        self.assertEqual({facts[ref["id"]].run_id for ref in review.rested_on}, {review.run_id})

    def test_the_timeline_shows_at_the_merge_the_merge_the_approval_and_the_review(self) -> None:
        store, repo, project, task, engine = self._start(merge_approval="human")
        Mutations(store, via="cli", actor="olga").decide_gate(store.get_task(task.id), "approve", "looked at it")
        engine.run_project(project.id)
        self.assertEqual(store.get_task(task.id).status, "done")
        self.assertEqual(self._named(store, task.id)[("merge_approval", 1, "approve")], ["gate.decision"])

        timeline = Services(store).reports.timeline(task.id)
        outs = {e["step"]: e["move_out"] for e in timeline["entries"] if e["kind"] == "visit"}
        [landed] = [f for f in store.facts(task.id) if f.name == "merge.landed"]
        head = landed.value["branch_head"]
        self.assertEqual(
            [
                (r["name"], r["level"], r["actor"], r["subject"], r["step"], r["visit"])
                for r in outs["merge"]["rested_on"]
            ],
            [
                ("merge.landed", ENGINE_RAN, "_builtin:merge", {"commit": landed.value["sha"]}, "merge", 1),
                ("gate.decision", PERSON_SAID, "olga", {"commit": head}, "merge_approval", 1),
                ("tests.result", ENGINE_RAN, "_builtin:run_tests", {"commit": head}, "test", 1),
                ("review.verdict", AGENT_SAID, "code_reviewer", {"commit": head}, "review", 1),
                ("merge.guard", ENGINE_RAN, "_builtin:merge", {"commit": head}, "merge", 1),
            ],
        )
        text = "\n".join(describe_timeline(timeline))
        merge = text[text.index("Move out: merge -> done"):]
        self.assertIn(
            f"    Rested on:\n      merge.landed [engine_ran by _builtin:merge] about commit {landed.value['sha'][:10]}, merge visit 1",
            merge,
        )
        self.assertIn(f"gate.decision [person_said by olga] about commit {head[:10]}, merge_approval visit 1", merge)
        self.assertIn(f"review.verdict [agent_said by code_reviewer] about commit {head[:10]}, review visit 1", merge)

    def test_the_approval_is_named_where_the_merge_requires_no_review_of_the_task(self) -> None:
        # The guard applies no requirement to a documentation task; its merge was approved all the same.
        store, _, _, task, _ = self._start(task_type="docs")
        self.assertEqual(store.get_task(task.id).status, "done")
        self.assertEqual(
            self._named(store, task.id)[("merge", 1, "success")], ["merge.landed", "policy:approve", "merge.guard"]
        )

    def test_a_denial_and_failing_tests_name_what_said_so(self) -> None:
        store, _, _, task, _ = self._start(
            lambda repo: [self._developer(repo), _reviewer_denies], max_step_visits=1
        )
        self.assertEqual(self._named(store, task.id)[("review", 1, "deny")], ["review.verdict"])

        store, _, _, task, _ = self._start(
            lambda repo: [self._developer(repo)], test_command="false", max_step_visits=1
        )
        self.assertEqual(self._named(store, task.id)[("test", 1, "failure")], ["tests.result"])

    def test_a_branch_that_moved_past_its_approval_names_that_approval(self) -> None:
        store, repo, project, task, engine = self._start(
            lambda repo: [
                self._developer(repo),
                _reviewer_runs_its_tests_then_approves,
                _reviewer_runs_its_tests_then_approves,
            ],
            merge_approval="human",
        )
        engine.resume_human_gate(task.id, outcome="approve", defer=True)
        moved_to = self._commit_on_task_branch(repo, store.get_task(task.id).branch_name)
        engine.run_project(project.id)

        [updated] = [m for m in store.transitions(task.id) if m.outcome == "updated"]
        [decision] = [f for f in store.facts(task.id) if f.name == "gate.decision"]
        self.assertEqual(updated.rested_on, (fact_ref(decision.id),))
        self.assertEqual(updated.subject, moved_to)
        self.assertNotEqual(decision.subject.commit, moved_to)

        # Approved again at its new head: the merge names the approval of what landed, not the first.
        engine.resume_human_gate(task.id, outcome="approve", seen_version=moved_to)
        self.assertEqual(store.get_task(task.id).status, "done")
        merge = next(m for m in store.transitions(task.id) if (m.from_step, m.outcome) == ("merge", "success"))
        facts = {fact.id: fact for fact in store.facts(task.id)}
        named = [facts[ref["id"]] for ref in merge.rested_on]
        self.assertEqual({f.subject.commit for f in named if f.name != "merge.landed"}, {moved_to})
        self.assertNotIn(decision.id, facts.keys() & {f.id for f in named})

    def test_a_merge_the_guard_refuses_names_the_guards_evaluation(self) -> None:
        def docs_developer(repo: Path):
            commits = self._developer(repo)

            def run(config):
                events = list(commits(config))
                tree = Path(config.working_dir)
                subprocess.run(["git", "mv", "feature.py", "notes.md"], cwd=tree, check=True)
                subprocess.run(["git", "commit", "-qm", "docs: only notes"], cwd=tree, check=True)
                yield from events

            return run

        store, _, _, task, _ = self._start(
            lambda repo: [docs_developer(repo), _reviewer_runs_its_tests_then_approves]
        )
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "blocked", stored.blocked_reason)
        self.assertEqual(self._named(store, task.id)[("merge", 1, "error")], ["merge.guard"])


# --- What a merge names, from the ledger alone -------------------------------------------------


def _fact(name: str, value: dict, *, level: str = ENGINE_RAN, commit: str | None = HEAD, step: str = "merge") -> Fact:
    return make_fact(
        project_id="p", owner_id="t", name=name, value=value, level=level, actor="someone", step=step, subject=commit
    )


def _policy(commit: str = HEAD) -> Transition:
    return Transition(
        id="tr-policy", project_id="p", owner_kind="task", owner_id="t", from_step="gate", to_step="merge",
        outcome="approve", made_by="policy", actor="merge_approval=auto", subject=commit, at="2026-01-01T00:00:00Z",
    )


def _guard(commit: str = HEAD, *, passed: bool = True) -> Fact:
    return _fact(
        "merge.guard",
        {
            "passed": passed,
            "requirements": [
                {"name": "tests_passed", "status": "met", "fact_id": "fact-tests"},
                {"name": "code_review", "status": "passed_over", "transition_id": "tr-over"},
            ],
        },
        commit=commit,
    )


LANDED = {"sha": MERGED, "target": "main", "branch_head": HEAD}


def test_a_check_a_person_passed_over_is_named_by_the_move_that_did_it() -> None:
    guard, landed = _guard(), _fact("merge.landed", LANDED, commit=MERGED)
    assert merge_records([guard, landed], [_policy()], {"gate"}) == (
        fact_ref(landed.id), move_ref("tr-policy"), fact_ref("fact-tests"), move_ref("tr-over"), fact_ref(guard.id),
    )


def test_an_evaluation_or_an_approval_of_another_commit_is_not_the_merges() -> None:
    landed = _fact("merge.landed", LANDED, commit=MERGED)
    said = _fact("gate.decision", {"decision": "approve"}, level=PERSON_SAID, commit=OTHER, step="gate")
    # One of a gate that is not the merge's (a plan's) is not its approval either.
    plan = _fact("gate.decision", {"decision": "approve"}, level=PERSON_SAID, step="plan_gate")
    facts = [said, plan, _guard(OTHER), _guard(passed=False), landed]
    assert merge_records(facts, [_policy(OTHER)], {"gate"}) == (fact_ref(landed.id),)


def test_a_merge_another_tasks_carried_rests_on_that_merge_alone() -> None:
    landed = _fact("merge.landed", {**LANDED, "carried_by": MERGED}, commit=MERGED)
    assert merge_records([_guard(), landed], [_policy()], {"gate"}) == (fact_ref(landed.id),)
    assert merge_records([_guard()], [_policy()], {"gate"}) == ()


# --- A move written before, and one that names nothing ------------------------------------------


def _reviewed_visit(store: ForemanStore, *, named: bool):
    """A review's visit whose move names its verdict, or was written before moves named anything."""

    _, _, task = _under_way(store)
    task.start_visit("review")
    verdict = record_fact(
        task, "review.verdict", {"outcome": "deny"}, level=AGENT_SAID, actor="code_reviewer", step="review", subject=HEAD
    )
    move_task(task, "develop", made_by="step", outcome="deny", subject=HEAD, rested_on=[fact_ref(verdict.id)])
    if not named:
        task.pending_moves[-1] = replace(task.pending_moves[-1], rested_on=None)
    store.save_task(task)
    timeline = Services(store).reports.timeline(task.id)
    [visit] = [entry for entry in timeline["entries"] if entry["kind"] == "visit" and entry["step"] == "review"]
    return task, visit, "\n".join(describe_timeline(timeline))


def test_a_move_written_before_names_none_and_the_timeline_says_so(store: ForemanStore) -> None:
    task, visit, text = _reviewed_visit(store, named=False)
    assert store.transitions(task.id)[-1].rested_on is None
    # The verdict stands beside the move, and is not taken for what it rested on.
    assert [fact["name"] for fact in visit["said"]] == ["review.verdict"]
    assert visit["move_out"]["rested_on"] is None
    assert "Rested on: it names no fact (written before moves named them)" in text


def test_a_row_an_older_engine_writes_is_read_as_naming_none(store: ForemanStore) -> None:
    task, _, _ = _reviewed_visit(store, named=True)
    with store._connection:
        store._connection.execute(
            "INSERT INTO transitions (id, project_id, owner_kind, owner_id, outcome, made_by, at) "
            "VALUES ('tr-old', %s, 'task', %s, 'done', 'step', now())",
            (task.project_id, task.id),
        )
    assert store.get_transition("tr-old").rested_on is None


def test_a_move_read_from_no_record_says_only_that_it_names_none(store: ForemanStore) -> None:
    _, _, task = _under_way(store)
    task.start_visit("review")
    move_task(task, "develop", made_by="step", outcome="error", subject=HEAD)
    store.save_task(task)
    assert store.transitions(task.id)[-1].rested_on == ()
    text = "\n".join(describe_timeline(Services(store).reports.timeline(task.id)))
    assert "    Rested on: it names no fact\n" in text + "\n"
    assert "written before" not in text


def test_a_named_fact_is_shown_with_its_level_actor_and_commit(store: ForemanStore) -> None:
    _, visit, text = _reviewed_visit(store, named=True)
    [shown] = visit["move_out"]["rested_on"]
    assert shown == {
        "kind": "fact", "id": visit["said"][0]["id"], "on_record": True, "name": "review.verdict",
        "level": AGENT_SAID, "actor": "code_reviewer", "subject": {"commit": HEAD}, "step": "review", "visit": 1,
        "at": visit["said"][0]["at"],
    }
    assert f"review.verdict [agent_said by code_reviewer] about commit {HEAD[:10]}, review visit 1" in text

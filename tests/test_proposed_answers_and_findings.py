"""What the manager may propose about an agent's question and about findings (FOR-418, ADR-0022).

Three operations: answering the question an agent asked, accepting findings
into one task, declining findings. A person confirms them, and they do what
``foreman task answer``, ``finding accept`` and ``finding decline`` do.
"""

from __future__ import annotations

import unittest

import pytest

from foreman.definitions.question import ANSWER_ROLE, ANSWERED_EVENT, QUESTION_BLOCKED_REASON
from foreman.domain.models import Project, Run, Sprint, Task
from foreman.history.blocks import block_of
from foreman.manager.proposals import MANAGER, ProposalError, Proposals
from foreman.domain.people import ProjectMember
from foreman.mutations import Mutations
from foreman.store import ForemanStore
from foreman.store.session_login import make_session_login
from test_proposals import ProposalCase, ProposalCliTests
from test_task_responsible import _person

WHICH_STORE = {
    "question": "Which store holds it?",
    "options": ["Postgres", "A file"],
    "recommendation": {"option": 1, "why": "It is the source of truth."},
}
WHICH_PORT = {
    "question": "Which port does it listen on?",
    "options": ["8123", "Any free one"],
    "recommendation": {"option": 2, "why": "Two may run."},
}


def ask(store: ForemanStore, task_id: str, question: dict, run_id: str) -> Task:
    """Leave a task waiting at ``develop`` for the answer to ``question``, asked by run ``run_id``."""

    store.save_run(
        Run(
            id=run_id, task_id=task_id, project_id="p1", role_id="developer", workflow_step="develop",
            agent_backend="claude_code", status="completed", outcome="ask",
            outcome_detail=question["question"],
            record={"kind": "question", "fields": question},
        )
    )
    task = store.get_task(task_id)
    task.status = "blocked"
    task.workflow_current_step = "develop"
    task.blocked_reason = QUESTION_BLOCKED_REASON
    store.save_task(task)
    # The block's record, written by the first read of it.
    assert block_of(store, store.get_task(task_id)).kind == "question"
    return store.get_task(task_id)


class ProposedCase(ProposalCase):
    def setUp(self) -> None:
        super().setUp()
        self.ada = Mutations(self.store, via="cli", actor="ada")
        self.confirming = Proposals(self.store, via="cli", actor="ada")

    def asking(self, task_id: str = "q1", question: dict = WHICH_STORE, run_id: str | None = None) -> Task:
        self.task(task_id, "in_progress", workflow_current_step="develop")
        return ask(self.store, task_id, question, run_id or f"run-{task_id}")

    def finding(self, title: str = "It breaks", **fields):
        return self.ada.report_finding(self.project, title=title, severity="S2", **fields).finding

    def fresh(self, finding):
        return self.store.get_finding(finding.id)

    def snapshot(self) -> dict:
        rows = super().snapshot()
        rows["findings"] = [
            tuple(row) for row in self.store._connection.execute("SELECT * FROM findings ORDER BY id").fetchall()
        ]
        return rows

    def assert_refused(self, pattern: str, *operations) -> None:
        before = self.snapshot()
        with self.assertRaisesRegex(ProposalError, pattern):
            self.propose(*operations)
        self.assertEqual(self.count_proposals(), 0)
        self.assertEqual(self.snapshot(), before)

    def assert_fails_whole(self, proposal, pattern: str) -> None:
        """Confirming is refused with a sentence, and nothing of the proposal is applied."""

        before = self.snapshot()
        decided = self.confirming.confirm(proposal.id)
        self.assertEqual(decided.state, "failed")
        self.assertRegex(decided.outcome["failed"]["reason"], pattern)
        self.assertIn("Nothing was applied.", decided.outcome["sentence"])
        self.assertEqual(self.snapshot(), before)


class ProposedAnswerTests(ProposedCase):
    def test_it_says_what_the_question_is_about_or_is_refused(self) -> None:
        self.asking()
        answer = {"kind": "answer_question", "task_id": "q1", "option": 1}
        both = r"'work' \(how the work is done\) or 'product' \(what the product does\)\.$"
        self.assert_refused(f"about is required: {both}", answer)
        for about in ("", "scope", None, 1):
            with self.subTest(about=about):
                self.assert_refused(f"about must be {both}", {**answer, "about": about})

    def test_it_is_refused_as_the_command_refuses_an_answer(self) -> None:
        self.asking()
        self.task("quiet", "in_progress")
        answer = {"kind": "answer_question", "task_id": "q1", "about": "work"}
        self.assert_refused("Answer with an option or with your own words", answer)
        self.assert_refused("Answer with an option or with your own words", {**answer, "text": " "})
        self.assert_refused("The question has 2 options", {**answer, "option": 3})
        self.assert_refused("quiet waits for no answer", {**answer, "task_id": "quiet", "option": 1})
        self.assert_refused("no task nope", {**answer, "task_id": "nope", "option": 1})

    def test_it_keeps_the_question_it_answers_and_names_it_for_the_card(self) -> None:
        self.asking()
        proposal = self.propose({"kind": "answer_question", "task_id": "q1", "about": "product", "option": 2})
        self.assertEqual(proposal.operations[0]["question_run_id"], "run-q1")
        self.assertEqual(
            proposal.names["tasks"]["q1"]["question"],
            {"question": "Which store holds it?", "options": ["Postgres", "A file"], "step": "develop"},
        )
        self.assertEqual(self.store.get_task("q1").status, "blocked")

    def test_confirming_leaves_the_records_the_command_leaves(self) -> None:
        by_hand, proposed = self.asking("q1"), self.asking("q2")
        self.ada.answer_question(by_hand, option=2, text="Under /var.")
        proposal = self.propose(
            {"kind": "answer_question", "task_id": proposed.id, "about": "work", "option": 2, "text": "Under /var."}
        )
        self.assertEqual(self.confirming.confirm(proposal.id).state, "confirmed")

        def records(task_id: str) -> dict:
            task = self.store.get_task(task_id)
            run = next(run for run in self.store.list_runs(task_id=task_id) if run.role_id == ANSWER_ROLE)
            event = self.store.latest_task_event(task_id, ANSWERED_EVENT)
            move = self.store.transitions(task_id)[-1]
            per_task = {"answered_at", "question_run_id", "proposal_id", "task_key"}
            return {
                "task": (task.status, task.workflow_current_step, task.blocked_reason, task.block),
                "run": (run.outcome, run.outcome_detail, run.agent_backend, run.workflow_step, run.status),
                "answer": {k: v for k, v in run.record["fields"].items() if k not in per_task},
                "event": {k: v for k, v in event.payload.items() if k not in per_task},
                "move": (move.from_step, move.to_step, move.made_by, move.outcome, move.actor),
            }

        self.assertEqual(records("q2"), records("q1"))
        self.assertEqual(records("q2")["answer"]["answered_by"], "ada")
        self.assertEqual(records("q2")["task"], ("in_progress", "develop", None, None))
        event = self.store.latest_task_event("q2", ANSWERED_EVENT)
        self.assertEqual(event.payload["proposal_id"], proposal.id)
        self.assertNotIn("proposal_id", self.store.latest_task_event("q1", ANSWERED_EVENT).payload)

    def test_a_question_answered_meanwhile_fails_the_whole_proposal(self) -> None:
        self.asking()
        proposal = self.propose(
            {"kind": "create_sprint", "title": "Sprint 3"},
            {"kind": "answer_question", "task_id": "q1", "about": "work", "option": 1},
        )
        self.ada.answer_question(self.store.get_task("q1"), option=2)
        self.assert_fails_whole(
            proposal, r'question \("Which store holds it\?"\) was answered meanwhile: option 2 \("A file"\)\.$'
        )
        self.assertIsNone(self.store.get_sprint("sprint-sprint-3"))

    def test_another_question_asked_since_fails_the_whole_proposal(self) -> None:
        self.asking()
        proposal = self.propose(
            {"kind": "create_sprint", "title": "Sprint 3"},
            {"kind": "answer_question", "task_id": "q1", "about": "work", "option": 1},
        )
        self.ada.answer_question(self.store.get_task("q1"), option=2)
        ask(self.store, "q1", WHICH_PORT, "run-later")
        self.assert_fails_whole(
            proposal,
            r'asks another question now \("Which port does it listen on\?"\), '
            r'not the one this answers \("Which store holds it\?"\)\.$',
        )
        # A new proposal answers the one it asks now.
        again = self.propose({"kind": "answer_question", "task_id": "q1", "about": "work", "option": 1})
        self.assertEqual(self.confirming.confirm(again.id).state, "confirmed")
        answered = self.store.latest_task_event("q1", ANSWERED_EVENT).payload
        self.assertEqual((answered["question_run_id"], answered["option_text"]), ("run-later", "8123"))

    def test_a_task_that_no_longer_waits_fails_the_whole_proposal(self) -> None:
        self.asking()
        proposal = self.propose({"kind": "answer_question", "task_id": "q1", "about": "work", "option": 1})
        self.ada.cancel_task(self.store.get_task("q1"))
        self.assert_fails_whole(proposal, "no longer waits for an answer to the question this answers")


class ProposedFindingTests(ProposedCase):
    def test_they_are_named_by_key_or_id_and_shown_by_key_and_title(self) -> None:
        one, two = self.finding("It breaks"), self.finding("It lies")
        proposal = self.propose(
            {"kind": "accept_findings", "finding_ids": [two.finding_key, one.id]},
        )
        self.assertEqual(proposal.operations[0]["finding_ids"], [two.id, one.id])
        self.assertEqual(
            proposal.names["findings"],
            {
                one.id: {"key": one.finding_key, "title": "It breaks"},
                two.id: {"key": two.finding_key, "title": "It lies"},
            },
        )
        # Nobody named the task: the proposal says what it will be called.
        self.assertEqual(
            proposal.operations[0]["title"], f"Fix 2 findings: {one.finding_key}, {two.finding_key}"
        )
        self.assertIsNone(self.fresh(one).decision)

    def test_their_shape_and_what_they_name_is_checked(self) -> None:
        one = self.finding()
        elsewhere = self.ada.report_finding(self.store.get_project("p2"), title="There", severity="S3").finding
        self.assert_refused("finding_ids is required", {"kind": "accept_findings"})
        self.assert_refused("finding_ids must be a non-empty list", {"kind": "accept_findings", "finding_ids": []})
        self.assert_refused("reason is required", {"kind": "decline_findings", "finding_ids": [one.id]})
        for kind in ({"kind": "accept_findings"}, {"kind": "decline_findings", "reason": "No."}):
            with self.subTest(kind=kind["kind"]):
                self.assert_refused("no finding P-F99 in project p1", {**kind, "finding_ids": ["P-F99"]})
                self.assert_refused("no finding .* in project p1", {**kind, "finding_ids": [elsewhere.id]})
                self.assert_refused("is named twice", {**kind, "finding_ids": [one.id, one.finding_key]})
        self.ada.decline_finding(one, "By design.")
        self.assert_refused(
            "cannot be accepted: it is declined; undo the decision first",
            {"kind": "accept_findings", "finding_ids": [one.id]},
        )
        # Each is judged on what the earlier ones did.
        two = self.finding("It lies")
        self.assert_refused(
            "Operation 2 .*cannot be declined: it is already being fixed",
            {"kind": "accept_findings", "finding_ids": [two.id]},
            {"kind": "decline_findings", "finding_ids": [two.id], "reason": "No."},
        )

    def decision(self, finding) -> dict:
        """What a decision left on a finding and in its last event, but for its time and its task."""

        stored = self.fresh(finding)
        event = self.store.list_finding_events(finding.id)[-1]
        apart = {"finding_key", "task_key", "proposal_id"}
        return {
            "finding": (stored.decision, stored.decline_reason, stored.duplicate_of, stored.decided_by),
            "event": (event.event_type, {k: v for k, v in event.payload.items() if k not in apart}),
        }

    def test_confirming_accepts_them_into_one_task_as_the_command_does(self) -> None:
        hand = [self.finding("A"), self.finding("B")]
        proposed = [self.finding("C"), self.finding("D")]
        made = self.ada.accept_findings(hand, title="Make it honest").task
        proposal = self.propose(
            {"kind": "accept_findings", "finding_ids": [f.finding_key for f in proposed], "title": "Make it honest"}
        )
        decided = self.confirming.confirm(proposal.id)
        self.assertEqual(decided.state, "confirmed")
        task = self.store.get_task(decided.outcome["applied"][0]["task_id"])
        for of in ("title", "status", "task_type", "sprint_id", "created_by", "responsible_id"):
            self.assertEqual(getattr(task, of), getattr(made, of), of)
        for finding in proposed:
            self.assertEqual(self.fresh(finding).task_key, task.task_key)
            self.assertIn(f"{finding.finding_key}: {finding.title} no longer occurs.", task.acceptance_criteria)
            self.assertEqual(self.decision(finding), self.decision(hand[0]))
            self.assertEqual(self.store.list_finding_events(finding.id)[-1].payload["proposal_id"], proposal.id)

    def test_confirming_declines_them_as_the_command_does(self) -> None:
        hand = self.finding("A")
        proposed = [self.finding("C"), self.finding("D")]
        self.ada.decline_finding(hand, "By design.")
        proposal = self.propose(
            {"kind": "decline_findings", "finding_ids": [f.id for f in proposed], "reason": "By design."}
        )
        self.assertEqual(self.confirming.confirm(proposal.id).state, "confirmed")
        for finding in proposed:
            self.assertEqual(self.decision(finding), self.decision(hand))
        self.assertEqual(self.decision(hand)["finding"], ("declined", "By design.", None, "ada"))

    def test_a_finding_decided_meanwhile_fails_the_whole_proposal(self) -> None:
        def cancelled(finding) -> None:
            task = self.ada.accept_findings([finding]).task
            self.ada.cancel_task(task)

        decisions = {
            "accepted into P-": lambda f: self.ada.accept_findings([f]),
            "declined": lambda f: self.ada.decline_finding(f, "No."),
            "marked a duplicate of P-F": lambda f: self.ada.mark_duplicate(f, self.finding("The first of them")),
            # Open again, and a person had decided it all the same.
            r"accepted into P-\d+": cancelled,
        }
        for number, (how, decide) in enumerate(decisions.items()):
            for kind in ({"kind": "accept_findings"}, {"kind": "decline_findings", "reason": "No."}):
                with self.subTest(how=how, kind=kind["kind"]):
                    free = self.finding(f"Free {number} {kind['kind']}")
                    taken = self.finding(f"Taken {number} {kind['kind']}")
                    proposal = self.propose(
                        {"kind": "create_sprint", "title": "Sprint 3"},
                        {**kind, "finding_ids": [free.finding_key, taken.finding_key]},
                    )
                    decide(self.fresh(taken))
                    self.assert_fails_whole(
                        proposal, f"^{taken.finding_key} was decided after this was proposed: {how}"
                    )
                    self.assertIsNone(self.fresh(free).decision)
                    self.assertIsNone(self.store.get_sprint("sprint-sprint-3"))

    def test_a_decision_taken_back_leaves_the_finding_as_it_was_proposed(self) -> None:
        finding = self.finding()
        proposal = self.propose({"kind": "accept_findings", "finding_ids": [finding.id]})
        self.ada.decline_finding(self.fresh(finding), "No.")
        self.ada.undo_finding_decision(self.fresh(finding))
        self.assertEqual(self.confirming.confirm(proposal.id).state, "confirmed")

    def test_a_proposal_nobody_confirms_decides_nothing(self) -> None:
        finding = self.finding()
        proposal = self.propose({"kind": "decline_findings", "finding_ids": [finding.id], "reason": "No."})
        decided = Proposals(self.store, via="policy", actor="foreman").confirm(proposal.id)
        self.assertEqual(decided.state, "failed")
        self.assertIn("Only a person may decline a finding", decided.outcome["failed"]["reason"])
        self.assertIsNone(self.fresh(finding).decision)


class ManagerSessionTests(ProposedCase):
    """What the manager's own session reads and may do about them."""

    SESSION = {"FOREMAN_MANAGER_SESSION": "p1", "FOREMAN_MANAGER_TURN": "turn-7"}
    run_cli = ProposalCliTests.run_cli
    document = ProposalCliTests.document

    def test_it_reads_the_question_and_the_findings_and_decides_neither(self) -> None:
        self.asking()
        finding = self.finding()
        before = self.snapshot()
        for argv, says in (
            (("task", "show", "q1"), "2. A file"),
            (("finding", "list", "p1"), finding.finding_key),
            (("finding", "show", finding.finding_key, "--project", "p1"), "It breaks"),
        ):
            with self.subTest(argv=argv):
                code, out, err = self.run_cli(*argv, "--db", self.db_path, env=self.SESSION)
                self.assertEqual(code, 0, err)
                self.assertIn(says, out)
        for argv in (
            ("task", "answer", "q1", "--option", "1"),
            ("finding", "accept", finding.finding_key),
            ("finding", "decline", finding.finding_key, "--reason", "No."),
            ("finding", "duplicate", finding.finding_key, "--of", finding.finding_key),
            ("finding", "severity", finding.finding_key, "S1"),
            ("finding", "undo", finding.finding_key),
        ):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv, "--db", self.db_path, env=self.SESSION)
                self.assertEqual(code, 1)
                self.assertIn("refused. Foreman's manager cannot change project state itself.", err)
        self.assertEqual(self.snapshot(), before)

    def test_the_command_line_says_each_in_plain_words(self) -> None:
        task, one, two = self.asking(), self.finding("It breaks"), self.finding("It lies")
        code, out, err = self.run_cli(
            "proposal", "create", "p1", "--json", "-", "--db", self.db_path, env=self.SESSION,
            stdin=self.document(
                {"kind": "answer_question", "task_id": "q1", "about": "work", "option": 2, "text": "Under /var."},
                {"kind": "accept_findings", "finding_ids": [one.finding_key], "title": "Mend it"},
                {"kind": "decline_findings", "finding_ids": [two.finding_key], "reason": "By design."},
            ),
        )
        self.assertEqual(code, 0, err)
        self.assertIn(
            f'1. Answer {task.task_key} Q1: asked "Which store holds it?"; answer with option 2 ("A file") and '
            'the words "Under /var.". The question is about how the work is done',
            out,
        )
        self.assertIn(
            f'2. Accept {one.finding_key} It breaks into a new fix task in the backlog, "Mend it"', out
        )
        self.assertIn(f"3. Decline {two.finding_key} It lies: By design.", out)


def test_a_session_with_its_own_database_login_proposes_them(createrole_server, served_address, tmp_path) -> None:
    """The manager's login changes no lease and reads neither worker steps nor people: proposing needs none of it."""

    with ForemanStore(served_address) as store:
        store.initialize()
        project = store.save_project(
            Project(id="p1", name="P", repo_path=str(tmp_path), workflow_id="development")
        )
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        mia = _person(store, "mia")
        store.set_project_member(ProjectMember(project_id="p1", person_id=mia.id, role="member"))
        store.save_task(Task(id="q1", sprint_id="s1", project_id="p1", title="Q1", status="in_progress"))
        ask(store, "q1", WHICH_STORE, "run-q1")
        found_at = store.save_task(
            Task(id="t1", sprint_id="s1", project_id="p1", title="T1", status="done", responsible_id=mia.id)
        )
        reporting = Mutations(store, via="cli", actor="ada")
        one, two = (
            reporting.report_finding(project, title=title, severity="S2", found_task=found_at).finding
            for title in ("It breaks", "It lies")
        )
    login = make_session_login(served_address)
    assert login is not None
    try:
        with ForemanStore(login.location) as session:
            proposal = Proposals(session, via="cli", actor="manager").create(
                session.get_project("p1"),
                reason="Because.",
                operations=[
                    {"kind": "answer_question", "task_id": "q1", "about": "work", "option": 1},
                    {"kind": "accept_findings", "finding_ids": [one.finding_key]},
                    {"kind": "decline_findings", "finding_ids": [two.finding_key], "reason": "By design."},
                ],
                proposed_by=MANAGER,
            )
    finally:
        login.drop()
    with ForemanStore(served_address) as store:
        assert store.get_task("q1").status == "blocked"
        assert store.get_finding(one.id).decision is None
        decided = Proposals(store, via="dashboard", actor="ada").confirm(proposal.id)
        assert decided.state == "confirmed", decided.outcome
        assert store.get_task("q1").status == "in_progress"
        # The fix is Mia's, as it is when the finding is accepted by hand.
        assert store.get_task(decided.outcome["applied"][1]["task_id"]).responsible_id == mia.id
        assert store.get_finding(two.id).decision == "declined"


def test_a_dry_run_still_refuses_a_task_an_engine_holds(store: ForemanStore, tmp_path) -> None:
    store.save_project(Project(id="p1", name="P", repo_path=str(tmp_path), workflow_id="development"))
    store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
    store.save_task(Task(id="q1", sprint_id="s1", project_id="p1", title="Q1", status="in_progress"))
    ask(store, "q1", WHICH_STORE, "run-q1")
    held = {
        "project_id": "p1", "resource_type": "task", "resource_id": "q1",
        "holder_id": "engine-1", "lease_token": "token-1",
    }
    assert store.acquire_lease(**held) is not None
    checking = Proposals(store, via="cli", actor="manager")
    answer = [{"kind": "answer_question", "task_id": "q1", "about": "work", "option": 1}]
    with pytest.raises(ProposalError, match="held by an engine"):
        checking.create(store.get_project("p1"), reason="Because.", operations=answer, proposed_by=MANAGER)
    assert store.release_lease(**held)
    proposal = checking.create(
        store.get_project("p1"), reason="Because.", operations=answer, proposed_by=MANAGER
    )
    assert proposal.state == "proposed"


if __name__ == "__main__":
    unittest.main()

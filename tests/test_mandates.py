"""A person puts the manager in charge, and Foreman holds it to what they allowed (ADR manager-in-charge).

The record and who may give it, what is applied at once and what waits, whose
name is on what was done, and when it ends.
"""

from __future__ import annotations

import json
import subprocess
import threading
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

from foreman.cli.tasks.timeline import describe_timeline
from foreman.domain.actors import person_actor
from foreman.domain.blocks import Block
from foreman.domain.mandates import MANAGER_ACTOR, start_of_day, start_of_next_day
from foreman.domain.models import Sprint
from foreman.manager.alone import ALONE, ASKS
from foreman.manager.proposals import OPERATION_KINDS, Proposals
from foreman.mutations import MutationError, Mutations, NotAllowed, people
from foreman.mutations.mandates import end_what_is_over
from foreman.services import Services
from foreman.services.task_reads import TaskReads
from foreman.store import ForemanStore
from test_proposed_answers_and_findings import WHICH_STORE, ProposedCase, ask


class MandateCase(ProposedCase):
    """Project ``p1``: ``s1`` active and ``s2`` planned are covered, ``s3`` is not. Olga owns it, Mia is a member."""

    def setUp(self) -> None:
        super().setUp()
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint 1", status="active", order_index=1))
        self.store.save_sprint(Sprint(id="s2", project_id="p1", title="Sprint 2", status="planned", order_index=2))
        self.store.save_sprint(Sprint(id="s3", project_id="p1", title="Sprint 3", status="planned", order_index=3))
        self.root = self.person("root", administrator=True)
        self.olga, self.mia = self.person("olga"), self.person("mia")
        by_root = Mutations(self.store, via="cli", person=self.root)
        by_root.add_member(self.project, "olga", "owner")
        by_root.add_member(self.project, "mia", "member")

    def person(self, login: str, *, administrator: bool = False):
        people.add_person(self.store, login=login, name=login.title(), administrator=administrator, actor="tests")
        return self.store.get_person_by_login(login)

    def by(self, person, **kwargs) -> Mutations:
        return Mutations(self.store, via="cli", actor=person_actor(person.id), person=person, **kwargs)

    def give(self, person=None, **fields):
        wanted = {"goal": "Ship the importer.", "sprint_ids": ["s1", "s2"], "until": "finished", "daily_limit_usd": 20}
        return self.by(person or self.olga).give_mandate(self.project, **{**wanted, **fields})

    def settled(self, *operations, reason="It is the order the importer needs."):
        proposal = self.propose(*operations, reason=reason)
        return Proposals(self.store, via="cli").settle(proposal.id)

    def assert_applied(self, *operations, **kwargs):
        proposal = self.settled(*operations, **kwargs)
        self.assertEqual(proposal.state, "confirmed", (proposal.waits, proposal.outcome))
        return proposal

    def assert_waits(self, pattern: str, *operations, index: int | None = 0):
        before = self.snapshot()
        proposal = self.settled(*operations)
        self.assertEqual(proposal.state, "proposed", proposal.outcome)
        self.assertRegex(proposal.waits["why"], pattern)
        self.assertEqual(proposal.waits["index"], index)
        if index is not None:
            self.assertEqual(proposal.waits["kind"], operations[index]["kind"])
            self.assertEqual(self.snapshot(), before, "a proposal that waits changed the project")
        self.assertEqual(self.store.list_mandate_decisions(self.store.list_mandates("p1")[0].id), [])
        return proposal


class GivingTests(MandateCase):
    def test_an_owner_or_an_administrator_gives_it_and_it_is_kept_as_they_said(self) -> None:
        mandate = self.give(until=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat())
        kept = self.store.running_mandate("p1")
        self.assertEqual(kept.id, mandate.id)
        self.assertEqual((kept.goal, kept.sprint_ids, kept.daily_limit_usd), ("Ship the importer.", ("s1", "s2"), 20.0))
        self.assertEqual(kept.given_by, person_actor(self.olga.id))
        self.assertIsNotNone(kept.until_at)
        self.by(self.root).end_mandate(self.project, reason="Enough.")
        ended = self.store.get_mandate(mandate.id)
        self.assertEqual((ended.ended_by, ended.ended_kind, ended.ended_why), (person_actor(self.root.id), "person", "Enough."))
        self.assertIsNone(self.store.running_mandate("p1"))
        self.assertEqual(self.give(self.root).given_by, person_actor(self.root.id))

    def test_a_member_the_manager_an_agent_a_script_and_nobody_are_refused(self) -> None:
        acts = {
            "member": lambda: self.by(self.mia),
            "manager": lambda: Mutations(self.store, via="cli", actor=MANAGER_ACTOR, role="manager", person=self.olga),
            "agent": lambda: Mutations(self.store, via="cli", actor="agent:developer"),
            "script": lambda: self.by(self.olga, decides_gates=False),
        }
        wanted = {"goal": "G", "sprint_ids": ["s1"], "until": "finished", "daily_limit_usd": 1}
        for name, mutations in acts.items():
            with self.subTest(name), self.assertRaises(NotAllowed):
                mutations().give_mandate(self.project, **wanted)
        with self.assertRaisesRegex(NotAllowed, "Sign in first"):
            Mutations(self.store, via="cli").give_mandate(self.project, **wanted)
        self.give()
        for name, mutations in acts.items():
            with self.subTest(name), self.assertRaises(NotAllowed):
                mutations().change_mandate(self.project, {"daily_limit_usd": 500})
            with self.subTest(name), self.assertRaises(NotAllowed):
                mutations().end_mandate(self.project)
        self.assertEqual(self.store.running_mandate("p1").daily_limit_usd, 20)

    def test_what_it_needs_is_asked_for(self) -> None:
        for fields, pattern in (
            ({"goal": "  "}, "a goal is required"),
            ({"sprint_ids": []}, "at least one sprint"),
            ({"sprint_ids": ["x1"]}, "no sprint x1"),
            ({"until": "yesterday"}, "until when"),
            ({"until": "2020-01-01T00:00"}, "has passed already"),
            ({"daily_limit_usd": 0}, "above 0"),
            ({"daily_limit_usd": "nan"}, "above 0"),
            ({"daily_limit_usd": None}, "above 0"),
        ):
            with self.subTest(fields), self.assertRaisesRegex(MutationError, pattern):
                self.give(**fields)
        self.assertIsNone(self.store.running_mandate("p1"))

    def test_one_runs_at_a_time_and_another_person_may_change_it(self) -> None:
        mandate = self.give()
        with self.assertRaisesRegex(MutationError, "already in charge"):
            self.give(self.root)
        changed = self.by(self.root).change_mandate(self.project, {"daily_limit_usd": 35, "sprint_ids": ["s1", "s3"]})
        self.assertEqual((changed.id, changed.daily_limit_usd, changed.sprint_ids), (mandate.id, 35, ("s1", "s3")))
        self.assertEqual(changed.given_by, person_actor(self.olga.id))
        self.assertEqual(changed.changed_by, person_actor(self.root.id))
        with self.assertRaisesRegex(MutationError, "what to change"):
            self.by(self.olga).change_mandate(self.project, {})
        with self.assertRaisesRegex(MutationError, "no given_by"):
            self.by(self.olga).change_mandate(self.project, {"given_by": "person:x"})

    def test_each_is_an_event_of_the_project(self) -> None:
        self.give()
        self.by(self.olga).change_mandate(self.project, {"goal": "Ship it all."})
        self.by(self.olga).end_mandate(self.project)
        events = [event for event in self.store.list_events(project_id="p1") if event.event_type.startswith("mandate.")]
        self.assertEqual([event.event_type for event in events], ["mandate.given", "mandate.changed", "mandate.ended"])
        self.assertEqual({event.payload["by"] for event in events}, {person_actor(self.olga.id)})


class VocabularyTests(unittest.TestCase):
    def test_every_kind_is_either_decided_alone_or_asked(self) -> None:
        """A kind added to the vocabulary fails here until somebody decides which it is."""

        self.assertEqual(set(ALONE) | set(ASKS), set(OPERATION_KINDS))
        self.assertEqual(set(ALONE) & set(ASKS), set())


class SettlingTests(MandateCase):
    def test_every_kind_in_the_vocabulary(self) -> None:
        """Each kind once, allowed or not, as the table of the task says."""

        self.give()
        self.task("t1", "todo")
        self.task("t2", "todo")
        self.task("running", "todo")
        self.task("parked", "blocked", blocked_reason="Parked.", block=Block(kind="person"))
        self.task("closed", "done")
        self.task("mine", "todo")
        self.gate_task("gate1")
        self.gate_task("gate2")
        self.asking("q1")
        filed, declinable = self.file("Filed"), self.file("Declinable")
        first, second, third = self.finding("One"), self.finding("Two"), self.finding("Three")
        by_person = self.by(self.olga).accept_findings([third]).task
        cases = {
            "create_sprint": ({"title": "New"}, False),
            "edit_sprint": ({"sprint_id": "s2", "goal": "Other"}, False),
            "activate_sprint": ({"sprint_id": "s2"}, True),
            "finish_sprint": ({"sprint_id": "s1"}, True),
            "file_task": ({"title": "Later"}, True),
            "add_task": ({"sprint_id": "s1", "title": "Now"}, False),
            "accept_task": ({"task_id": filed.id}, False),
            "decline_task": ({"task_id": declinable.id}, False),
            "plan_tasks": ({"task_ids": [by_person.id], "sprint_id": "s2"}, True),
            "unplan_task": ({"task_id": "t2"}, False),
            "edit_task": ({"task_id": "t1", "priority": 7, "depends_on_task_ids": ["t2"]}, True),
            "block_task": ({"task_id": "t2", "reason": "Wait."}, True),
            "unblock_task": ({"task_id": "parked"}, True),
            "cancel_task": ({"task_id": "mine"}, False),
            "complete_task": ({"task_id": "mine", "reason": "By hand."}, False),
            "reopen_task": ({"task_id": "closed"}, False),
            "send_back": ({"task_id": "gate1", "guidance": "Tighter."}, True),
            "approve_gate": ({"task_id": "gate2"}, False),
            "answer_question": ({"task_id": "q1", "option": 1, "about": "work"}, True),
            "accept_findings": ({"finding_ids": [first.finding_key]}, True),
            "decline_findings": ({"finding_ids": [second.finding_key], "reason": "Not so."}, True),
        }
        self.assertEqual(set(cases), set(OPERATION_KINDS), "a kind of operation has no case here")
        sprints = {"activate_sprint", "finish_sprint"}
        for kind, (fields, alone) in cases.items():
            if kind in sprints:
                continue
            with self.subTest(kind):
                proposal = self.settled({"kind": kind, **fields})
                self.assertEqual(proposal.state, "confirmed" if alone else "proposed", (proposal.waits, proposal.outcome))
                self.assertEqual(proposal.waits is None, alone)
                if not alone:
                    self.assertEqual(proposal.waits["kind"], kind)
        # The sprints go together: the covered one is closed to start the next.
        for task in self.store.list_tasks(sprint_id="s1"):
            self.store.save_task(self.as_done(task))
        proposal = self.settled({"kind": "finish_sprint", "sprint_id": "s1"}, {"kind": "activate_sprint", "sprint_id": "s2"})
        self.assertEqual(proposal.state, "confirmed", (proposal.waits, proposal.outcome))
        self.assertEqual(self.store.get_sprint("s1").status, "completed")
        self.assertEqual(self.store.get_sprint("s2").status, "active")

    @staticmethod
    def as_done(task):
        task.status, task.blocked_reason, task.block = "done", None, None
        return task

    def test_one_operation_that_asks_makes_the_whole_proposal_wait(self) -> None:
        self.give()
        self.task("t1", "todo")
        proposal = self.assert_waits(
            "Cancelling a task asks a person",
            {"kind": "edit_task", "task_id": "t1", "priority": 9},
            {"kind": "block_task", "task_id": "t1", "reason": "Wait."},
            {"kind": "cancel_task", "task_id": "t1"},
            index=2,
        )
        self.assertEqual(self.store.get_task("t1").priority, 0)
        # A person confirms it as they would any other, and it is theirs.
        decided = Proposals(self.store, via="cli", actor=person_actor(self.olga.id), person=self.olga).confirm(proposal.id)
        self.assertEqual((decided.state, decided.decided_by), ("confirmed", person_actor(self.olga.id)))
        self.assertIsNone(decided.mandate_id)

    def test_what_the_mandate_does_not_cover_waits(self) -> None:
        self.give()
        self.task("out", "todo", sprint="s3")
        self.task("parked", "blocked", sprint="s3", blocked_reason="Parked.", block=Block(kind="person"))
        self.task("q3", "blocked", sprint="s3")
        ask(self.store, "q3", WHICH_STORE, "run-q3")
        task = self.store.get_task("q3")
        task.sprint_id = "s3"
        self.store.save_task(task)
        made = self.by(self.olga).accept_findings([self.finding()]).task
        for operation in (
            {"kind": "edit_task", "task_id": "out", "priority": 3},
            {"kind": "block_task", "task_id": "out", "reason": "No."},
            {"kind": "unblock_task", "task_id": "parked"},
            {"kind": "send_back", "task_id": "parked", "guidance": "Again."},
            {"kind": "answer_question", "task_id": "q3", "option": 1, "about": "work"},
            {"kind": "activate_sprint", "sprint_id": "s3"},
            {"kind": "finish_sprint", "sprint_id": "s3"},
            {"kind": "plan_tasks", "task_ids": [made.id], "sprint_id": "s3"},
        ):
            if operation["kind"] == "activate_sprint":
                self.by(self.olga).transition_sprint(self.store.get_sprint("s1"), "cancelled")
            if operation["kind"] == "finish_sprint":
                self.by(self.olga).transition_sprint(self.store.get_sprint("s3"), "active")
            with self.subTest(operation["kind"]):
                if operation["kind"] == "finish_sprint":
                    for left in self.store.list_tasks(sprint_id="s3"):
                        self.store.save_task(self.as_done(left))
                self.assert_waits("in charge of", operation)

    def test_the_part_of_an_allowed_kind_that_asks(self) -> None:
        self.give()
        self.task("t1", "todo")
        self.asking("q1")
        other = self.file("Ordinary", accept=True)
        for pattern, operation in (
            ("more than the task's priority", {"kind": "edit_task", "task_id": "t1", "priority": 2, "title": "Other"}),
            ("what the product does", {"kind": "answer_question", "task_id": "q1", "option": 1, "about": "product"}),
            ("waits in the backlog", {"kind": "file_task", "title": "New", "accept": True}),
            ("not made of accepted findings", {"kind": "plan_tasks", "task_ids": [other.id], "sprint_id": "s1"}),
            ("Making a sprint", {"kind": "plan_tasks", "task_ids": [other.id], "new_sprint": {"title": "N"}}),
        ):
            with self.subTest(pattern):
                self.assert_waits(pattern, operation)

    def test_a_sprint_is_closed_only_done_and_only_to_start_the_next(self) -> None:
        self.give()
        self.task("t1", "done")
        finish, start = {"kind": "finish_sprint", "sprint_id": "s1"}, {"kind": "activate_sprint", "sprint_id": "s2"}
        self.task("t3", "todo", sprint="s2")
        self.assert_waits("only to start the next one it was given, 'Sprint 2'", finish)
        by_olga = self.by(self.olga)
        by_olga.change_mandate(self.project, {"sprint_ids": ["s1"], "until": "2099-01-01T00:00"})
        self.assert_waits("last sprint the manager is in charge of", finish)
        by_olga.change_mandate(self.project, {"sprint_ids": ["s1", "s2"]})
        self.assert_applied(finish, start)

    def test_work_it_files_waits_for_a_person_whatever_the_projects_triage(self) -> None:
        self.project.settings = {**self.project.settings, "triage": "auto"}
        self.store.save_project(self.project)
        self.give()
        proposal = self.assert_applied({"kind": "file_task", "title": "Later"})
        task = self.store.get_task(proposal.outcome["applied"][0]["task_id"])
        self.assertEqual((task.status, task.created_by), ("triage", MANAGER_ACTOR))

    def test_only_what_the_manager_proposed_is_settled(self) -> None:
        self.give()
        self.task("t1", "todo")
        proposal = self.propose({"kind": "edit_task", "task_id": "t1", "priority": 1}, proposed_by="api:script")
        self.assertEqual(Proposals(self.store, via="cli").settle(proposal.id).state, "proposed")


class WhenItDoesNotHoldTests(MandateCase):
    EDIT = {"kind": "edit_task", "task_id": "t1", "priority": 4}

    def setUp(self) -> None:
        super().setUp()
        self.task("t1", "todo")

    def test_without_one_and_after_its_end_every_proposal_waits_as_before(self) -> None:
        proposal = self.settled(self.EDIT)
        self.assertEqual((proposal.state, proposal.waits), ("proposed", None))
        self.give()
        self.by(self.olga).end_mandate(self.project)
        proposal = self.settled(self.EDIT)
        self.assertEqual((proposal.state, proposal.waits), ("proposed", None))
        self.assertEqual(self.store.get_task("t1").priority, 0)

    def test_it_ends_at_its_time(self) -> None:
        mandate = self.give(until=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
        proposal = self.propose(self.EDIT)
        later = Proposals(self.store, via="cli", now=lambda: datetime.now(timezone.utc) + timedelta(hours=2))
        decided = later.settle(proposal.id)
        self.assertEqual(decided.state, "proposed")
        self.assertRegex(decided.waits["why"], "no longer in charge. Its time came")
        self.assertEqual(self.store.get_mandate(mandate.id).ended_kind, "time")

    def test_it_ends_when_the_work_of_its_sprints_is_finished(self) -> None:
        self.task("t3", "todo", sprint="s2")
        mandate = self.give()
        self.task("t1", "done")
        self.assertIsNotNone(end_what_is_over(self.store, "p1"))
        self.task("t3", "cancelled", sprint="s2")
        self.assertIsNone(end_what_is_over(self.store, "p1"))
        ended = self.store.get_mandate(mandate.id)
        self.assertEqual((ended.ended_kind, ended.ended_by), ("work_finished", "foreman"))

    def test_it_ends_in_the_moment_the_person_who_gave_it_loses_the_right(self) -> None:
        by_root = self.by(self.root)
        loses = {
            "made a member": lambda: by_root.set_member_role(self.project, self.olga.id, "member"),
            "removed": lambda: by_root.remove_member(self.project, self.olga.id),
            "disabled": lambda: people.disable_person(self.store, "olga"),
        }
        for how, lose in loses.items():
            with self.subTest(how):
                if self.store.get_project_member("p1", self.olga.id) is None:
                    by_root.add_member(self.project, "olga", "owner")
                else:
                    by_root.set_member_role(self.project, self.olga.id, "owner")
                mandate = self.give()
                lose()
                ended = self.store.get_mandate(mandate.id)
                self.assertEqual(ended.ended_kind, "right_lost")
                self.assertRegex(ended.ended_why, "disabled" if how == "disabled" else "no longer an owner")
                self.assertEqual(self.settled(self.EDIT).state, "proposed")

    def test_an_administrator_who_stops_being_one_ends_theirs(self) -> None:
        second = self.person("second", administrator=True)
        mandate = self.give(second)
        people.set_administrator(self.store, "second", False)
        self.assertEqual(self.store.get_mandate(mandate.id).ended_kind, "right_lost")

    def test_a_right_lost_by_any_other_way_is_seen_when_a_proposal_is_settled(self) -> None:
        mandate = self.give()
        member = self.store.get_project_member("p1", self.olga.id)
        member.role = "member"
        self.store.set_project_member(member)
        proposal = self.settled(self.EDIT)
        self.assertRegex(proposal.waits["why"], "no longer an owner")
        self.assertEqual(self.store.get_mandate(mandate.id).ended_kind, "right_lost")
        self.assertEqual(self.store.get_task("t1").priority, 0)

    def test_ending_it_at_the_same_moment_lets_no_change_through_afterwards(self) -> None:
        """A person's end comes before the whole decision or after it: never between the check and the change."""

        from foreman.manager import proposals as module

        mandate = self.give()
        proposal = self.propose(self.EDIT)
        order: list[str] = []
        judged = threading.Event()

        def end() -> None:
            judged.wait(20)
            with ForemanStore(self.db_path) as other:
                Mutations(other, via="cli", actor=person_actor(self.olga.id), person=self.olga).end_mandate(self.project)
            order.append("ended")

        original = module.apply_operation

        def applying(*args, **kwargs):
            judged.set()
            ending.join(0.5)  # It has to wait for this transaction.
            self.assertTrue(ending.is_alive(), "the mandate ended inside a decision made under it")
            result = original(*args, **kwargs)
            order.append("applied")
            return result

        ending = threading.Thread(target=end)
        ending.start()
        with unittest.mock.patch.object(module, "apply_operation", applying):
            decided = Proposals(self.store, via="cli").settle(proposal.id)
        ending.join(20)
        self.assertEqual(order, ["applied", "ended"])
        self.assertEqual(decided.state, "confirmed")
        self.assertGreaterEqual(
            datetime.fromisoformat(self.store.get_mandate(mandate.id).ended_at), datetime.fromisoformat(decided.decided_at)
        )
        self.assertEqual(self.settled({**self.EDIT, "priority": 8}).state, "proposed")
        self.assertEqual(self.store.get_task("t1").priority, 4)


class RecordTests(MandateCase):
    def test_everything_applied_is_the_managers_for_the_person_with_the_mandate_and_why(self) -> None:
        mandate = self.give()
        self.task("t1", "todo")
        self.task("parked", "blocked", blocked_reason="Parked.", block=Block(kind="person"))
        self.gate_task("gate1")
        self.asking("q1")
        first, second = self.finding("One"), self.finding("Two")
        seen = {event.id for event in self.store.list_events(project_id="p1")}
        why = "The importer needs these first."
        proposal = self.assert_applied(
            {"kind": "edit_task", "task_id": "t1", "priority": 7},
            {"kind": "block_task", "task_id": "t1", "reason": "Wait for the schema."},
            {"kind": "unblock_task", "task_id": "parked"},
            {"kind": "send_back", "task_id": "gate1", "guidance": "Tighter."},
            {"kind": "answer_question", "task_id": "q1", "option": 1, "about": "work"},
            {"kind": "accept_findings", "finding_ids": [first.finding_key]},
            {"kind": "decline_findings", "finding_ids": [second.finding_key], "reason": "Not so."},
            reason=why,
        )
        self.assertEqual(proposal.decided_by, MANAGER_ACTOR)
        self.assertEqual((proposal.mandate_id, proposal.on_behalf_of, proposal.reason), (mandate.id, self.olga.id, why))
        new = [event for event in self.store.list_events(project_id="p1") if event.id not in seen]
        self.assertGreaterEqual(len(new), 7)
        olga = person_actor(self.olga.id)
        for event in new:
            with self.subTest(event.event_type):
                self.assertEqual(
                    (event.payload["mandate_id"], event.payload["on_behalf_of"], event.payload["mandate_why"]),
                    (mandate.id, self.olga.id, why),
                )
                self.assertNotIn(olga, {event.payload.get("by"), event.payload.get("decided_by"), event.payload.get("answered_by")})
        for task_id in ("t1", "parked", "gate1", "q1"):
            moves = [move for move in self.store.transitions(task_id) if move.actor]
            self.assertNotIn(olga, {move.actor for move in moves}, task_id)
            facts = self.store.facts(task_id)
            self.assertNotIn(olga, {fact.actor for fact in facts}, task_id)
            self.assertNotIn("person_said", {fact.level for fact in facts if fact.actor == MANAGER_ACTOR}, task_id)
        self.assertEqual(self.fresh(first).decided_by, MANAGER_ACTOR)
        self.assertEqual(self.fresh(second).decided_by, MANAGER_ACTOR)
        decisions = self.store.list_mandate_decisions(mandate.id)
        self.assertEqual(len(decisions), 7)
        self.assertEqual({(item.why, item.on_behalf_of) for item in decisions}, {(why, olga)})
        self.assertEqual(decisions[-1].what, f"Set the priority of {self.store.get_task('t1').task_key or 'T1'} to 7.")

    def test_activity_and_the_timeline_show_it_as_the_managers(self) -> None:
        mandate = self.give()
        self.task("t1", "todo")
        self.task("parked", "blocked", blocked_reason="Parked.", block=Block(kind="person"))
        self.gate_task("gate1")
        self.asking("q1")
        one, two = self.finding("One"), self.finding("Two")
        why, olga = "The importer needs these first.", person_actor(self.olga.id)
        self.assert_applied(
            {"kind": "edit_task", "task_id": "t1", "priority": 7},
            {"kind": "block_task", "task_id": "t1", "reason": "Wait for the schema."},
            {"kind": "unblock_task", "task_id": "parked"},
            {"kind": "send_back", "task_id": "gate1", "guidance": "Tighter."},
            {"kind": "answer_question", "task_id": "q1", "option": 1, "about": "work"},
            {"kind": "accept_findings", "finding_ids": [one.finding_key]},
            {"kind": "decline_findings", "finding_ids": [two.finding_key], "reason": "Not so."},
            {"kind": "file_task", "title": "Read the old files too"},
            reason=why,
        )
        activity = Services(self.store).activity
        rows = activity.list_activity(project_id="p1", limit=200)["items"]
        decided = [row for row in rows if row["mandate_id"] and row["source"] != "mandate"]
        self.assertEqual(
            sorted(row["kind"] for row in decided),
            ["decided.answer_question", "decided.block_task", "decided.edit_task", "decided.file_task",
             "decided.send_back", "decided.unblock_task", "finding.accepted", "finding.declined", "task_filed"],
        )  # fmt: skip
        # Nobody confirmed a plan, and the fix it filed is its own too.
        self.assertNotIn("plan_confirmed", {row["kind"] for row in rows})
        fix = self.fresh(one).task_key
        self.assertIn(fix, {row["task_key"] for row in decided if row["kind"] == "task_filed"})
        for row in decided:
            with self.subTest(row["kind"]):
                self.assertEqual(
                    (row["actor"], row["on_behalf_of"], row["mandate_id"], row["detail"]), ("manager", olga, mandate.id, why)
                )
        # Once each: what the operation left on the records has no second row, and no row is Olga's but the mandate's.
        about = [(row["kind"], row["task_id"]) for row in rows if row["task_id"] in ("t1", "parked", "gate1", "q1")]
        self.assertFalse({kind for kind, _ in about} & {"human.task_blocked", "human.task_unblocked", "plan_proposed"}, about)
        self.assertEqual([row["kind"] for row in rows if row["actor"] == olga], ["mandate.given"])
        self.assertNotIn("agent:manager", activity.list_actors("p1")["who"])
        by_manager = activity.list_activity(project_id="p1", by="manager", limit=200)["items"]
        self.assertLessEqual({row["id"] for row in decided}, {row["id"] for row in by_manager})

        for task in ("parked", "gate1", "q1"):
            self.store._write(lambda connection, task=task: connection.execute("UPDATE tasks SET sprint_id = 's1' WHERE id = %s", (task,)))
        reads = TaskReads(self.store)
        of_sprint = reads.list_sprint_activity("s1", limit=100, offset=0)
        by = {(item.task_id, item.outcome): (item.who, item.actor) for item in of_sprint.items}
        for what in (("t1", "blocked"), ("parked", "unblocked"), ("gate1", "deny"), ("q1", "answered")):
            self.assertEqual(by.get(what), ("manager", MANAGER_ACTOR), by)
        self.assertEqual({item.who for item in reads.list_sprint_activity("s1", limit=100, offset=0, by="manager").items}, {"manager"})
        self.assertNotIn("user", of_sprint.who)

        for task_id, operation in (("t1", "block_task"), ("parked", "unblock_task"), ("gate1", "send_back"), ("q1", "answer_question")):
            with self.subTest(task_id):
                timeline = Services(self.store).reports.timeline(task_id)
                entry = [entry for entry in timeline["entries"] if entry["kind"] == "decision"][-1]
                self.assertEqual(
                    (entry["operation"], entry["actor"], entry["on_behalf_of"], entry["why"], entry["mandate_id"]),
                    (operation, MANAGER_ACTOR, olga, why, mandate.id),
                )
                printed = "\n".join(describe_timeline(timeline))
                self.assertIn(f"by agent:manager on behalf of {olga}\n  {entry['what']}\n  Why: {why}\n  Mandate: {mandate.id}", printed)
                others = [entry for entry in timeline["entries"] if entry["kind"] != "decision"]
                self.assertNotIn(olga, json.dumps(others))

    def test_a_sprint_it_starts_and_the_mandate_itself_are_in_activity(self) -> None:
        mandate = self.give()
        self.assert_applied(
            {"kind": "finish_sprint", "sprint_id": "s1"}, {"kind": "activate_sprint", "sprint_id": "s2"}, reason="All of it landed."
        )
        self.by(self.olga).change_mandate(self.project, {"daily_limit_usd": 30})
        self.by(self.root).end_mandate(self.project, reason="I am back.")
        self.store.prune_old_events(project_id="p1", older_than=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
        listed = Services(self.store).activity.list_activity(project_id="p1", limit=200)["items"]
        rows = {row["kind"]: row for row in listed if row["sprint_id"] in (None, "s2")}
        rows["sprint_finished"] = next(row for row in listed if row["kind"] == "sprint_finished")
        for kind in ("sprint_finished", "sprint_started"):
            row = rows[kind]
            self.assertEqual((row["actor"], row["mandate_id"], row["detail"]), ("manager", mandate.id, "All of it landed."), kind)
            self.assertEqual(row["on_behalf_of"], person_actor(self.olga.id))
        self.assertEqual(rows["mandate.given"]["detail"], "Ship the importer.")
        self.assertEqual(rows["mandate.changed"]["actor"], person_actor(self.olga.id))
        self.assertEqual((rows["mandate.ended"]["actor"], rows["mandate.ended"]["detail"]), (person_actor(self.root.id), "I am back."))
        self.assertNotIn("plan_proposed", rows)

    def test_a_refused_operation_fails_the_proposal_under_the_managers_name(self) -> None:
        self.give()
        self.task("t1", "todo")
        proposal = self.propose(
            {"kind": "edit_task", "task_id": "t1", "priority": 7}, {"kind": "block_task", "task_id": "t1", "reason": "Wait."}
        )
        self.task("t1", "done")
        decided = Proposals(self.store, via="cli").settle(proposal.id)
        self.assertEqual((decided.state, decided.decided_by, decided.mandate_id), ("failed", MANAGER_ACTOR, None))
        self.assertEqual(self.store.list_mandate_decisions(self.store.running_mandate("p1").id), [])


class CircleTests(MandateCase):
    def setUp(self) -> None:
        super().setUp()
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "T")
        self.commit("first")
        self.git("branch", "feat/a")
        self.project.default_branch = "main"
        self.store.save_project(self.project)
        self.give()

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", self._temp.name, *args], check=True, capture_output=True)

    def commit(self, message: str, branch: str = "main") -> None:
        if branch != "main":
            self.git("checkout", "-q", branch)
        self.git("commit", "-q", "--allow-empty", "-m", message)
        if branch != "main":
            self.git("checkout", "-q", "main")

    def stuck(self, step: str = "develop"):
        return self.task(
            "t1", "blocked", blocked_reason="Stuck.", block=Block(kind="agent_blocker", step=step),
            workflow_current_step=step, branch_name="feat/a",
        )

    UNBLOCK = {"kind": "unblock_task", "task_id": "t1"}

    def test_the_third_with_no_new_commit_waits(self) -> None:
        for _ in range(2):
            self.stuck()
            self.assert_applied(self.UNBLOCK)
        self.stuck()
        proposal = self.settled({"kind": "send_back", "task_id": "t1", "guidance": "Try again."})
        self.assertEqual(proposal.state, "proposed")
        self.assertRegex(proposal.waits["why"], "2 times already and no new commit came of it")
        # Bringing the branch up to date with the default branch is no work of the task's.
        self.commit("elsewhere")
        self.git("checkout", "-q", "feat/a")
        self.git("merge", "-q", "--no-ff", "-m", "Merge main", "main")
        self.git("checkout", "-q", "main")
        self.assertEqual(self.settled(self.UNBLOCK).state, "proposed")
        # Another step is another matter, and a commit of its own starts the count again.
        self.stuck("code_review")
        self.assert_applied(self.UNBLOCK)
        self.stuck()
        self.commit("the work", "feat/a")
        self.assert_applied(self.UNBLOCK)

    def test_it_counts_the_ones_of_an_earlier_mandate_and_of_the_same_proposal(self) -> None:
        self.stuck()
        self.assert_applied(self.UNBLOCK)
        self.by(self.olga).end_mandate(self.project)
        self.give()
        self.stuck()
        proposal = self.settled(
            self.UNBLOCK,
            {"kind": "block_task", "task_id": "t1", "reason": "Hold."},
            self.UNBLOCK,
        )
        self.assertEqual(proposal.state, "confirmed", proposal.waits)


class DayTests(unittest.TestCase):
    def test_the_day_is_the_servers(self) -> None:
        now = datetime.now(timezone.utc)
        start, end = start_of_day(now), start_of_next_day(now)
        self.assertEqual((start.astimezone().hour, start.astimezone().minute), (0, 0))
        self.assertLessEqual(start, now)
        self.assertGreater(end, now)
        self.assertEqual(start.astimezone().date(), now.astimezone().date())


if __name__ == "__main__":
    unittest.main()

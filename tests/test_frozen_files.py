"""A step can freeze what it committed; frozen_touched is a fact and a merge check (ADR-0041 section 3, FOR-115)."""

from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from foreman.definitions.routes import parse_fact, words_of
from foreman.definitions.roles import scopes_may_overlap, write_scopes_of
from foreman.cli import main
from foreman.definitions.workflows import WorkflowLoadError, load_workflow_text, load_workflows
from foreman.domain.frozen import Frozen, FrozenPin, FrozenTouch
from foreman.domain.labels import patterns_may_overlap
from foreman.domain.merge_requirements import MergeRequirement
from foreman.domain.models import CompletionEvidence
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.builtins.completion import CompletionGuard
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
from foreman.repo.frozen import judge_touched, pin_files
from foreman.repo.git import head_sha
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

OUTCOMES = {"planner": ["done"], "developer": ["done"], "reviewer": ["done", "approve", "deny"]}
BRANCH_ROLES = {"planner", "developer"}

HEAD = """
[workflow]
id = "frozen"
name = "Frozen"
methodology = "development"

[[steps]]
id = "plan"
role = "planner"
freeze = true

[[steps]]
id = "develop"
role = "developer"

[[steps]]
id = "test"
role = "_builtin:run_tests"

[[steps]]
id = "merge"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "plan"
trigger = "completion:done"
to = "develop"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "merge"

[[transitions]]
from = "test"
trigger = "completion:failure"
to = "develop"

[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"

[[transitions]]
from = "merge"
trigger = "completion:failure"
to = "develop"

[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "develop"

[[transitions]]
from = "merge"
trigger = "completion:updated"
to = "test"
"""
BACK = """
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "plan"
when = ["frozen_touched"]
"""
FORWARD = """
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
"""
SCOPES = {"planner": "all", "developer": "all"}


def workflow(extra: str = BACK + FORWARD, *, scopes=SCOPES, head: str = HEAD, branch_roles=BRANCH_ROLES):
    return load_workflow_text(
        head + extra,
        "frozen.toml",
        role_outcomes=OUTCOMES,
        branch_roles=branch_roles,
        write_scopes=scopes,
    )


def refusal(extra: str = FORWARD, **kwargs) -> str:
    with unittest.TestCase().assertRaises(WorkflowLoadError) as caught:
        workflow(extra, **kwargs)
    return str(caught.exception)


class FreezeValidationTests(unittest.TestCase):
    def test_freeze_is_parsed(self) -> None:
        loaded = workflow()
        self.assertTrue(loaded.get_step("plan").freeze)
        self.assertFalse(loaded.get_step("develop").freeze)

    def test_freeze_is_true_or_false(self) -> None:
        for bad in ('"yes"', "1"):
            with self.subTest(bad=bad), self.assertRaisesRegex(WorkflowLoadError, "freeze must be true or false"):
                workflow(head=HEAD.replace("freeze = true", f"freeze = {bad}"))

    def test_a_step_that_is_not_an_agent_cannot_freeze(self) -> None:
        message = refusal(head=HEAD.replace('role = "_builtin:run_tests"', 'role = "_builtin:run_tests"\nfreeze = true'))
        self.assertIn("'test'", message)
        self.assertIn("not an agent", message)

    def test_a_role_that_does_not_commit_cannot_freeze(self) -> None:
        message = refusal(branch_roles={"developer"})
        self.assertIn("does not commit", message)

    def test_a_later_role_that_can_cover_the_scope_needs_a_frozen_touched_route(self) -> None:
        message = refusal()
        self.assertIn("'plan'", message)
        self.assertIn("'develop'", message)
        self.assertIn("frozen_touched", message)
        workflow(BACK + FORWARD)

    def test_the_message_names_every_step_that_needs_the_route(self) -> None:
        head = HEAD.replace(
            '[[steps]]\nid = "test"',
            '[[steps]]\nid = "polish"\nrole = "developer"\n\n[[steps]]\nid = "test"',
        )
        forward = """
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "polish"

[[transitions]]
from = "polish"
trigger = "completion:done"
to = "test"
"""
        message = refusal(forward, head=head, scopes=SCOPES)
        self.assertIn("'develop', 'polish'", message)
        # One route from each step satisfies it.
        routed = (
            BACK
            + "\n[[transitions]]\nfrom = \"develop\"\ntrigger = \"completion:done\"\nto = \"polish\"\n"
            + BACK.replace('"develop"', '"polish"')
            + "\n[[transitions]]\nfrom = \"polish\"\ntrigger = \"completion:done\"\nto = \"test\"\n"
        )
        workflow(routed, head=head)

    def test_a_route_testing_the_fact_negated_does_not_count(self) -> None:
        message = refusal(BACK.replace('"frozen_touched"', '"not:frozen_touched"') + FORWARD)
        self.assertIn("'develop'", message)

    def test_roles_whose_scopes_cannot_overlap_need_no_route(self) -> None:
        planner = {"planner": ("docs/**", "specs/*.md"), "developer": ("src/**", "tests/**")}
        workflow(FORWARD, scopes=planner)
        # A role that changes nothing never needs one.
        workflow(FORWARD, scopes={"planner": "all", "developer": "none"})

    def test_overlapping_patterns_need_one(self) -> None:
        message = refusal(scopes={"planner": ("docs/**",), "developer": ("docs/guide/**", "src/**")})
        self.assertIn("'develop'", message)
        self.assertIn("docs/**", message)

    def test_a_role_without_a_scope_counts_as_all(self) -> None:
        self.assertIn("'develop'", refusal(scopes={"planner": ("docs/**",), "developer": None}))
        self.assertIn("'develop'", refusal(scopes={"planner": None, "developer": ("src/**",)}))

    def test_without_the_scopes_nothing_is_checked(self) -> None:
        load_workflow_text(HEAD + FORWARD, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES)

    def test_a_step_after_that_does_not_commit_needs_no_route(self) -> None:
        head = HEAD.replace('role = "developer"', 'role = "reviewer"')
        workflow(FORWARD, head=head, scopes={"planner": "all", "reviewer": "all"})

    def test_frozen_touched_is_a_fact_like_the_others(self) -> None:
        fact = parse_fact("frozen_touched")
        self.assertEqual((fact.kind, fact.negated), ("frozen_touched", False))
        self.assertTrue(parse_fact("not:frozen_touched").negated)
        self.assertEqual(words_of(["frozen_touched", "not:frozen_touched"]), "a frozen file changed and no frozen file changed")

    def test_pattern_overlap(self) -> None:
        for a, b, overlap in [
            ("docs/**", "src/**", False),
            ("docs/**", "docs/guide/*.md", True),
            ("docs/a.md", "docs/b.md", False),
            ("docs/**", "**/*.md", True),
            ("*.md", "src/**", True),
            ("docs/*/x.md", "docs/guide/y.md", False),
            ("docs/*/x.md", "docs/guide/*.md", True),
        ]:
            with self.subTest(a=a, b=b):
                self.assertEqual(patterns_may_overlap(a, b), overlap)
                self.assertEqual(patterns_may_overlap(b, a), overlap)
        self.assertFalse(scopes_may_overlap("none", "all"))
        self.assertTrue(scopes_may_overlap(None, ("a/**",)))

    def test_the_shipped_workflows_still_load(self) -> None:
        from foreman.definitions.roles import load_roles
        from foreman.definitions.workflows import default_workflows_dir, load_workflows

        roles = load_roles()
        shipped = load_workflows(
            default_workflows_dir(),
            available_role_ids=set(roles),
            write_scopes=write_scopes_of(roles),
        )
        # Only the planned workflow freezes (its plan step).
        self.assertEqual([w.id for w in shipped.values() if any(s.freeze for s in w.steps)], ["development_planned"])


class FrozenRecordTests(unittest.TestCase):
    def test_a_second_freeze_joins_the_files_and_lets_go_only_of_what_it_froze_again(self) -> None:
        first = Frozen(("a.md", "c.md"), commit="c1", step="plan").with_touched(
            [FrozenTouch("a.md", "develop", "c2"), FrozenTouch("c.md", "develop", "c2")]
        )
        again = first.frozen_again(
            {"a.md": FrozenPin("new", "b0"), "b.md": FrozenPin("b", "b0")}, commit="c3", step="plan"
        )
        self.assertEqual((again.files, again.commit), (("a.md", "c.md", "b.md"), "c3"))
        # c.md was changed by another step and the freezing step did not commit it again.
        self.assertEqual([touch.path for touch in again.touched], ["c.md"])
        self.assertEqual(again.pin_of("a.md"), FrozenPin("new", "b0"))

    def test_an_acceptance_pins_the_current_content_of_the_files_it_names(self) -> None:
        frozen = Frozen(("a.md", "c.md"), "c1", "plan", pins={"a.md": FrozenPin("old")}).with_touched(
            [FrozenTouch("a.md", "develop", "c2"), FrozenTouch("c.md", "develop", "c2")]
        )
        accepted = frozen.accepted({"a.md": FrozenPin("now", "b1")}, commit="c4")
        self.assertEqual(accepted.commit, "c4")
        self.assertEqual([touch.path for touch in accepted.touched], ["c.md"])
        self.assertEqual(accepted.pin_of("a.md"), FrozenPin("now", "b1"))

    def test_it_round_trips_and_unreadable_is_empty(self) -> None:
        frozen = Frozen(("a.md",), "c1", "plan", pins={"a.md": FrozenPin("blob1", "base1")}).with_touched(
            [FrozenTouch("a.md", "develop", "c2")]
        )
        self.assertEqual(Frozen.from_mapping(frozen.as_dict()), frozen)
        self.assertFalse(Frozen.from_mapping({"files": "nope"}))
        self.assertFalse(Frozen.from_mapping(None))


class _Engine(OrchestratorTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        # A file that exists on both sides, edited far apart by the branch and by main.
        self.write_text(self.repo_path / "shared.md", "".join(f"line {i}\n" for i in range(1, 21)))
        self.commit_all(self.repo_path, "docs: shared")
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, self.task = self.seed_project(self.store, repo_path=self.repo_path, test_command="true")
        self.project.settings["completion_guard_enabled"] = False
        self.project.workflow_id = "frozen"
        self.store.save_project(self.project)
        self.roles = dict(self.roles)
        self.roles["planner"] = replace(self.roles["developer"], id="planner")

    def run_with(self, handlers, *, wf=None, guard=False):
        if guard:
            self.project.settings["completion_guard_enabled"] = True
            self.store.save_project(self.project)
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(
            self.store,
            roles=self.roles,
            workflows={**self.workflows, "frozen": wf or workflow()},
            agent_executor=executor,
        ).run_project(self.project.id)
        return executor

    def commit(self, task, files: dict[str, str], message="feat: work"):
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, message)

    def events(self, kind):
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == kind]

    def stored(self):
        return self.store.get_task(self.task.id)


class FreezeInTheEngineTests(_Engine):
    def test_a_freeze_a_touch_a_route_on_it_and_a_second_visit_that_freezes_again(self) -> None:
        seen: dict[str, object] = {}

        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n", "checks/a.sh": "a\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            frozen = self.stored().frozen
            seen["after_plan"] = frozen
            seen["plan_head"] = head_sha(str(self.repo_path), f"refs/heads/{task.branch_name}")
            self.commit(task, {"src/app.py": "x\n", "plan.md": "plan, changed\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            seen["touched"] = self.stored().frozen.touched
            seen["prompt"] = prompt
            # The planner stands by the developer's change to plan.md: it commits it again.
            self.commit(task, {"spec.md": "spec\n", "plan.md": "plan, changed and settled\n"})
            return AgentExecutionResult(outcome="done", detail="Planned again.")

        def develop2(*, task, prompt, carried_output):
            self.commit(task, {"src/more.py": "y\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with(
            {
                ("planner", 1): plan1,
                ("developer", 1): develop1,
                ("planner", 2): plan2,
                ("developer", 2): develop2,
            }
        )

        # The first visit froze its two files at its head, stored on the task.
        after_plan = seen["after_plan"]
        self.assertEqual(after_plan.files, ("checks/a.sh", "plan.md"))
        self.assertEqual(after_plan.step, "plan")
        self.assertEqual(after_plan.commit, seen["plan_head"])
        self.assertEqual(after_plan.touched, ())

        # Develop changed plan.md: frozen_touched held, and its route to plan was taken.
        (touched,) = self.events("engine.frozen_touched")
        self.assertEqual(touched.payload["files"], ["plan.md"])
        self.assertEqual(touched.payload["step"], "develop")
        self.assertEqual(touched.payload["frozen_step"], "plan")
        self.assertEqual([t.path for t in seen["touched"]], ["plan.md"])
        self.assertEqual(seen["touched"][0].step, "develop")
        taken = [e for e in self.events("workflow.route_taken") if e.payload["from_step"] == "develop"]
        self.assertEqual([(e.payload["to_step"], e.payload["held"]) for e in taken], [("plan", ["frozen_touched"]), ("test", [])])

        # Each is a line of the Activity: a system run with the words.
        lines = [r.outcome_detail for r in self.store.list_runs(task_id=self.task.id) if r.role_id == "_builtin:orchestrator"]
        self.assertIn("Froze 2 files", lines)
        self.assertIn("Froze again 2 files: plan.md, spec.md", lines)
        self.assertTrue(any(l.startswith("Found 1 frozen file changed after the freeze (noticed after develop; frozen by plan): plan.md") for l in lines), lines)

        # The second visit froze again: its file joined, the commit moved, the touch was let go.
        frozen_events = self.events("engine.files_frozen")
        self.assertEqual([e.payload["count"] for e in frozen_events], [2, 2])
        self.assertEqual(frozen_events[1].payload["files"], ["plan.md", "spec.md"])
        self.assertEqual(frozen_events[1].payload["total"], 3)
        self.assertEqual(frozen_events[1].payload["still_touched"], [])
        # The freezing step was told what changed, with the diff since the freeze.
        self.assertIn("plan.md", seen["prompt"])
        self.assertIn("+plan, changed\n", seen["prompt"] + "\n")
        final = self.stored()
        self.assertEqual(final.frozen.files, ("checks/a.sh", "plan.md", "spec.md"))
        self.assertEqual(final.frozen.commit, frozen_events[1].payload["commit"])
        self.assertNotEqual(final.frozen.commit, seen["plan_head"])
        self.assertEqual(final.frozen.touched, ())
        # Then the second develop left them alone and the task went on to the end.
        self.assertEqual(final.status, "done", final.blocked_reason)

    def test_a_change_that_comes_from_the_default_branch_is_not_a_touch(self) -> None:
        seen: dict[str, object] = {}

        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            # Meanwhile the default branch changes the same (frozen) file, far from the plan's edit.
            self.write_text(
                self.repo_path / "shared.md",
                (self.repo_path / "shared.md").read_text().replace("line 20\n", "line twenty, from main\n"),
            )
            self.commit_all(self.repo_path, "docs: main edits shared.md")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            seen["brought_in"] = "from main" in (tree / "shared.md").read_text()
            seen["frozen"] = self.stored().frozen
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop})

        self.assertTrue(seen["brought_in"], "the engine brought the default branch's change into the branch")
        self.assertEqual(seen["frozen"].files, ("shared.md",))
        self.assertEqual(self.events("engine.frozen_touched"), [])
        self.assertEqual(self.stored().frozen.touched, ())
        self.assertEqual(self.events("engine.files_frozen")[0].payload["files"], ["shared.md"])
        # No route on frozen_touched was taken: develop went on to the tests.
        (route,) = [e for e in self.events("workflow.route_taken") if e.payload["from_step"] == "develop"]
        self.assertEqual((route.payload["default"], route.payload["to_step"]), (True, "test"))
        self.assertEqual(self.stored().status, "done", self.stored().blocked_reason)

    def test_a_step_that_changes_a_frozen_file_is_not_blocked_by_its_write_scope(self) -> None:
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "plan.md": "changed\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def stop(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="error", detail="stop")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})

        self.assertEqual(self.events("engine.write_scope_violation"), [])
        self.assertEqual([t.path for t in self.stored().frozen.touched], ["plan.md"])

    def test_another_file_outside_the_scope_is_still_blocked(self) -> None:
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "changed\n", "other.txt": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop})

        (violation,) = self.events("engine.write_scope_violation")
        self.assertEqual(violation.payload["paths"], ["other.txt"])

    def test_a_freezing_step_that_ends_in_error_freezes_nothing(self) -> None:
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="error", detail="Broke.")

        self.run_with({("planner", 1): plan, ("planner", 2): plan, ("planner", 3): plan})
        self.assertFalse(self.stored().frozen)
        self.assertEqual(self.events("engine.files_frozen"), [])

    def test_a_task_that_froze_nothing_pays_nothing(self) -> None:
        def plan(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="Nothing to commit.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop})
        self.assertFalse(self.stored().frozen)
        self.assertEqual(self.events("engine.files_frozen"), [])
        self.assertEqual(self.stored().status, "done", self.stored().blocked_reason)


class MergeRefusalTests(_Engine):
    def touched_task(self):
        """A task whose develop step changed a frozen file, on a workflow with no route for it."""

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "plan.md": "changed\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        # Validated without the roles' scopes, so no route on frozen_touched is needed.
        wf = load_workflow_text(HEAD + FORWARD, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES)
        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=wf, guard=True)
        return self.stored()

    def test_the_merge_refuses_naming_the_files_and_the_step(self) -> None:
        task = self.touched_task()
        self.assertEqual(task.status, "blocked")
        reason = task.blocked_reason
        self.assertIn("Not merged", reason)
        self.assertIn("plan.md", reason)
        self.assertIn("noticed after step 'develop'", reason)
        self.assertIn("frozen by step 'plan'", reason)
        self.assertIn("accept-frozen", reason)
        (guard,) = self.events("engine.completion_guard")
        self.assertEqual(guard.payload["frozen_touched"][0]["path"], "plan.md")
        # Nothing was merged.
        self.assertNotIn("src/app.py", self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout)

    def test_a_waiver_for_this_commit_clears_it_and_a_later_commit_does_not(self) -> None:
        task = self.touched_task()
        branch_head = head_sha(str(self.repo_path), f"refs/heads/{task.branch_name}")
        evidence = CompletionEvidence(
            task_id=task.id,
            task_title=task.title,
            acceptance_criteria="x",
            changed_files=("src/app.py", "plan.md"),
            head_sha=branch_head,
            proof_status="passed",
            review_outcome="approve",
        )
        guard = CompletionGuard()
        refused = guard._completion_guard_block_reason(task, evidence, self.project, self.store)
        self.assertIn("frozen by step 'plan'", refused)

        Mutations(self.store, via="cli", actor="mario").waive_merge(
            task, waiver_type="frozen_files_touched", reason="The change to the plan is right."
        )
        # The requirements the engine hands the guard: the task's workflow (pinned
        # with this test's roles, ADR-0053) requires tests and code review only.
        self.assertIsNone(
            guard._completion_guard_block_reason(
                task,
                evidence,
                self.project,
                self.store,
                requires=(MergeRequirement("tests_passed"), MergeRequirement("code_review")),
            )
        )

        # The waiver names the commit: a new commit is not covered.
        self.commit(task, {"src/new.py": "z\n"})
        newer = replace(evidence, head_sha=head_sha(str(self.repo_path), f"refs/heads/{task.branch_name}"))
        self.assertIn("frozen by step 'plan'", guard._completion_guard_block_reason(task, newer, self.project, self.store))

    def test_a_waiver_of_another_kind_does_not_clear_it(self) -> None:
        task = self.touched_task()
        branch_head = head_sha(str(self.repo_path), f"refs/heads/{task.branch_name}")
        evidence = CompletionEvidence(
            task_id=task.id, task_title=task.title, acceptance_criteria="x",
            changed_files=("src/app.py",), head_sha=branch_head, proof_status="passed", review_outcome="approve",
        )
        Mutations(self.store, via="cli", actor="mario").waive_merge(task, waiver_type="no_code_delta", reason="x")
        refused = CompletionGuard()._completion_guard_block_reason(task, evidence, self.project, self.store)
        self.assertIn("frozen by step 'plan'", refused)

    def test_a_branch_with_nothing_touched_merges(self) -> None:
        task = self.stored()
        evidence = CompletionEvidence(
            task_id=task.id, task_title=task.title, acceptance_criteria="x",
            changed_files=("src/app.py",), head_sha="abc", proof_status="passed", review_outcome="approve",
        )
        task.frozen = Frozen(("plan.md",), "c1", "plan")
        self.assertIsNone(CompletionGuard()._completion_guard_block_reason(task, evidence, self.project, self.store))


ROUTED_HEAD = HEAD.replace(
    '[[steps]]\nid = "plan"',
    '[[steps]]\nid = "route"\nrole = "_builtin:route"\n\n[[steps]]\nid = "plan"',
)
ROUTES = """
[[transitions]]
from = "route"
trigger = "completion:go"
to = "plan"
when = ["no_criteria"]

[[transitions]]
from = "route"
trigger = "completion:go"
to = "develop"
"""


def stop(*, task, prompt, carried_output):
    return AgentExecutionResult(outcome="error", detail="sent back")


class LoadWorkflowsTests(unittest.TestCase):
    def test_load_workflows_runs_the_freeze_rule(self) -> None:
        # The same text load_workflow_text refuses (see refusal()).
        with self.assertRaises(WorkflowLoadError):
            load_workflow_text(
                HEAD + FORWARD, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES, write_scopes=SCOPES
            )
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "frozen.toml").write_text(HEAD + FORWARD)
            # Shipped workflows and the engine's own load go through load_workflows.
            with self.assertRaises(WorkflowLoadError):
                load_workflows(Path(tmp), role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES, write_scopes=SCOPES)
            Path(tmp, "frozen.toml").write_text(HEAD + BACK + FORWARD)
            loaded = load_workflows(Path(tmp), role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES, write_scopes=SCOPES)
            self.assertEqual(list(loaded), ["frozen"])


class FrozenRouteValidationTests(unittest.TestCase):
    def test_a_frozen_touched_route_may_not_lead_to_the_merge_or_past_it(self) -> None:
        to_merge = BACK + FORWARD + """
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "merge"
when = ["frozen_touched"]
"""
        message = refusal(to_merge)
        self.assertIn("leads to the merge or a step after it ('merge')", message)
        self.assertIn("human gate", message)

    def test_a_frozen_touched_route_that_reaches_the_merge_through_a_built_in_step_is_refused(self) -> None:
        text = HEAD + """
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
when = ["frozen_touched"]
""" + FORWARD
        with self.assertRaisesRegex(WorkflowLoadError, r"reached through built-in steps alone"):
            load_workflow_text(text, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES)

    def test_a_route_to_a_built_in_step_that_ends_at_an_agent_before_the_merge_is_fine(self) -> None:
        text = HEAD + """
[[steps]]
id = "recheck"
role = "_builtin:run_tests"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "recheck"
when = ["frozen_touched"]

[[transitions]]
from = "recheck"
trigger = "completion:success"
to = "plan"

[[transitions]]
from = "recheck"
trigger = "completion:failure"
to = "develop"
""" + FORWARD
        load_workflow_text(text, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES)

    def test_a_route_to_a_human_gate_is_fine(self) -> None:
        head = HEAD.replace(
            '[[steps]]\nid = "merge"',
            '[[steps]]\nid = "ask_person"\nrole = "_builtin:human_gate"\n\n[[steps]]\nid = "merge"',
        )
        gate = """
[[transitions]]
from = "ask_person"
trigger = "completion:approve"
to = "develop"

[[transitions]]
from = "ask_person"
trigger = "completion:deny"
to = "develop"

[[transitions]]
from = "ask_person"
trigger = "completion:steer"
to = "develop"
"""
        loaded = workflow(BACK.replace('to = "plan"', 'to = "ask_person"') + FORWARD + gate, head=head)
        self.assertIsNotNone(loaded.get_step("ask_person"))

    def test_a_route_from_a_step_no_freezing_step_can_precede_is_refused(self) -> None:
        head = HEAD.replace("freeze = true\n", "")
        message = refusal(BACK + FORWARD, head=head, scopes=SCOPES)
        self.assertIn("no freezing step before it", message)
        self.assertIn("'develop'", message)

    def test_steps_before_the_freezing_step_count_as_after_it_when_the_workflow_restarts(self) -> None:
        head = HEAD.replace(
            '[[steps]]\nid = "plan"',
            '[[steps]]\nid = "intake"\nrole = "developer"\n\n[[steps]]\nid = "plan"',
        )
        into_plan = """
[[transitions]]
from = "intake"
trigger = "completion:done"
to = "plan"
"""
        message = refusal(BACK + FORWARD + into_plan, head=head)
        self.assertIn("'intake'", message)
        # A route from it satisfies the rule: every unblock starts at the first step.
        routed = (
            BACK
            + FORWARD
            + into_plan.replace('to = "plan"', 'to = "plan"\nwhen = ["frozen_touched"]')
            + into_plan
        )
        workflow(routed, head=head)


class ContentRuleTests(_Engine):
    def main_file(self, path: str) -> str:
        return self.git(self.repo_path, "show", f"main:{path}").stdout

    def main_has(self, path: str) -> bool:
        return path in self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout.splitlines()

    def test_a_rewrite_of_the_branch_cannot_hide_a_change_to_a_frozen_file(self) -> None:
        """The developer amends the plan's commit: no step's own commits show it, its content does."""

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.write_text(tree / "plan.md", "weakened by develop\n")
            self.git(tree, "commit", "-a", "--amend", "--no-edit")
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        final = self.stored()
        self.assertTrue(final.frozen.touched, f"status={final.status}")
        self.assertNotEqual(final.status, "done")
        self.assertFalse(self.main_has("plan.md"))

    def test_a_touch_in_a_step_blocked_for_its_write_scope_survives_the_unblock(self) -> None:
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))
        task = self.stored()
        task.acceptance_criteria = None
        self.store.save_task(task)
        wf = load_workflow_text(
            ROUTED_HEAD + ROUTES + BACK + FORWARD,
            "frozen.toml",
            role_outcomes={**OUTCOMES, "_builtin:route": ["go"]},
            branch_roles=BRANCH_ROLES,
            write_scopes={"planner": "all", "developer": ("src/**",)},
        )

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            stored = self.store.get_task(task.id)
            stored.acceptance_criteria = "It works."  # the planner sets the criteria
            self.store.save_task(stored)
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "weakened\n", "other.txt": "x\n", "src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop1}, wf=wf)
        blocked = self.stored()
        self.assertEqual(blocked.status, "blocked", blocked.blocked_reason)
        self.assertIn("other.txt", blocked.blocked_reason)
        self.assertNotIn("plan.md", blocked.blocked_reason)

        Mutations(self.store, via="cli", actor="op").unblock_task(blocked)

        def develop2(*, task, prompt, carried_output):
            self.commit(task, {"src/more.py": "y\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("developer", 1): develop2, ("developer", 2): develop2, ("planner", 1): stop, ("planner", 2): stop}, wf=wf)
        final = self.stored()
        self.assertTrue(final.frozen.touched, f"status={final.status}; touched={final.frozen.touched}")
        self.assertNotEqual(final.status, "done")
        self.assertFalse(self.main_has("plan.md"))

    def test_a_conflict_resolved_to_the_default_branchs_side_discards_a_frozen_change_visibly(self) -> None:
        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned (frozen)\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            self.write_text(
                self.repo_path / "shared.md",
                (self.repo_path / "shared.md").read_text().replace("line 1\n", "line one, main\n"),
            )
            self.commit_all(self.repo_path, "docs: main edits the same line")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            merged = subprocess.run(["git", "merge", "main", "--no-edit"], cwd=tree, capture_output=True, text=True)
            if merged.returncode != 0:  # the conflict: take the default branch's side of the frozen file
                self.git(tree, "checkout", "--theirs", "shared.md")
                self.git(tree, "add", "shared.md")
                self.git(tree, "commit", "--no-edit")
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        final = self.stored()
        tip = self.git(self.repo_path, "show", f"{final.branch_name}:shared.md").stdout
        self.assertNotIn("planned (frozen)", tip.splitlines()[0])
        self.assertEqual([t.path for t in final.frozen.touched], ["shared.md"], f"status={final.status}")

    def test_a_conflict_resolved_to_the_branchs_own_side_is_touched_and_the_merge_refuses(self) -> None:
        """The default branch changed the frozen file; keeping the frozen version reverts that change unseen."""

        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned (frozen)\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            self.write_text(
                self.repo_path / "shared.md",
                (self.repo_path / "shared.md").read_text().replace("line 1\n", "line one, main\n"),
            )
            self.commit_all(self.repo_path, "docs: main edits the same line")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            merged = subprocess.run(["git", "merge", "main", "--no-edit"], cwd=tree, capture_output=True, text=True)
            if merged.returncode != 0:
                self.git(tree, "checkout", "--ours", "shared.md")
                self.git(tree, "add", "shared.md")
                self.git(tree, "commit", "--no-edit")
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        wf = workflow(FORWARD, scopes=None)
        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=wf)
        final = self.stored()
        self.assertEqual([t.path for t in final.frozen.touched], ["shared.md"])
        self.assertEqual(final.status, "blocked", final.blocked_reason)
        self.assertIn("shared.md", final.blocked_reason)
        # Nothing landed: main keeps its own change.
        self.assertIn("line one, main", self.main_file("shared.md"))
        self.assertNotIn("src/app.py", self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout)

    def test_the_default_branchs_change_to_a_frozen_file_taken_by_rebase_is_untouched(self) -> None:
        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            # The default branch changes the frozen file elsewhere in it.
            self.write_text(
                self.repo_path / "shared.md",
                (self.repo_path / "shared.md").read_text().replace("line 20\n", "line twenty, from main\n"),
            )
            self.commit_all(self.repo_path, "docs: main edits shared.md")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            # The branch is rebased onto the default branch instead of merging it.
            tree = self.work_dir(task, self.repo_path)
            self.git(tree, "rebase", "main")
            self.commit(task, {"src/app.py": "x\n"})
            seen["judged"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        seen: dict[str, object] = {}
        self.run_with({("planner", 1): plan, ("developer", 1): develop})
        final = self.stored()
        self.assertEqual(seen["judged"], [])
        self.assertEqual(final.frozen.touched, ())
        self.assertEqual(self.events("engine.frozen_touched"), [])
        self.assertEqual(final.status, "done", final.blocked_reason)
        merged = self.main_file("shared.md")
        self.assertIn("line one, planned", merged)
        self.assertIn("line twenty, from main", merged)

    def test_the_default_branchs_change_taken_by_a_clean_merge_is_untouched_and_a_further_edit_is_not(self) -> None:
        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            self.write_text(
                self.repo_path / "shared.md",
                (self.repo_path / "shared.md").read_text().replace("line 20\n", "line twenty, from main\n"),
            )
            self.commit_all(self.repo_path, "docs: main edits shared.md")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.git(tree, "merge", "main", "--no-edit")
            self.commit(task, {"src/app.py": "x\n"})
            seen["clean"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            self.commit(task, {"shared.md": (tree / "shared.md").read_text().replace("line 10\n", "line ten, weakened\n")})
            seen["edited"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        seen: dict[str, object] = {}
        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        self.assertEqual(seen["clean"], [])
        self.assertEqual(seen["edited"], ["shared.md"])

    def test_an_uncommitted_change_to_a_frozen_file_makes_it_touched_and_is_not_a_scope_violation(self) -> None:
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.commit(task, {"src/app.py": "x\n"})
            self.write_text(tree / "plan.md", "left uncommitted\n")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        self.assertEqual(self.events("engine.write_scope_violation"), [])
        self.assertEqual([t.path for t in self.stored().frozen.touched], ["plan.md"])

    def test_two_waivers_on_one_commit_both_apply(self) -> None:
        path = "tests/test_x.py"
        # A branch of its own (no engine run): the frozen test, then a change to it.
        self.git(self.repo_path, "checkout", "-b", "feat/x")
        self.write_text(self.repo_path / path, "t\n")
        self.commit_all(self.repo_path, "test: x")
        frozen_at = self.git(self.repo_path, "rev-parse", "HEAD").stdout.strip()
        self.write_text(self.repo_path / path, "t, changed\n")
        self.commit_all(self.repo_path, "test: x changed")
        tip = self.git(self.repo_path, "rev-parse", "HEAD").stdout.strip()
        self.git(self.repo_path, "checkout", "main")

        task = self.stored()
        task.task_type = "feature"
        task.branch_name = "feat/x"
        task.frozen = Frozen((path,), frozen_at, "plan", pins=pin_files(str(self.repo_path), task, [path], ref=frozen_at, default_branch="main"))
        evidence = CompletionEvidence(
            task_id=task.id,
            task_title=task.title,
            acceptance_criteria="x",
            changed_files=(path,),
            head_sha=tip,
            proof_status="passed",
            review_outcome="approve",
        )
        guard = CompletionGuard()
        self.assertIn("frozen by step 'plan'", guard._completion_guard_block_reason(task, evidence, self.project, self.store))
        m = Mutations(self.store, via="cli", actor="op")
        m.waive_merge(task, waiver_type="frozen_files_touched", reason="right")
        self.assertIn("only docs or tests changed", guard._completion_guard_block_reason(task, evidence, self.project, self.store))
        m.waive_merge(task, waiver_type="docs_only_impl_task", reason="tests only")
        self.assertIsNone(guard._completion_guard_block_reason(task, evidence, self.project, self.store))

    def test_a_freezing_step_that_errors_is_neither_a_freeze_nor_a_touch(self) -> None:
        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "plan.md": "dev\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan, fixed\n", "other.md": "o\n"})
            return AgentExecutionResult(outcome="error", detail="Broke.")

        self.run_with(
            {("planner", 1): plan1, ("developer", 1): develop, ("planner", 2): plan2, ("planner", 3): plan2, ("planner", 4): plan2}
        )
        final = self.stored()
        self.assertNotIn("plan", {t.step for t in final.frozen.touched})
        # Nothing was frozen by the failed visits.
        self.assertNotIn("other.md", final.frozen.files)
        self.assertEqual(len(self.events("engine.files_frozen")), 1)

    def test_a_send_back_to_the_freezer_tells_it_what_changed_and_does_not_accept_it_for_it(self) -> None:
        seen: dict[str, object] = {}

        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_a.py": "assert real()\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "tests/test_a.py": "assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            seen["prompt"] = prompt
            # It judges the change: the weakened check is put back.
            self.commit(task, {"tests/test_a.py": "assert real()  # as planned\n"})
            return AgentExecutionResult(outcome="done", detail="Restored.")

        def develop2(*, task, prompt, carried_output):
            self.commit(task, {"src/more.py": "y\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan1, ("developer", 1): develop1, ("planner", 2): plan2, ("developer", 2): develop2})
        prompt = seen["prompt"]
        self.assertIn("Frozen files changed since you froze them", prompt)
        self.assertIn("tests/test_a.py", prompt)
        self.assertIn("-assert real()", prompt)
        self.assertIn("+assert True", prompt)
        final = self.stored()
        self.assertEqual(final.status, "done", final.blocked_reason)
        self.assertEqual(self.main_file("tests/test_a.py"), "assert real()  # as planned\n")

    def test_a_revisit_that_does_not_commit_a_touched_file_leaves_it_touched_and_says_so(self) -> None:
        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_a.py": "assert real()\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "tests/test_a.py": "assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_b.py": "assert other()\n"})
            return AgentExecutionResult(outcome="done", detail="Added a check.")

        self.run_with({("planner", 1): plan1, ("developer", 1): develop1, ("planner", 2): plan2, ("developer", 2): stop, ("planner", 3): stop})
        final = self.stored()
        self.assertEqual([t.path for t in final.frozen.touched], ["tests/test_a.py"])
        self.assertEqual(final.frozen.files, ("tests/test_a.py", "tests/test_b.py"))
        lines = [r.outcome_detail for r in self.store.list_runs(task_id=self.task.id) if r.role_id == "_builtin:orchestrator"]
        self.assertIn(
            "Froze again 1 file: tests/test_b.py; touched files stay touched: tests/test_a.py", lines
        )

    def test_with_the_completion_guard_off_a_touched_branch_is_still_not_merged(self) -> None:
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"docs/plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "docs/plan.md": "changed\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        # Scopes that cannot overlap need no route, so the merge is the only check.
        self.roles["planner"] = replace(self.roles["planner"], write_scope=("docs/**",))
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))
        wf = workflow(FORWARD, scopes={"planner": ("docs/**",), "developer": ("src/**",)})
        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=wf)  # guard off (the fixture's default)
        final = self.stored()
        self.assertTrue(final.frozen.touched)
        self.assertEqual(final.status, "blocked", final.blocked_reason)
        self.assertIn("accept-frozen", final.blocked_reason)
        self.assertNotIn("docs/plan.md", self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout)


class AcceptFrozenTests(_Engine):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.store.location])
        return code, out.getvalue(), err.getvalue()

    def refused_task(self):
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n", "checks/a.sh": "a\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "plan.md": "plan, adjusted\n", "checks/a.sh": "a, adjusted\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        wf = load_workflow_text(HEAD + FORWARD, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES)
        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=wf, guard=True)
        task = self.stored()
        self.assertEqual(task.status, "blocked")
        self.assertIn("accept-frozen", task.blocked_reason)
        return task, wf

    def head_of(self, task) -> str:
        return head_sha(str(self.repo_path), f"refs/heads/{task.branch_name}")

    def test_the_merge_refuses_a_person_accepts_with_the_command_and_the_task_merges_after_an_unblock(self) -> None:
        task, wf = self.refused_task()

        # Without the head, the command shows what it would accept and accepts nothing.
        code, out, err = self.run_cli("task", "accept-frozen", task.id, "--path", "plan.md")
        self.assertEqual(code, 1)
        head = self.head_of(task)
        self.assertIn(head, out)
        self.assertIn("plan.md", out)
        self.assertEqual(len(self.stored().frozen.touched), 2)

        code, out, err = self.run_cli("task", "accept-frozen", task.id, "--path", "plan.md", "--head", head)
        self.assertEqual(code, 0, err)
        self.assertIn("Still touched: checks/a.sh", out)
        accepted = self.stored()
        self.assertEqual([t.path for t in accepted.frozen.touched], ["checks/a.sh"])

        # A path that is not touched, and nothing touched at all, are refused.
        code, _, err = self.run_cli("task", "accept-frozen", task.id, "--path", "src/app.py", "--head", head)
        self.assertEqual(code, 1)
        self.assertIn("Not a touched frozen file: src/app.py", err)

        code, out, err = self.run_cli("task", "accept-frozen", task.id, "--head", head)
        self.assertEqual(code, 0, err)
        self.assertIn("Still touched: none", out)
        code, _, err = self.run_cli("task", "accept-frozen", task.id, "--head", head)
        self.assertEqual(code, 1)
        self.assertIn("no touched frozen files", err)

        # The event names who, when and the files; the Activity says it in words.
        events = self.events("human.frozen_accepted")
        self.assertEqual([e.payload["files"] for e in events], [["plan.md"], ["checks/a.sh"]])
        self.assertTrue(events[0].payload["by"])
        self.assertEqual(events[0].payload["via"], "cli")
        self.assertTrue(events[0].payload["accepted_at"])
        self.assertEqual(events[0].payload["reason"], "Accepted the change to 1 frozen file: plan.md")

        # The acceptance does not depend on the head staying where it was: unblock and run again.
        Mutations(self.store, via="cli", actor="mario").unblock_task(self.stored())
        # No review runs in this workflow, so the completion guard (which wants one) is off: the
        # frozen check is the merge's own either way.
        self.project.settings["completion_guard_enabled"] = False
        self.store.save_project(self.project)
        nothing = lambda **_: AgentExecutionResult(outcome="done", detail="Nothing.")  # noqa: E731
        self.run_with({("planner", 1): nothing, ("developer", 1): nothing}, wf=wf)
        final = self.stored()
        self.assertEqual(final.status, "done", final.blocked_reason)
        self.assertEqual(self.git(self.repo_path, "show", "main:plan.md").stdout, "plan, adjusted\n")

    def test_a_change_made_after_the_acceptance_is_touched_again(self) -> None:
        task, _ = self.refused_task()
        self.assertEqual(Mutations(self.store, via="api", actor="web").accept_frozen(task, expected_head=self.head_of(task)).frozen.touched, ())
        self.commit(self.stored(), {"plan.md": "plan, adjusted again\n"})
        self.assertEqual(judge_touched(str(self.repo_path), self.stored(), "main"), ["plan.md"])

    def test_the_api_accepts_and_the_payload_lists_what_is_still_touched(self) -> None:
        from foreman.services.tasks import TaskService

        task, _ = self.refused_task()
        payload = TaskService(self.store).accept_frozen(
            task.id, paths=["plan.md"], expected_head=self.head_of(task), requested_by="web"
        )
        self.assertEqual([t["path"] for t in payload["frozen"]["touched"]], ["checks/a.sh"])
        self.assertNotIn("pins", payload["frozen"])


class ReviewOfFor120Tests(_Engine):
    """FOR-123: what the review of FOR-120 found beyond its reproductions."""

    def touched_branch(self):
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n", "checks/a.sh": "a\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "plan.md": "plan, adjusted\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        wf = workflow(FORWARD, scopes=None)
        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=wf, guard=True)
        task = self.stored()
        self.assertEqual([t.path for t in task.frozen.touched], ["plan.md"])
        return task

    def head_of(self, task) -> str:
        return head_sha(str(self.repo_path), f"refs/heads/{task.branch_name}")

    def test_accepting_with_a_head_that_is_not_the_one_seen_is_refused_and_changes_nothing(self) -> None:
        from foreman.services.errors import InvalidRequestError
        from foreman.services.tasks import TaskService

        task = self.touched_branch()
        seen = self.head_of(task)
        self.commit(task, {"plan.md": "plan, adjusted again, after the person looked\n"})
        with self.assertRaisesRegex(InvalidRequestError, "branch moved since you looked"):
            TaskService(self.store).accept_frozen(task.id, expected_head=seen, requested_by="web")
        with self.assertRaisesRegex(InvalidRequestError, "which branch head you looked at"):
            TaskService(self.store).accept_frozen(task.id, requested_by="web")
        self.assertEqual([t.path for t in self.stored().frozen.touched], ["plan.md"])
        self.assertEqual(self.events("human.frozen_accepted"), [])
        # The head they saw now is accepted.
        TaskService(self.store).accept_frozen(task.id, expected_head=self.head_of(task), requested_by="web")
        self.assertEqual(self.stored().frozen.touched, ())

    def test_the_payload_names_the_head_a_person_looks_at(self) -> None:
        from foreman.services.tasks import TaskService

        task = self.touched_branch()
        self.assertEqual(TaskService(self.store).get_task(task.id)["frozen"]["head"], self.head_of(task))

    def test_an_acceptance_is_not_lost_to_the_engines_next_save(self) -> None:
        from foreman.engine.task_writes import TaskWrites

        task = self.touched_branch()
        held = self.store.get_task(task.id)  # what a running engine holds between steps
        Mutations(self.store, via="api", actor="web").accept_frozen(task, expected_head=self.head_of(task))
        writes = TaskWrites(self.store)
        writes.adopt_operator_changes(held)
        writes.save(held)
        self.assertEqual(self.stored().frozen.touched, ())
        self.assertIn("plan.md", self.stored().frozen.pins)

    def test_an_acceptance_writes_only_the_frozen_record_and_only_if_it_is_as_it_was_read(self) -> None:
        task = self.touched_branch()
        other = self.stored()
        other.step_visit_counts = {"develop": 7}
        # The engine moves on while the acceptance is being made.
        real = self.store.frozen_record

        def moved(task_id):
            text = real(task_id)
            other.frozen = other.frozen.with_touched(())  # a save of the engine's, between the read and the write
            self.store.update_task_engine_state(other)
            return text

        self.store.frozen_record = moved
        # The frozen record alone changed, then the task's status too (its hold refuses that).
        for status, refusal in (
            (task.status, "changed while the change was being accepted"),
            ("in_progress", "taken or changed since it was read"),
        ):
            other.status = status
            with self.assertRaisesRegex(Exception, refusal):
                Mutations(self.store, via="api", actor="web").accept_frozen(
                    task, expected_head=self.head_of(task)
                )
            self.assertEqual(self.stored().status, status)
            self.assertEqual(self.events("human.frozen_accepted"), [])
        self.store.frozen_record = real
        # And what the engine had written was not written over.
        self.assertEqual(self.stored().step_visit_counts, {"develop": 7})

    def test_accepting_a_change_that_is_only_in_the_worktree_is_refused(self) -> None:
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.commit(task, {"src/app.py": "x\n"})
            self.write_text(tree / "plan.md", "left uncommitted\n")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        task = self.stored()
        with self.assertRaisesRegex(Exception, "commit it first"):
            Mutations(self.store, via="cli", actor="op").accept_frozen(task, expected_head=self.head_of(task))
        self.assertEqual([t.path for t in self.stored().frozen.touched], ["plan.md"])
        self.assertEqual(self.events("human.frozen_accepted"), [])

    def test_a_default_branch_change_is_a_touch_by_content_in_each_direction(self) -> None:
        """Equal to the frozen content is touched once main changed the file; equal to the clean merge is not."""

        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            self.write_text(
                self.repo_path / "shared.md",
                (self.repo_path / "shared.md").read_text().replace("line 20\n", "line twenty, main\n"),
            )
            self.commit_all(self.repo_path, "docs: main edits shared.md far away")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        seen = {}

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            # The engine may already have brought the branch up to date; a merge then does nothing.
            subprocess.run(["git", "merge", "main", "--no-edit"], cwd=tree, capture_output=True, text=True)
            merged = (tree / "shared.md").read_text()
            frozen = self.git(tree, "show", f"{self.store.get_task(task.id).frozen.commit}:shared.md").stdout
            self.assertNotEqual(frozen, merged)
            seen["merged"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            # Back to the frozen content, as a restore would: main's change is reverted.
            self.commit(task, {"shared.md": frozen})
            seen["restored"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            self.commit(task, {"shared.md": merged})
            seen["merged_again"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=workflow(FORWARD, scopes=None))
        self.assertEqual(seen, {"merged": [], "restored": ["shared.md"], "merged_again": []})

    def test_a_rename_of_a_frozen_file_by_the_default_branch_is_touched(self) -> None:
        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            self.git(self.repo_path, "mv", "shared.md", "shared2.md")
            self.git(self.repo_path, "commit", "-q", "-m", "docs: main renames shared.md")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        seen = {}

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            subprocess.run(["git", "merge", "main", "--no-edit"], cwd=tree, capture_output=True, text=True)
            seen["judged"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=workflow(FORWARD, scopes=None))
        self.assertEqual(seen["judged"], ["shared.md"])

    def test_only_the_freezing_step_is_given_the_diff(self) -> None:
        seen = {}

        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_a.py": "assert real()\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "tests/test_a.py": "assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            seen["freezer"] = prompt
            return AgentExecutionResult(outcome="done", detail="Nothing.")

        def develop2(*, task, prompt, carried_output):
            seen["developer"] = prompt
            return AgentExecutionResult(outcome="error", detail="stop")

        self.run_with({("planner", 1): plan1, ("developer", 1): develop1, ("planner", 2): plan2,
                       ("developer", 2): develop2})
        self.assertIn("Frozen files changed since you froze them", seen["freezer"])
        # Sprint 71 (FOR-140): every touched file is listed, and each must be decided.
        self.assertIn("restore it to the version you froze and commit that", seen["freezer"])
        self.assertIn("A plan that leaves a listed file undecided is refused", seen["freezer"])
        self.assertNotIn("Frozen files changed since you froze them", seen["developer"])
        self.assertNotIn("commit the version you stand by", seen["developer"])
        self.assertNotIn("assert True", seen["developer"])

    def test_a_diff_cut_at_its_limit_closes_its_fence(self) -> None:
        from foreman.repo import frozen as repo_frozen

        task = self.touched_branch()
        big = "".join(f"line {i}\n" for i in range(5000))
        self.commit(task, {"plan.md": big})
        text = repo_frozen.frozen_changes_text(str(self.repo_path), self.stored(), "main")
        # Sprint 71 (FOR-140): each diff is cut to its share, inside its own fence.
        self.assertIn("more characters of this diff cut)", text)
        self.assertTrue(text.rstrip().endswith("```"))
        self.assertEqual(text.count("```") % 2, 0)
        self.assertLess(len(text), repo_frozen.PROMPT_DIFF_CHARS + 200)

    def test_judging_and_reading_write_no_keep_refs_and_a_finished_task_has_none(self) -> None:
        task = self.touched_branch()
        prefix = f"refs/foreman/frozen/{task.id}/"

        def kept():
            return self.git(self.repo_path, "for-each-ref", "--format=%(refname)", prefix).stdout.split()

        self.assertTrue(kept())
        # A record from before versions were kept is read from its commit, and nothing is written.
        old = self.stored()
        old.frozen = Frozen(old.frozen.files, old.frozen.commit, old.frozen.step)
        before = kept()
        for ref in before:
            self.git(self.repo_path, "update-ref", "-d", ref)
        self.assertEqual(judge_touched(str(self.repo_path), old, "main"), ["plan.md"])
        self.assertEqual(kept(), [])
        # Pinned again, then the task is cancelled: nothing is left.
        pin_files(str(self.repo_path), old, ["plan.md"], ref=old.frozen.commit, default_branch="main")
        self.assertTrue(kept())
        Mutations(self.store, via="cli", actor="op").cancel_task(self.stored())
        self.assertEqual(kept(), [])

    def test_a_git_error_reading_a_file_raises_instead_of_reading_as_no_such_file(self) -> None:
        from foreman.repo.git import GitError, blob_at

        self.assertIsNone(blob_at(str(self.repo_path), "main", "no/such/file"))
        with self.assertRaises(GitError):
            blob_at(str(self.repo_path), "0" * 40, "shared.md")
        self.touched_branch()
        broken = self.stored()
        broken.frozen = Frozen(broken.frozen.files, "0" * 40, broken.frozen.step)
        with self.assertRaises(GitError):
            judge_touched(str(self.repo_path), broken, "main")


# Regressions from the independent reviews of FOR-115 and FOR-120.

class _ReproBase(_Engine):
    def main_has(self, path: str) -> bool:
        return path in self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout.splitlines()

    def main_file(self, path: str) -> str:
        return self.git(self.repo_path, "show", f"main:{path}").stdout


# --------------------------------------------------------------------------
# FOR-115 findings, adapted (all pass at 79a11b3)
# --------------------------------------------------------------------------


class OldRepros(_ReproBase):
    def test_old_load_workflows_runs_the_freeze_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "frozen.toml").write_text(HEAD + FORWARD)
            with self.assertRaises(WorkflowLoadError):
                load_workflows(Path(tmp), role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES, write_scopes=SCOPES)

    def test_old_rewrite(self) -> None:
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.write_text(tree / "plan.md", "weakened by develop\n")
            self.git(tree, "commit", "-a", "--amend", "--no-edit")
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        final = self.stored()
        self.assertTrue(final.frozen.touched)
        self.assertFalse(self.main_has("plan.md"))

    def test_old_guard_off(self) -> None:
        def plan(*, task, prompt, carried_output):
            self.commit(task, {"docs/plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "docs/plan.md": "changed\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.roles["planner"] = replace(self.roles["planner"], write_scope=("docs/**",))
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))
        wf = workflow(FORWARD, scopes={"planner": ("docs/**",), "developer": ("src/**",)})
        self.run_with({("planner", 1): plan, ("developer", 1): develop}, wf=wf)
        self.assertNotEqual(self.stored().status, "done")
        self.assertFalse(self.main_has("docs/plan.md"))

    def test_old_send_back_launders(self) -> None:
        seen = {}

        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_a.py": "assert real()\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "tests/test_a.py": "assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            seen["told"] = "tests/test_a.py" in (prompt or "")
            return AgentExecutionResult(outcome="done", detail="Nothing to add.")

        def develop2(*, task, prompt, carried_output):
            self.commit(task, {"src/more.py": "y\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan1, ("developer", 1): develop1, ("planner", 2): plan2,
                       ("developer", 2): develop2, ("planner", 3): plan2, ("developer", 3): develop2})
        self.assertTrue(seen["told"])
        self.assertFalse(self.main_has("tests/test_a.py") and self.main_file("tests/test_a.py") == "assert True\n")


# --------------------------------------------------------------------------
# New findings at 79a11b3
# --------------------------------------------------------------------------


class NewRepros(_ReproBase):
    def test_n1_an_uncommitted_restore_hides_a_committed_touch_from_the_route(self) -> None:
        """judge_touched reads a dirty file from the worktree INSTEAD of the head, so a committed
        change to a frozen file is untouched while the worktree has the frozen content back."""
        seen = {}

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.commit(task, {"plan.md": "weakened\n", "src/app.py": "x\n"})
            self.write_text(tree / "plan.md", "plan\n")  # restored, not committed
            seen["judged"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        # The branch head (what would be merged once the tree is cleaned) holds the touch.
        self.assertEqual(seen["judged"], ["plan.md"])

    def test_n2_the_freezer_addressed_diff_goes_to_every_role(self) -> None:
        """Spec: the FREEZING step's prompt gets the touched files and diff. The developer's prompt
        gets the text too ('until you freeze them again (commit the version you stand by)')."""
        seen = {}

        def plan1(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_a.py": "assert real()\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"src/app.py": "x\n", "tests/test_a.py": "assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def plan2(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="Nothing.")

        def develop2(*, task, prompt, carried_output):
            seen["dev"] = prompt
            return AgentExecutionResult(outcome="error", detail="stop")

        self.run_with({("planner", 1): plan1, ("developer", 1): develop1, ("planner", 2): plan2,
                       ("developer", 2): develop2})
        self.assertNotIn("Frozen files changed since you froze them", seen["dev"])

    def test_n3_accepting_an_uncommitted_touch_says_accepted_and_leaves_it_touched(self) -> None:
        self.roles["developer"] = replace(self.roles["developer"], write_scope=("src/**",))

        def plan(*, task, prompt, carried_output):
            self.commit(task, {"plan.md": "plan\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.commit(task, {"src/app.py": "x\n"})
            self.write_text(tree / "plan.md", "left uncommitted\n")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        task = self.stored()
        self.assertEqual([t.path for t in task.frozen.touched], ["plan.md"])
        try:
            accepted = Mutations(self.store, via="cli", actor="op").accept_frozen(task)
        except Exception:  # refusing is a correct answer too
            return
        # Recorded as "Accepted the change to 1 frozen file: plan.md", yet:
        self.assertEqual(judge_touched(str(self.repo_path), accepted, "main"), [])

    def test_n4_a_frozen_touched_route_to_a_step_that_goes_straight_to_the_merge_is_accepted(self) -> None:
        text = HEAD + """
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
when = ["frozen_touched"]
""" + FORWARD
        with self.assertRaises(WorkflowLoadError):
            load_workflow_text(text, "frozen.toml", role_outcomes=OUTCOMES, branch_roles=BRANCH_ROLES,
                               write_scopes=SCOPES)

    def test_n5_the_merge_judges_the_branch_head_but_merges_the_approved_commit(self) -> None:
        path = "tests/test_x.py"
        self.git(self.repo_path, "checkout", "-b", "feat/x")
        self.write_text(self.repo_path / path, "assert real()\n")
        self.commit_all(self.repo_path, "test: x")
        frozen_at = self.git(self.repo_path, "rev-parse", "HEAD").stdout.strip()
        self.write_text(self.repo_path / path, "assert True\n")
        self.commit_all(self.repo_path, "test: weakened")
        approved = self.git(self.repo_path, "rev-parse", "HEAD").stdout.strip()
        self.write_text(self.repo_path / path, "assert real()\n")
        self.commit_all(self.repo_path, "test: restored after the approval")
        self.git(self.repo_path, "checkout", "main")

        task = self.stored()
        task.branch_name = "feat/x"
        task.worktree_path = None
        task.frozen = Frozen((path,), frozen_at, "plan",
                             pins=pin_files(str(self.repo_path), task, [path], ref=frozen_at, default_branch="main"))
        self.store.save_task(task)
        result = BuiltinExecutor().execute(
            "_builtin:merge", project=self.project, task=task, step_id="merge", carried_output=None,
            store=self.store, working_dir=self.repo_path, merge_commit=approved,
        )
        landed = self.main_file(path) if self.main_has(path) else None
        self.assertNotEqual(landed, "assert True\n", f"outcome={result.outcome}: {result.detail}")

    def test_n6_a_conflict_resolved_to_the_branchs_side_is_touched_per_the_spec(self) -> None:
        """Spec/ADR: 'Anything else is touched, including ... a conflict resolved to either side.'
        Resolved to the branch's side, the file equals the frozen content, is judged untouched,
        and the task's merge silently reverts the default branch's change to the frozen file."""

        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            text = (tree / "shared.md").read_text()
            self.write_text(tree / "shared.md", text.replace("line 1\n", "line one, planned (frozen)\n"))
            self.commit_all(tree, "docs: plan edits shared.md")
            self.write_text(self.repo_path / "shared.md",
                            (self.repo_path / "shared.md").read_text().replace("line 1\n", "line one, main\n"))
            self.commit_all(self.repo_path, "docs: main edits the same line")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            merged = subprocess.run(["git", "merge", "main", "--no-edit"], cwd=tree, capture_output=True, text=True)
            if merged.returncode != 0:
                self.git(tree, "checkout", "--ours", "shared.md")
                self.git(tree, "add", "shared.md")
                self.git(tree, "commit", "--no-edit")
            self.commit(task, {"src/app.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        final = self.stored()
        reverted = final.status == "done" and "line one, main" not in self.main_file("shared.md")
        self.assertFalse(reverted and not final.frozen.touched,
                         "main's change to the frozen file was silently reverted by the task's merge")

    def test_n7_a_mode_change_of_a_frozen_file_is_not_a_touch(self) -> None:
        """S4: content only; a frozen script made non-executable (or executable) is untouched."""

        def plan(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.write_text(tree / "check.sh", "#!/bin/sh\nexit 1\n")
            (tree / "check.sh").chmod(0o755)
            self.commit_all(tree, "test: check")
            return AgentExecutionResult(outcome="done", detail="Planned.")

        seen = {}

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            (tree / "check.sh").chmod(0o644)
            self.commit_all(tree, "chore: mode")
            self.commit(task, {"src/app.py": "x\n"})
            seen["judged"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_with({("planner", 1): plan, ("developer", 1): develop, ("planner", 2): stop})
        self.assertEqual(seen["judged"], ["check.sh"])


class PersistenceTests(_Engine):
    def test_the_frozen_set_is_stored_on_the_task(self) -> None:
        task = self.stored()
        task.frozen = Frozen(("a.md", "b.md"), "c1", "plan").with_touched([FrozenTouch("a.md", "develop", "c2")])
        self.store.update_task_engine_state(task)
        self.assertEqual(self.stored().frozen, task.frozen)
        task.frozen = Frozen(("a.md",), "c9", "plan")
        self.store.update_task_engine_state(task)
        self.assertEqual(self.stored().frozen, Frozen(("a.md",), "c9", "plan"))

    def test_the_task_payload_names_the_frozen_files(self) -> None:
        from foreman.services.tasks import TaskService

        task = self.stored()
        task.frozen = Frozen(("a.md",), "c1", "plan")
        self.store.update_task_engine_state(task)
        payload = TaskService(self.store).get_task(task.id)
        self.assertEqual(payload["frozen"]["files"], ["a.md"])
        self.assertEqual(payload["frozen"]["step"], "plan")


if __name__ == "__main__":
    unittest.main()

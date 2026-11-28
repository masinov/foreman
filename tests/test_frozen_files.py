"""A step can freeze what it committed; frozen_touched is a fact and a merge check (ADR-0041 section 3, FOR-115)."""

from __future__ import annotations

import unittest
from dataclasses import replace

from foreman.definitions.routes import parse_fact, words_of
from foreman.definitions.roles import scopes_may_overlap, write_scopes_of
from foreman.definitions.workflows import WorkflowLoadError, load_workflow_text
from foreman.domain.frozen import Frozen, FrozenTouch
from foreman.domain.labels import patterns_may_overlap
from foreman.domain.models import CompletionEvidence
from foreman.engine.builtins.completion import CompletionGuard
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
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
    def test_a_second_freeze_joins_the_files_and_lets_go_of_what_was_touched(self) -> None:
        first = Frozen(("a.md",), commit="c1", step="plan").touched_by([FrozenTouch("a.md", "develop", "c2")])
        again = first.frozen_again(["a.md", "b.md"], commit="c3", step="plan")
        self.assertEqual((again.files, again.commit, again.touched), (("a.md", "b.md"), "c3", ()))

    def test_it_round_trips_and_unreadable_is_empty(self) -> None:
        frozen = Frozen(("a.md",), "c1", "plan").touched_by([FrozenTouch("a.md", "develop", "c2")])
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
            self.commit(task, {"spec.md": "spec\n"})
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
        self.assertIn("Froze 1 file", lines)
        self.assertTrue(any(l.startswith("Changed 1 frozen file, frozen by plan: plan.md") for l in lines), lines)

        # The second visit froze again: its file joined, the commit moved, the touch was let go.
        frozen_events = self.events("engine.files_frozen")
        self.assertEqual([e.payload["count"] for e in frozen_events], [2, 1])
        self.assertEqual(frozen_events[1].payload["files"], ["spec.md"])
        self.assertEqual(frozen_events[1].payload["total"], 3)
        self.assertEqual(frozen_events[1].payload["accepted"], ["plan.md"])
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
        self.assertIn("changed by step 'develop'", reason)
        self.assertIn("frozen by step 'plan'", reason)
        self.assertIn("waive-merge", reason)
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
        self.assertIsNone(guard._completion_guard_block_reason(task, evidence, self.project, self.store))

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


class PersistenceTests(_Engine):
    def test_the_frozen_set_is_stored_on_the_task(self) -> None:
        task = self.stored()
        task.frozen = Frozen(("a.md", "b.md"), "c1", "plan").touched_by([FrozenTouch("a.md", "develop", "c2")])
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

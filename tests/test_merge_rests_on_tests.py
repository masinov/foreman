"""A merge always rests on its tests, and only a merge gate's approval is the merge's (FOR-333).

FOR-F229: ``merge_approved`` is met only by a decision at a gate before the
merge. FOR-F230: a merge step whose ``requires`` leaves out the tests is
refused where a workflow is saved or a task starts with it; a task already
pinned to one is told so at its merge. FOR-F231: the list an older workflow is
given is never made without the roles that say whether it reviews security.
FOR-F309: the latest decision about a commit is the one that counts, FOR-F370:
by its time, not by the text of it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor
from foreman.data import WORKFLOWS_DIR
from foreman.definitions.layers import DefinitionError, project_definitions, save_role, save_workflow
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.definitions.task_workflow import TaskWorkflowError, pin_task_workflow, task_workflow
from foreman.definitions.workflows import (
    WorkflowDefinition,
    WorkflowLoadError,
    legacy_merge_requirements,
    load_workflow_text,
    load_workflows,
    workflow_digest,
    workflow_text,
)
from foreman.domain.actors import person_actor
from foreman.domain.facts import AGENT_SAID, ENGINE_RAN, PERSON_SAID, make_fact
from foreman.domain.merge_requirements import (
    EvaluationContext,
    MergeRequirement,
    RequirementOutcome,
    evaluate_requirements,
)
from foreman.domain.models import Project, Sprint, Task, utc_now_text
from foreman.domain.transitions import POLICY, Transition, move_task
from foreman.domain.workflow_instances import WorkflowInstance
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.builtins.completion import merge_refusals
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.resident import ResidentEngine
from foreman.engine.results import AgentExecutionResult
from foreman.mutations.base import MutationError
from foreman.store import ForemanStore
from test_merge_requirements import _git, _init_repo
from test_task_responsible import _as, _team

SHIPPED = ("development", "development_planned", "development_tiered", "development_secure")
REQUIRES = 'requires = ["tests_passed", "code_review"]'


def _development(workflow_id: str, requires: str | None) -> str:
    """The shipped development workflow under another id, its merge step declaring ``requires`` (none: nothing)."""

    text = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")
    text = text.replace('id = "development"', f'id = "{workflow_id}"', 1)
    assert REQUIRES in text
    return text.replace(REQUIRES, f"requires = {requires}" if requires is not None else "", 1)


def _with_plan_gate(workflow_id: str = "plan_gated") -> str:
    """``development`` with a planner and a person's approval of the plan before develop, and an approved merge."""

    text = _development(workflow_id, '["tests_passed", "merge_approved"]')
    head, steps = text.split("[[steps]]", 1)
    plan = (
        '[[steps]]\nid = "plan"\nrole = "planner"\n\n'
        '[[steps]]\nid = "plan_ok"\nrole = "_builtin:human_gate"\npolicy = "plan_approval"\n\n'
    )
    routes = "".join(
        f'\n[[transitions]]\nfrom = "{a}"\ntrigger = "completion:{outcome}"\nto = "{b}"\n'
        for a, outcome, b in (
            ("plan", "done", "plan_ok"),
            ("plan_ok", "approve", "develop"),
            ("plan_ok", "deny", "plan"),
            ("plan_ok", "steer", "plan"),
        )
    )
    return head + plan + "[[steps]]" + steps + routes


def _keep(store: ForemanStore, project: Project, workflow_id: str, body: str) -> None:
    """Put a workflow's text in the database as an older Foreman saved it, unchecked."""

    store.add_definition_revision(
        project_id=project.id, kind="workflow", definition_id=workflow_id, body=body,
        removed=False, changed_by="an_older_foreman", changed_at=utc_now_text(),
    )


def _load(text: str, **more) -> WorkflowDefinition:
    roles = load_roles()
    return load_workflow_text(text, "w.toml", available_role_ids=set(roles), roles=roles, **more)


def _branch(store: ForemanStore, tmp_path: Path, *, task_type: str = "feature"):
    """A project whose task has a branch with one commit; returns (repo, project, owner, task, head)."""

    repo = _init_repo(tmp_path)
    project, olga, _, _ = _team(store)
    project.repo_path = str(repo)
    store.save_project(project)
    _git(repo, "checkout", "-q", "-b", "feat/work")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feat: work")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    sprint = _as(store, olga).create_sprint(project, title="S1")
    task = store.get_task(_as(store, olga).add_task(sprint, title="Work").id)
    task.task_type = task_type
    task.acceptance_criteria = "- works"
    task.branch_name = "feat/work"
    store.save_task(task)
    return repo, project, olga, task, head


def _record(store: ForemanStore, task: Task, head: str, *, tests: bool = True) -> None:
    common = {"project_id": task.project_id, "owner_id": task.id, "visit": 1, "subject": head}
    facts = [
        make_fact(
            name="review.verdict", level=AGENT_SAID, actor="code_reviewer", step="review",
            value={"outcome": "approve", "decision": "approve", "review_kind": "code"}, **common,
        )
    ]
    if tests:
        facts.append(
            make_fact(
                name="tests.result", level=ENGINE_RAN, actor="_builtin:run_tests", step="test",
                value={"command": "true", "exit_code": 0, "timed_out": False}, **common,
            )
        )
    store.record_facts(facts)


def _pin(store: ForemanStore, task: Task, text: str) -> WorkflowDefinition:
    """Give the task its instance of a workflow as an older Foreman pinned it."""

    workflow = _load(text, kept=True)
    store.start_workflow_instance(
        WorkflowInstance(
            id=f"wfi-{task.id}", owner_kind="task", owner_id=task.id, project_id=task.project_id,
            workflow_id=workflow.id, definition_text=workflow_text(workflow),
            definition_digest=workflow_digest(workflow), chosen_by="project", started_at=utc_now_text(),
        ),
        named=task.named_workflow,
    )
    return workflow


def _merge(store: ForemanStore, project: Project, task: Task):
    return BuiltinExecutor().execute(
        "_builtin:merge", project=project, task=task, step_id="merge", carried_output=None, store=store
    )


# --- FOR-F229: only a merge gate's approval is the merge's --------------------------------


def _decide(
    store: ForemanStore, task: Task, actor: str, step: str, head: str, decision: str = "approve"
) -> None:
    store.record_facts(
        [
            make_fact(
                project_id=task.project_id, owner_id=task.id, name="gate.decision",
                value={"decision": decision, "note": None, "policy": None},
                level=PERSON_SAID, actor=actor, step=step, visit=1, subject=head,
            )
        ]
    )


def _policy_approves(store: ForemanStore, task: Task, step: str, to: str, head: str) -> None:
    task.workflow_current_step = step
    move = move_task(task, to, made_by=POLICY, outcome="approve", actor="some_setting=auto", subject=head)
    assert move is not None
    store.write_moves_alone([move])
    task.pending_moves.clear()


@pytest.mark.parametrize("by", ["person", "policy"])
def test_a_plans_approval_does_not_approve_the_merge_and_the_merge_gates_does(
    store: ForemanStore, tmp_path: Path, by: str
) -> None:
    repo, project, olga, task, head = _branch(store, tmp_path)
    save_workflow(store, project.id, _with_plan_gate(), changed_by="olga")
    project.workflow_id = "plan_gated"
    store.save_project(project)
    _record(store, task, head)

    def approve(step: str, to: str) -> None:
        if by == "person":
            _decide(store, task, person_actor(olga.id), step, head)
        else:
            _policy_approves(store, task, step, to, head)

    before = _git(repo, "rev-parse", "main")
    approve("plan_ok", "develop")
    refused = _merge(store, project, task)
    assert refused.outcome == "blocked", refused.detail
    assert refused.detail == "Merge has not been approved for this commit."
    assert _git(repo, "rev-parse", "main") == before

    approve("merge_approval", "merge")
    merged = _merge(store, project, task)
    assert merged.outcome == "success", merged.detail


def _approval(*decided, gates=("merge_approval",), head: str = "a" * 40, times=()) -> RequirementOutcome:
    """``merge_approved`` for ``head`` after ``decided``, in order: (who, outcome, gate, commit).

    Each is a second after the one before it, or at its own of ``times``.
    """

    facts, moves = [], []
    for number, (by, outcome, gate, commit) in enumerate(decided, start=1):
        at = times[number - 1] if times else f"2026-12-23T10:00:{number:02d}.000000Z"
        if by == "person":
            facts.append(
                make_fact(
                    project_id="p", owner_id="t", name="gate.decision", value={"decision": outcome},
                    level=PERSON_SAID, actor="mia", step=gate, visit=number, subject=commit, at=at,
                )
            )
        else:
            moves.append(
                Transition(
                    id=f"tr-{number}", project_id="p", owner_kind="task", owner_id="t", from_step=gate,
                    to_step="merge", outcome=outcome, made_by=POLICY, actor="merge_approval=auto",
                    subject=commit, at=at,
                )
            )
    ctx = EvaluationContext(
        task_type="fix", has_criteria=True, head_sha=head, facts=facts, transitions=moves,
        evidence=None, pass_over_for=lambda _: None, merge_gates=frozenset(gates),
    )
    (outcome,) = evaluate_requirements((MergeRequirement("merge_approved"),), ctx)
    return outcome


HEAD, OTHER = "a" * 40, "b" * 40
GATE, SECOND = "merge_approval", "release_approval"


@pytest.mark.parametrize(
    ("decided", "status"),
    [
        # Both orders at one gate, on one commit.
        ([("person", "approve", GATE, HEAD), ("person", "deny", GATE, HEAD)], "unmet"),
        ([("person", "deny", GATE, HEAD), ("person", "approve", GATE, HEAD)], "met"),
        # Two gates that both lead to the merge: the latest decision of either.
        ([("person", "approve", GATE, HEAD), ("person", "deny", SECOND, HEAD)], "unmet"),
        ([("person", "deny", GATE, HEAD), ("person", "approve", SECOND, HEAD)], "met"),
        # A gate that is not the merge's takes nothing away and gives nothing.
        ([("person", "approve", GATE, HEAD), ("person", "deny", "plan_ok", HEAD)], "met"),
        ([("person", "deny", GATE, HEAD), ("person", "approve", "plan_ok", HEAD)], "unmet"),
        # A decision about another commit says nothing of this one.
        ([("person", "approve", GATE, HEAD), ("person", "deny", GATE, OTHER)], "met"),
        ([("person", "deny", GATE, HEAD), ("person", "approve", GATE, OTHER)], "unmet"),
        ([("person", "approve", GATE, OTHER)], "unmet"),
        # A setting's approval is one of the decisions, in its place in time.
        ([("policy", "approve", GATE, HEAD), ("person", "deny", GATE, HEAD)], "unmet"),
        ([("person", "deny", GATE, HEAD), ("policy", "approve", GATE, HEAD)], "met"),
        ([("policy", "approve", GATE, HEAD), ("person", "deny", GATE, OTHER)], "met"),
    ],
)
def test_the_latest_decision_about_the_commit_is_the_merges(decided, status: str) -> None:
    """FOR-F309: an approval does not outlive a later denial of the same commit."""

    outcome = _approval(*decided, gates=(GATE, SECOND))
    assert outcome.status == status
    denied = any(kind == "deny" and commit == HEAD and gate != "plan_ok" for _, kind, gate, commit in decided)
    if status == "unmet":
        assert outcome.reason == (
            "The latest decision at the merge's gate denied this commit."
            if denied
            else "Merge has not been approved for this commit."
        )


@pytest.mark.parametrize(
    ("first", "second", "status"),
    [
        (("policy", "approve"), ("person", "deny"), "unmet"),
        (("person", "deny"), ("policy", "approve"), "met"),
    ],
)
@pytest.mark.parametrize(
    "times",
    [
        # As the store reads them back: no fraction on an exact second, so the
        # earlier of these two is the later one as text.
        ("2026-12-23T10:00:00Z", "2026-12-23T10:00:00.500000Z"),
        ("2026-12-23T10:00:00.500000Z", "2026-12-23T10:00:01Z"),
    ],
)
def test_decisions_within_a_second_are_ordered_by_time_not_text(first, second, status: str, times) -> None:
    """FOR-F370: a person's decision and a policy's move, one of them on an exact second."""

    decided = [(*who_and_what, GATE, HEAD) for who_and_what in (first, second)]
    assert _approval(*decided, times=times).status == status


def test_a_policys_move_whose_time_cannot_be_read_does_not_outrank_a_denial() -> None:
    decided = [("person", "deny", GATE, HEAD), ("policy", "approve", GATE, HEAD)]
    assert _approval(*decided, times=("2026-12-23T10:00:00Z", "zzz")).status == "unmet"


def test_a_denied_commit_is_not_merged_until_it_is_approved_again(store: ForemanStore, tmp_path: Path) -> None:
    repo, project, olga, task, head = _branch(store, tmp_path)
    save_workflow(store, project.id, _with_plan_gate(), changed_by="olga")
    project.workflow_id = "plan_gated"
    store.save_project(project)
    _record(store, task, head)
    before = _git(repo, "rev-parse", "main")
    who = person_actor(olga.id)

    _decide(store, task, who, "merge_approval", head)
    _decide(store, task, who, "merge_approval", head, "deny")
    assert [name for name, _ in merge_refusals(store, project, task)] == ["merge_approved"]
    assert _merge(store, project, task).outcome == "blocked"
    assert _git(repo, "rev-parse", "main") == before

    _decide(store, task, who, "merge_approval", head)
    merged = _merge(store, project, task)
    assert merged.outcome == "success", merged.detail


def test_the_merges_gates_are_read_from_the_graph() -> None:
    assert _load(_with_plan_gate()).merge_gates("merge") == {"merge_approval"}
    assert _load(_with_plan_gate()).merge_gates() == {"merge_approval"}
    for workflow_id in SHIPPED:
        assert load_workflows()[workflow_id].merge_gates("merge") == {"merge_approval"}, workflow_id

    route = '[[transitions]]\nfrom = "merge_approval"\ntrigger = "completion:approve"\nto = "merge"\n'
    base = _development("gated", '["tests_passed", "merge_approved"]')
    assert route in base

    def between(role: str, outcomes: tuple[str, ...], ok: str, extra: str = "") -> str:
        step = f'[[steps]]\nid = "between"\nrole = "{role}"\n{extra}\n'
        routes = route.replace('to = "merge"', 'to = "between"') + "".join(
            f'\n[[transitions]]\nfrom = "between"\ntrigger = "completion:{outcome}"\n'
            f'to = "{"merge" if outcome == ok else "develop"}"\n'
            for outcome in outcomes
        )
        return base.replace(route, routes).replace("[[transitions]]", step + "[[transitions]]", 1)

    # A command after the approval changes nothing of what was approved.
    command = between("_builtin:command", ("success", "failure"), "success", 'command = "true"')
    assert _load(command).merge_gates("merge") == {"merge_approval"}
    # A second gate: the last one is the merge's.
    second = between("_builtin:human_gate", ("approve", "deny", "steer"), "approve")
    assert _load(second).merge_gates("merge") == {"between"}


# --- FOR-F230: a merge always rests on passed tests ---------------------------------------


@pytest.mark.parametrize("requires", ["[]", '["code_review"]', '["merge_approved", "code_review"]'])
def test_a_merge_step_without_the_tests_is_refused_when_loaded_and_when_saved(
    store: ForemanStore, requires: str
) -> None:
    project, _, _, _ = _team(store)
    text = _development("untested", requires)
    says = r"step 'merge': requires does not name 'tests_passed', and a merge always rests on passed tests"
    with pytest.raises(WorkflowLoadError, match=says):
        _load(text)
    with pytest.raises(DefinitionError, match=says):
        save_workflow(store, project.id, text, changed_by="olga")
    with pytest.raises(DefinitionError, match=says):
        save_workflow(store, None, text, changed_by="olga")
    assert not store.current_definitions(project.id) and not store.current_definitions(None)


def test_no_task_starts_with_a_kept_workflow_that_merges_untested_and_the_project_goes_on(
    store: ForemanStore,
) -> None:
    project, olga, _, _ = _team(store)
    _keep(store, project, "untested", _development("untested", "[]"))
    sprint = _as(store, olga).create_sprint(project, title="S1")
    first = store.get_task(_as(store, olga).add_task(sprint, title="First").id)
    second = store.get_task(_as(store, olga).add_task(sprint, title="Second").id)

    # Another workflow of the same project starts its tasks, and a role is still saved.
    assert pin_task_workflow(store, first).id == "development"
    role = (default_roles_dir() / "developer.toml").read_text(encoding="utf-8")
    save_role(store, project.id, role, changed_by="olga")

    with pytest.raises(MutationError, match="tests_passed"):
        _as(store, olga).change_project(project, fields={"workflow_id": "untested"}, host_level=False)

    project = store.get_project(project.id)
    project.workflow_id = "untested"
    store.save_project(project)
    with pytest.raises(TaskWorkflowError, match=r"does not start: Step 'merge': requires does not name 'tests_passed'"):
        pin_task_workflow(store, second)
    assert store.workflow_instance("task", second.id) is None


@pytest.mark.parametrize("still_kept", [True, False])
@pytest.mark.parametrize("task_type", ["feature", "docs"])
def test_a_task_pinned_to_one_is_told_so_at_its_merge_and_not_merged(
    store: ForemanStore, tmp_path: Path, still_kept: bool, task_type: str
) -> None:
    repo, project, _, task, head = _branch(store, tmp_path, task_type=task_type)
    if still_kept:
        _keep(store, project, "untested", _development("untested", '["code_review"]'))
    _pin(store, task, _development("untested", '["code_review"]'))
    _record(store, task, head)
    pinned = task_workflow(store, task)
    assert pinned is not None and pinned.merge_requires == (MergeRequirement("code_review"),)

    before = _git(repo, "rev-parse", "main")
    assert [name for name, _ in merge_refusals(store, project, task)] == ["tests_not_required"]
    result = _merge(store, project, task)
    assert result.outcome == "blocked"
    assert "does not require 'tests_passed' at its merge step" in result.detail
    assert task.status == "blocked" and task.blocked_reason == result.detail
    assert _git(repo, "rev-parse", "main") == before


@pytest.mark.parametrize("tested", [True, False])
def test_passing_over_the_missing_requirement_still_reads_the_tests(
    store: ForemanStore, tmp_path: Path, tested: bool
) -> None:
    _, project, olga, task, head = _branch(store, tmp_path)
    _pin(store, task, _development("untested", '["code_review"]'))
    _record(store, task, head, tests=tested)

    def move(*names: str) -> None:
        _as(store, olga).move_task_to_step(
            store.get_task(task.id), "merge", reason="The tests passed.", pass_over=names,
            merge_refusals=lambda p, t: merge_refusals(store, p, t),
        )

    if not tested:
        with pytest.raises(MutationError, match="refuse it: tests_not_run"):
            move("tests_not_required")
        return
    move("tests_not_required")
    merged = _merge(store, project, store.get_task(task.id))
    assert merged.outcome == "success", merged.detail


class ThroughTheEngine(OrchestratorTestCase):
    def _seed(self, store: ForemanStore, repo_path: Path) -> Task:
        """A project whose kept workflow merges untested, and one task of it."""

        store.initialize()
        now = utc_now_text()
        project = Project(
            id="p1", name="P", repo_path=str(repo_path), workflow_id="untested",
            settings={"test_command": "true", "merge_approval": "auto"}, created_at=now, updated_at=now,
        )
        store.save_project(project)
        _keep(store, project, "untested", _development("untested", "[]"))
        store.save_sprint(
            Sprint(id="s1", project_id="p1", title="S", status="active", created_at=now, started_at=now)
        )
        return store.save_task(
            Task(
                id="t1", sprint_id="s1", project_id="p1", title="Work", task_type="feature",
                acceptance_criteria="- works", created_at=now,
            )
        )

    def test_the_engine_runs_a_pinned_task_to_its_merge_and_stops_it_there(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        def develop(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
            work = self.work_dir(task, repo_path)
            self.write_text(work / "feature.py", "x = 1\n")
            self.commit_all(work, "feat: work")
            return AgentExecutionResult(outcome="done", detail="Done.")

        def approve(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
            return AgentExecutionResult(outcome="approve", detail="Approved.")

        executor = ScriptedAgentExecutor({("developer", 1): develop, ("code_reviewer", 1): approve})
        with ForemanStore(db_path) as store:
            _pin(store, self._seed(store, repo_path), _development("untested", "[]"))
            # The project has moved on to a workflow it can use; the task keeps its own.
            project = store.get_project("p1")
            project.workflow_id = "development"
            store.save_project(project)
            before = self.git(repo_path, "rev-parse", "main").stdout
            ForemanOrchestrator(store, agent_executor=executor).run_project("p1")

            task = store.get_task("t1")
            self.assertEqual(task.status, "blocked")
            self.assertIn("does not require 'tests_passed' at its merge step", task.blocked_reason)
            self.assertIn("merge", [run.workflow_step for run in store.list_runs(task_id="t1")])
            self.assertEqual(self.git(repo_path, "rev-parse", "main").stdout, before)

    def test_the_engine_starts_no_task_with_it_and_says_so_once(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        with ForemanStore(db_path) as store:
            self._seed(store, repo_path)
            orchestrator = ForemanOrchestrator(store, agent_executor=ScriptedAgentExecutor({}))
            result = ResidentEngine(store=store, project_id="p1", orchestrator=orchestrator).run(once=True)
            self.assertEqual((result.exit_code, result.blocked_task_ids), (1, ()))
            self.assertIn("requires does not name 'tests_passed'", result.detail)

            # The project is held, not the task (FOR-F125): nobody has it to unblock.
            self.assertEqual(store.get_task("t1").status, "todo")
            self.assertIsNone(store.workflow_instance("task", "t1"))


@pytest.mark.parametrize("declared", [True, False])
@pytest.mark.parametrize("workflow_id", SHIPPED)
def test_the_shipped_workflows_and_a_projects_copies_of_them_load(
    store: ForemanStore, workflow_id: str, declared: bool
) -> None:
    project, _, _, _ = _team(store)
    text = (WORKFLOWS_DIR / f"{workflow_id}.toml").read_text(encoding="utf-8")
    shipped = _load(text)
    if not declared:  # a copy saved before merge steps declared what they require
        text = "\n".join(line for line in text.splitlines() if not line.startswith("requires = "))
    _keep(store, project, workflow_id, text)
    kept = project_definitions(store, project.id).workflows[workflow_id]
    assert kept.merge_requires == shipped.merge_requires
    assert save_workflow(store, project.id, text, changed_by="olga").merge_requires == shipped.merge_requires


# --- FOR-F231: what an older workflow required is never told without its roles ------------


def test_an_older_workflow_loaded_without_its_roles_is_refused_not_given_a_shorter_list() -> None:
    roles = load_roles()
    text = (WORKFLOWS_DIR / "development_secure.toml").read_text(encoding="utf-8")
    text = "\n".join(line for line in text.splitlines() if not line.startswith("requires = "))
    with pytest.raises(WorkflowLoadError, match=r"cannot be told without the roles.*security_reviewer"):
        load_workflow_text(text, "secure.toml", available_role_ids=set(roles))
    with pytest.raises(WorkflowLoadError, match=r"cannot be told without the roles"):
        load_workflow_text(text, "secure.toml", kept=True)

    workflow = load_workflow_text(text, "secure.toml", available_role_ids=set(roles), roles=roles)
    assert [r.name for r in workflow.merge_requires] == ["tests_passed", "code_review", "security_review"]

    some = {role_id: role for role_id, role in roles.items() if role_id != "security_reviewer"}
    with pytest.raises(WorkflowLoadError, match=r"'security_review' \(role 'security_reviewer'\)"):
        legacy_merge_requirements(workflow, some)

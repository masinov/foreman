"""Declared merge requirements, ledger evaluation, parity expectations, and timeline display (FOR-284, ADR-0053 decision 3)."""

from __future__ import annotations

import ast
import json
import subprocess
import tomllib
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

import test_workflow_gates as gates_tests
from engine_support import SCRIPTED_TESTS, RepoTestCase, reviewed
from foreman.cli import main
from foreman.cli.tasks.timeline import describe_timeline
from foreman.data import WORKFLOWS_DIR
from foreman.definitions.layers import DefinitionError, project_definitions, save_workflow
from foreman.definitions.roles import REVIEW_KINDS, load_roles
from foreman.definitions.workflows import (
    WorkflowLoadError,
    legacy_merge_requirements,
    load_workflow_text,
    load_workflows,
)
from foreman.domain.actors import person_actor
from foreman.domain.facts import AGENT_SAID, ENGINE_RAN, PERSON_SAID, make_fact
from foreman.domain.merge_checks import PassOver
from foreman.domain.merge_requirements import (
    MERGE_GUARD_FACT,
    MergeRequirement,
    level_allowed,
    parse_requirement,
)
from foreman.domain.models import CompletionEvidence, utc_now_text
from foreman.domain.transitions import OVERRIDE, POLICY, move_task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.builtins.completion import CompletionGuard
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.runner.base import AgentEvent
from foreman.services import Services
from foreman.store import ForemanStore
from test_task_responsible import _as, _team

ROOT = Path(__file__).resolve().parents[1]
GUARD_PATH = ROOT / "foreman" / "engine" / "builtins" / "completion.py"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _init_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


# --- 1. Shipped workflows declare exact requirements -----------------------------------------


def test_every_shipped_workflow_declares_exact_merge_requirements() -> None:
    roles = load_roles()
    workflows = load_workflows(available_role_ids=roles, roles=roles)
    expected = {
        "development": ["tests_passed", "code_review"],
        "development_planned": ["tests_passed", "code_review"],
        "development_tiered": ["tests_passed", "code_review"],
        "development_secure": ["tests_passed", "code_review", "security_review"],
    }
    for wf_id, expected_names in expected.items():
        # Verify the shipped TOML itself explicitly declares `requires` (not filled by fallback).
        raw = tomllib.loads((WORKFLOWS_DIR / f"{wf_id}.toml").read_text(encoding="utf-8"))
        merge_steps = [s for s in raw["steps"] if s["role"] == "_builtin:merge"]
        assert len(merge_steps) == 1
        assert "requires" in merge_steps[0], wf_id
        assert merge_steps[0]["requires"] == expected_names, wf_id
        # Matches what the old rules would have applied.
        wf = workflows[wf_id]
        assert [r.name for r in wf.merge_requires] == expected_names
        assert wf.merge_requires == legacy_merge_requirements(wf, roles)

    # Sprint workflows have no merge step and no merge requirements.
    for wf_id in ("sprint_default", "sprint_checked"):
        assert workflows[wf_id].merge_requires == ()


# --- 2. Stored workflow without declaration loads, merges as before, and writes out on save ---


def _strip_requires(workflow_id: str, new_id: str) -> str:
    text = (WORKFLOWS_DIR / f"{workflow_id}.toml").read_text(encoding="utf-8")
    text = text.replace(f'id = "{workflow_id}"', f'id = "{new_id}"', 1)
    lines = [line for line in text.splitlines() if not line.startswith("requires = ")]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("base_wf", "expected_names"),
    [
        ("development", ["tests_passed", "code_review"]),
        ("development_secure", ["tests_passed", "code_review", "security_review"]),
    ],
)
def test_stored_workflow_without_requires_loads_merges_as_before_and_writes_out_on_save(
    store: ForemanStore, tmp_path: Path, base_wf: str, expected_names: list[str]
) -> None:
    repo = _init_repo(tmp_path)
    project, olga, _, _ = _team(store)
    project.repo_path = str(repo)
    legacy_id = f"legacy_{base_wf}"
    project.workflow_id = legacy_id
    store.save_project(project)

    # Insert a stored workflow revision directly (simulating a pre-FOR-284 project definition).
    raw_without_requires = _strip_requires(base_wf, legacy_id)
    assert "requires" not in raw_without_requires
    store.add_definition_revision(
        project_id=project.id,
        kind="workflow",
        definition_id=legacy_id,
        body=raw_without_requires,
        removed=False,
        changed_by="pre_for_284",
        changed_at=utc_now_text(),
    )

    # 1. Loading fills in the old rules via legacy_merge_requirements.
    defs = project_definitions(store, project.id)
    loaded = defs.workflows[legacy_id]
    assert [r.name for r in loaded.merge_requires] == expected_names

    # 2. A task merges identically to before (blocked without security review on secure, passes on standard).
    _git(repo, "checkout", "-q", "-b", "feat/legacy")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feat: update app")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")

    sprint = _as(store, olga).create_sprint(project, title="S1")
    task = store.get_task(_as(store, olga).add_task(sprint, title="Legacy task").id)
    task.task_type = "feature"
    task.acceptance_criteria = "- app updated"
    task.branch_name = "feat/legacy"
    task.status = "in_progress"
    store.save_task(task)

    # Record tests.result and code review.verdict in the ledger.
    store.record_facts(
        [
            make_fact(
                project_id=project.id,
                owner_id=task.id,
                name="tests.result",
                value={"command": "true", "exit_code": 0, "timed_out": False},
                level=ENGINE_RAN,
                actor="_builtin:run_tests",
                step="test",
                visit=1,
                subject=head,
            ),
            make_fact(
                project_id=project.id,
                owner_id=task.id,
                name="review.verdict",
                value={"outcome": "approve", "decision": "approve", "review_kind": "code"},
                level=AGENT_SAID,
                actor="code_reviewer",
                step="review",
                visit=1,
                subject=head,
            ),
        ]
    )

    result = BuiltinExecutor().execute(
        "_builtin:merge",
        project=project,
        task=task,
        step_id="merge",
        carried_output=None,
        store=store,
    )
    if "security_review" in expected_names:
        assert result.outcome == "blocked"
        assert "Security review not approved" in result.detail
    else:
        assert result.outcome == "success", result.detail

    # 3. Saving the workflow writes the resolved `requires` list out into stored TOML.
    save_workflow(store, project.id, raw_without_requires, changed_by="olga")
    stored_text = project_definitions(store, project.id).own_workflows[legacy_id]
    parsed = tomllib.loads(stored_text)
    merge_step = next(s for s in parsed["steps"] if s["role"] == "_builtin:merge")
    assert merge_step["requires"] == expected_names


# --- 3. Level validation: lower level refused when loaded and when saved ---------------------


@pytest.mark.parametrize(
    "bad_requires",
    [
        '["tests_passed:agent_said"]',
        '["tests_passed:engine_saw"]',
        '["tests_passed:person_said"]',
        '["tests_passed:worker_said"]',
        '["merge_approved:agent_said"]',
        '["merge_approved:worker_said"]',
        '[{ name = "tests_passed", level = "agent_said" }]',
        '["nonexistent_check"]',
        '["tests_passed", "tests_passed"]',
        '["tests_passed:invented_level"]',
    ],
)
def test_workflow_with_below_registry_level_or_invalid_requires_is_refused_on_save(
    store: ForemanStore, bad_requires: str
) -> None:
    project, _, _, _ = _team(store)
    text = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")
    text = text.replace('id = "development"', 'id = "custom_bad"', 1)
    text = text.replace(
        'requires = ["tests_passed", "code_review"]',
        f"requires = {bad_requires}",
        1,
    )
    roles = load_roles()
    with pytest.raises(WorkflowLoadError):
        load_workflow_text(text, "custom_bad.toml", available_role_ids=roles, roles=roles)
    with pytest.raises(DefinitionError):
        save_workflow(store, project.id, text, changed_by="olga")


def test_workflow_asking_for_higher_level_is_accepted_and_enforced(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _init_repo(tmp_path)
    project, olga, _, _ = _team(store)
    project.repo_path = str(repo)
    text = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")
    text = text.replace('id = "development"', 'id = "strict_review"', 1)
    text = text.replace(
        'requires = ["tests_passed", "code_review"]',
        'requires = ["tests_passed", "code_review:person_said"]',
        1,
    )
    saved = save_workflow(store, project.id, text, changed_by="olga")
    assert saved.merge_requires == (
        MergeRequirement("tests_passed"),
        MergeRequirement("code_review", PERSON_SAID),
    )
    assert level_allowed(PERSON_SAID, AGENT_SAID)
    assert not level_allowed(AGENT_SAID, ENGINE_RAN)
    assert parse_requirement("code_review:agent_said") == MergeRequirement("code_review", None)

    project.workflow_id = "strict_review"
    store.save_project(project)
    _git(repo, "checkout", "-q", "-b", "feat/strict")
    (repo / "app.py").write_text("x = 9\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feat: strict")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")

    sprint = _as(store, olga).create_sprint(project, title="S1")
    task = store.get_task(_as(store, olga).add_task(sprint, title="Strict").id)
    task.task_type = "feature"
    task.acceptance_criteria = "- works"
    task.branch_name = "feat/strict"
    task.status = "in_progress"
    store.save_task(task)
    store.record_facts(
        [
            make_fact(
                project_id=project.id,
                owner_id=task.id,
                name="tests.result",
                value={"command": "true", "exit_code": 0, "timed_out": False},
                level=ENGINE_RAN,
                actor="_builtin:run_tests",
                step="test",
                visit=1,
                subject=head,
            ),
            make_fact(
                project_id=project.id,
                owner_id=task.id,
                name="review.verdict",
                value={"outcome": "approve", "decision": "approve", "review_kind": "code"},
                level=AGENT_SAID,
                actor="code_reviewer",
                step="review",
                visit=1,
                subject=head,
            ),
        ]
    )
    guard = CompletionGuard()
    evidence = guard._build_completion_evidence(project=project, task=task, store=store)
    assert evidence is not None
    evaluation = guard.evaluate_guard(task, evidence, project, store)
    assert not evaluation.passed
    assert [r.status for r in evaluation.requirements] == ["met", "unmet"]
    assert "below the required person_said" in (evaluation.requirements[1].reason or "")


def test_requires_on_non_merge_step_is_refused() -> None:
    text = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")
    text = text.replace(
        '[[steps]]\nid = "develop"\nrole = "developer"',
        '[[steps]]\nid = "develop"\nrole = "developer"\nrequires = ["tests_passed"]',
        1,
    )
    roles = load_roles()
    with pytest.raises(WorkflowLoadError, match="only a _builtin:merge step declares"):
        load_workflow_text(text, "bad_step.toml", available_role_ids=roles, roles=roles)


# --- 4. Parity expectations (verified differentially against the removed old guard) ----------


@pytest.mark.parametrize(
    (
        "task_type",
        "changed_files",
        "has_criteria",
        "tests_state",
        "code_review_state",
        "sec_review_state",
        "workflow_id",
        "pass_overs",
        "frozen_only",
        "expected_refused",
    ),
    [
        # Implementation tasks, standard workflow: all combinations of delta / criteria / tests / review
        ("feature", ("app.py",), True, "passed", "approve", "", "development", (), False, []),
        ("feature", (), True, "passed", "approve", "", "development", (), False, ["no_code_delta"]),
        ("feature", ("README.md",), True, "passed", "approve", "", "development", (), False, ["docs_only_impl_task"]),
        ("feature", ("tests/test_a.py",), True, "passed", "approve", "", "development", (), False, ["docs_only_impl_task"]),
        ("feature", ("app.py",), False, "passed", "approve", "", "development", (), False, ["missing_acceptance_criteria"]),
        ("feature", ("app.py",), False, "not_run", "approve", "", "development", (), False, ["missing_acceptance_criteria", "tests_not_run"]),
        ("feature", ("app.py",), False, "not_run", "", "", "development", (), False, ["missing_acceptance_criteria", "tests_not_run", "code_review"]),
        ("feature", ("app.py",), True, "not_run", "", "", "development", (), False, ["tests_not_run", "proof", "code_review"]),
        ("feature", ("app.py",), True, "passed", "", "", "development", (), False, ["proof", "code_review"]),
        ("feature", ("app.py",), False, "passed", "", "", "development", (), False, ["missing_acceptance_criteria", "code_review"]),
        ("feature", ("app.py",), True, "failed", "approve", "", "development", (), False, ["proof"]),
        ("feature", ("app.py",), False, "failed", "approve", "", "development", (), False, ["missing_acceptance_criteria", "proof"]),
        ("feature", ("app.py",), True, "stale", "approve", "", "development", (), False, ["proof"]),
        ("feature", ("app.py",), True, "uncommitted", "approve", "", "development", (), False, ["proof"]),
        ("feature", ("app.py",), True, "uncommitted", "approve", "", "development", ("proof",), False, []),
        ("feature", ("app.py",), True, "passed", "stale", "", "development", (), False, ["proof"]),
        ("feature", ("app.py",), False, "passed", "stale", "", "development", (), False, ["missing_acceptance_criteria", "proof"]),
        ("feature", ("app.py",), True, "passed", "deny", "", "development", (), False, ["proof", "code_review"]),
        # Pass-overs on individual and combined checks
        ("feature", ("app.py",), False, "not_run", "approve", "", "development", ("missing_acceptance_criteria",), False, ["tests_not_run"]),
        ("feature", ("app.py",), False, "not_run", "approve", "", "development", ("tests_not_run",), False, ["missing_acceptance_criteria"]),
        ("feature", ("app.py",), False, "not_run", "approve", "", "development", ("missing_acceptance_criteria", "tests_not_run"), False, []),
        ("feature", ("app.py",), False, "failed", "approve", "", "development", ("missing_acceptance_criteria",), False, ["proof"]),
        ("feature", ("app.py",), False, "failed", "approve", "", "development", ("missing_acceptance_criteria", "proof"), False, []),
        ("feature", (), False, "not_run", "", "", "development", ("no_code_delta", "missing_acceptance_criteria", "tests_not_run", "code_review"), False, []),
        ("feature", ("README.md",), True, "passed", "approve", "", "development", ("docs_only_impl_task",), False, []),
        # Fix & refactor behave like feature; docs/chore/spike skip impl checks
        ("fix", ("app.py",), True, "passed", "approve", "", "development", (), False, []),
        ("refactor", ("app.py",), True, "failed", "approve", "", "development", (), False, ["proof"]),
        ("docs", ("README.md",), False, "not_run", "", "", "development", (), False, []),
        ("chore", (), False, "not_run", "", "", "development", (), False, []),
        ("spike", ("README.md",), False, "not_run", "", "", "development", (), False, []),
        # Security workflow
        ("feature", ("app.py",), True, "passed", "approve", "", "development_secure", (), False, ["security_review"]),
        ("feature", ("app.py",), True, "passed", "approve", "deny", "development_secure", (), False, ["security_review"]),
        ("feature", ("app.py",), True, "passed", "approve", "approve", "development_secure", (), False, []),
        ("feature", ("app.py",), True, "passed", "approve", "", "development_secure", ("security_review",), False, []),
        ("docs", ("README.md",), False, "not_run", "", "", "development_secure", (), False, []),
        # frozen_only (completion_guard_enabled=False)
        ("feature", (), False, "not_run", "", "", "development_secure", (), True, []),
    ],
)
def test_guard_decisions_match_expected_matrix(
    store: ForemanStore,
    tmp_path: Path,
    task_type: str,
    changed_files: tuple[str, ...],
    has_criteria: bool,
    tests_state: str,
    code_review_state: str,
    sec_review_state: str,
    workflow_id: str,
    pass_overs: tuple[str, ...],
    frozen_only: bool,
    expected_refused: list[str],
) -> None:
    repo = _init_repo(tmp_path)
    project, olga, mia, _ = _team(store)
    project.repo_path = str(repo)
    project.workflow_id = workflow_id
    store.save_project(project)
    sprint = _as(store, olga).create_sprint(project, title="Diff")
    task = store.get_task(_as(store, mia).add_task(sprint, title="Case").id)
    task.task_type = task_type
    task.acceptance_criteria = "- criterion 1" if has_criteria else ""
    task.branch_name = "feat/case"
    store.save_task(task)

    head = "aaaa1111aaaa1111aaaa1111aaaa1111aaaa1111"
    old_sha = "0000111100001111000011110000111100001111"

    facts = []
    failure_reasons: list[str] = []
    outstanding: list[str] = []

    if tests_state == "passed":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="tests.result",
                value={"command": "pytest", "exit_code": 0, "timed_out": False},
                level=ENGINE_RAN, actor="_builtin:run_tests", step="test", visit=1, subject=head,
            )
        )
        tests_status, tested_sha, exit_code = "passed", head, 0
    elif tests_state == "failed":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="tests.result",
                value={"command": "pytest", "exit_code": 1, "timed_out": False},
                level=ENGINE_RAN, actor="_builtin:run_tests", step="test", visit=1, subject=head,
            )
        )
        tests_status, tested_sha, exit_code = "failed", head, 1
        failure_reasons.append("Tests failed (exit code 1).")
    elif tests_state == "stale":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="tests.result",
                value={"command": "pytest", "exit_code": 0, "timed_out": False},
                level=ENGINE_RAN, actor="_builtin:run_tests", step="test", visit=1, subject=old_sha,
            )
        )
        tests_status, tested_sha, exit_code = "stale", old_sha, 0
        failure_reasons.append(f"Tests ran on {old_sha[:7]}; the branch is now at {head[:7]}.")
    elif tests_state == "uncommitted":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="tests.result",
                value={"command": "pytest", "exit_code": 0, "timed_out": False, "uncommitted": True},
                level=ENGINE_RAN, actor="_builtin:run_tests", step="test", visit=1, subject=head,
            )
        )
        tests_status, tested_sha, exit_code = "uncommitted", head, 0
        failure_reasons.append("The tests ran with uncommitted changes.")
    else:
        tests_status, tested_sha, exit_code = "not_run", "", None
        outstanding.append("Tests have not run.")

    if code_review_state == "approve":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="review.verdict",
                value={"outcome": "approve", "decision": "approve", "review_kind": "code"},
                level=AGENT_SAID, actor="code_reviewer", step="review", visit=1, subject=head,
            )
        )
        review_outcome, reviewed_sha = "approve", head
    elif code_review_state == "stale":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="review.verdict",
                value={"outcome": "approve", "decision": "approve", "review_kind": "code"},
                level=AGENT_SAID, actor="code_reviewer", step="review", visit=1, subject=old_sha,
            )
        )
        review_outcome, reviewed_sha = "approve", old_sha
        failure_reasons.append(f"Code review approved {old_sha[:7]}; the branch is now at {head[:7]}.")
    elif code_review_state == "deny":
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="review.verdict",
                value={"outcome": "deny", "decision": "deny", "review_kind": "code"},
                level=AGENT_SAID, actor="code_reviewer", step="review", visit=1, subject=head,
            )
        )
        review_outcome, reviewed_sha = "deny", head
    else:
        review_outcome, reviewed_sha = "", ""

    if has_criteria and review_outcome != "approve":
        outstanding.append("Acceptance criteria are covered once code review approves.")
    if task_type in {"feature", "fix", "refactor"} and not has_criteria:
        failure_reasons.append("No acceptance criteria defined.")

    if sec_review_state:
        facts.append(
            make_fact(
                project_id=project.id, owner_id=task.id, name="review.verdict",
                value={"outcome": sec_review_state, "decision": sec_review_state, "review_kind": "security"},
                level=AGENT_SAID, actor="security_reviewer", step="security_review", visit=1, subject=head,
            )
        )

    store.record_facts(facts)

    if pass_overs:
        move = move_task(
            task,
            "merge",
            made_by=OVERRIDE,
            outcome="move",
            actor=person_actor(mia.id),
            reason="override",
            subject=head,
            passed_over=tuple(
                PassOver(check=c, branch=task.branch_name, commit=head, base=head).as_dict()
                for c in pass_overs
            ),
        )
        assert move is not None
        store.write_moves_alone([move])
        task.pending_moves.clear()

    proof_status = "failed" if failure_reasons else ("pending" if outstanding else "passed")
    evidence = CompletionEvidence(
        task_id=task.id,
        task_title=task.title,
        acceptance_criteria=task.acceptance_criteria or "",
        criteria_count=1 if has_criteria else 0,
        changed_files=changed_files,
        head_sha=head,
        tests_status=tests_status,
        tested_sha=tested_sha,
        test_exit_code=exit_code,
        review_outcome=review_outcome,
        reviewed_sha=reviewed_sha,
        security_review_outcome=sec_review_state,
        security_reviewed_sha=head if sec_review_state else "",
        proof_status=proof_status,
        failure_reasons=tuple(failure_reasons),
        outstanding=tuple(outstanding),
    )

    guard = CompletionGuard()
    refused = guard.refused_checks(task, evidence, project, store, frozen_only=frozen_only)
    assert [name for name, _ in refused] == expected_refused
    if not frozen_only:
        reason = guard._completion_guard_block_reason(task, evidence, project, store)
        assert (reason is None) == (expected_refused == [])


class EndToEndShippedWorkflowTests(RepoTestCase):
    """Run tasks end to end through every shipped task workflow and verify guard facts and timeline."""

    def _helper(self) -> gates_tests.MergeGateFlowTests:
        helper = gates_tests.MergeGateFlowTests()
        helper.new_database = self.new_database
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        self.addCleanup(helper.tearDown)
        return helper

    def _approving_reviewer(self, config):
        yield AgentEvent("agent.started", payload={"command": "fake"})
        yield AgentEvent("agent.command", payload={"command": SCRIPTED_TESTS, "cwd": "/review", "id": "c1"})
        yield AgentEvent("agent.command_result", payload={"id": "c1", "exit_code": 0, "failed": False})
        yield AgentEvent(
            "agent.message",
            payload={"text": reviewed("Looks good.\n\nAPPROVE"), "phase": "result"},
        )
        yield AgentEvent("agent.completed", payload={"session_id": "s"})

    def _verdict_approver(self, config):
        yield AgentEvent("agent.started", payload={"command": "fake"})
        yield AgentEvent(
            "agent.message",
            payload={"text": reviewed("Looks good.\n\nAPPROVE", tests=()), "phase": "result"},
        )
        yield AgentEvent("agent.completed", payload={"session_id": "s"})

    def test_end_to_end_across_every_shipped_task_workflow_records_guard_fact_and_timeline(
        self,
    ) -> None:
        helper = self._helper()
        scenarios = [
            (
                "development",
                {},
                lambda repo: [helper._developer(repo), self._approving_reviewer],
                ["tests_passed", "code_review"],
            ),
            (
                "development_planned",
                {"labels": {"unclear": "Needs planning"}},
                lambda repo: [helper._developer(repo), self._approving_reviewer],
                ["tests_passed", "code_review"],
            ),
            (
                "development_tiered",
                {},
                lambda repo: [helper._developer(repo), self._verdict_approver],
                ["tests_passed", "code_review"],
            ),
            (
                "development_secure",
                {},
                lambda repo: [helper._developer(repo), self._approving_reviewer, self._verdict_approver],
                ["tests_passed", "code_review", "security_review"],
            ),
        ]
        for wf_id, extra_settings, scripts_fn, expected_reqs in scenarios:
            with self.subTest(workflow=wf_id):
                repo, db_path = helper._workspace()
                with ForemanStore(db_path) as store:
                    store.initialize()
                    project, task = helper._seed(store, repo, settings=extra_settings or None)
                    project.workflow_id = wf_id
                    store.save_project(project)

                    orchestrator = ForemanOrchestrator(
                        store,
                        agent_runners={
                            "claude_code": gates_tests._ScriptedRunner(scripts_fn(repo)),
                        },
                    )
                    orchestrator.run_project(project.id)
                    done = store.get_task(task.id)
                    assert done is not None
                    self.assertEqual(done.status, "done", done.blocked_reason)

                    # The merge.guard fact is recorded on the merge step with each requirement and level.
                    guard_facts = [f for f in store.facts(task.id) if f.name == MERGE_GUARD_FACT]
                    self.assertEqual(len(guard_facts), 1)
                    gf = guard_facts[0]
                    self.assertEqual(gf.level, ENGINE_RAN)
                    self.assertEqual(gf.step, "merge")
                    self.assertTrue(gf.value["passed"])
                    reqs = gf.value["requirements"]
                    self.assertEqual([r["name"] for r in reqs], expected_reqs)
                    by_name = {r["name"]: r for r in reqs}
                    self.assertEqual(by_name["tests_passed"]["status"], "met")
                    self.assertEqual(by_name["tests_passed"]["level"], ENGINE_RAN)
                    self.assertTrue(by_name["tests_passed"]["fact_id"])
                    self.assertEqual(by_name["code_review"]["status"], "met")
                    self.assertEqual(by_name["code_review"]["level"], AGENT_SAID)
                    self.assertTrue(by_name["code_review"]["fact_id"])
                    if "security_review" in expected_reqs:
                        self.assertEqual(by_name["security_review"]["status"], "met")
                        self.assertEqual(by_name["security_review"]["level"], AGENT_SAID)
                        self.assertTrue(by_name["security_review"]["fact_id"])

                    # Timeline shows met_by_engine vs met_by_said with each requirement's level.
                    timeline = Services(store).reports.timeline(task.id)
                    merge_visit = next(
                        e for e in timeline["entries"] if e["kind"] == "visit" and e["step"] == "merge"
                    )
                    guard_entry = next(f for f in merge_visit["engine"] if f["name"] == MERGE_GUARD_FACT)
                    self.assertEqual(
                        [r["name"] for r in guard_entry["guard"]["met_by_engine"]],
                        ["tests_passed"],
                    )
                    self.assertEqual(
                        [r["name"] for r in guard_entry["guard"]["met_by_said"]],
                        [name for name in expected_reqs if name != "tests_passed"],
                    )
                    rendered = "\n".join(describe_timeline(timeline))
                    self.assertIn("Met by engine: tests_passed [engine_ran", rendered)
                    self.assertIn("Met by said: code_review [agent_said", rendered)
                    if "security_review" in expected_reqs:
                        self.assertIn("Met by said: security_review [agent_said", rendered)


# --- 5. Guard reads the ledger after pruning, handles merge_approved & pass-overs in timeline ---


def test_guard_reads_ledger_after_runs_and_events_are_pruned_and_reports_pass_over_in_timeline(
    database: str, tmp_path: Path
) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feat/pruned")
    (repo / "app.py").write_text("x = 42\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feat: pruned work")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")

    with ForemanStore(database) as store:
        store.initialize()
        project, olga, mia, _ = _team(store)
        project.repo_path = str(repo)
        store.save_project(project)
        sprint = _as(store, olga).create_sprint(project, title="S1")
        task = store.get_task(_as(store, mia).add_task(sprint, title="Pruned").id)
        task.task_type = "feature"
        task.acceptance_criteria = "- works"
        task.branch_name = "feat/pruned"
        task.status = "in_progress"
        task.start_visit("merge")
        store.save_task(task)

        # Ledger holds tests.result ONLY (no runs or events at all — simulating pruned runs/events).
        test_fact = make_fact(
            project_id=project.id,
            owner_id=task.id,
            name="tests.result",
            value={"command": "pytest", "exit_code": 0, "timed_out": False},
            level=ENGINE_RAN,
            actor="_builtin:run_tests",
            step="test",
            visit=1,
            subject=head,
        )
        store.record_facts([test_fact])

        # Mia passes over code_review (and proof for criteria coverage) for this commit.
        override = move_task(
            task,
            "merge",
            made_by=OVERRIDE,
            outcome="move",
            actor=person_actor(mia.id),
            reason="Reviewed pair-programming.",
            subject=head,
            passed_over=(
                PassOver(check="proof", branch=task.branch_name, commit=head, base=head).as_dict(),
                PassOver(check="code_review", branch=task.branch_name, commit=head, base=head).as_dict(),
            ),
        )
        assert override is not None
        store.write_moves_alone([override])
        task.pending_moves.clear()

        guard = CompletionGuard()
        evidence = guard._build_completion_evidence(project=project, task=task, store=store)
        assert evidence is not None
        # EvidenceBuilder saw no events (tests_status == not_run), yet the guard reads the ledger!
        assert evidence.tests_status == "not_run"
        evaluation = guard.evaluate_guard(task, evidence, project, store)
        assert evaluation.passed
        by_name = {r.name: r for r in evaluation.requirements}
        assert by_name["tests_passed"].status == "met"
        assert by_name["tests_passed"].fact_id == test_fact.id
        assert by_name["tests_passed"].level == ENGINE_RAN
        assert by_name["code_review"].status == "passed_over"
        assert by_name["code_review"].passed_over_by == person_actor(mia.id)

        # Record the merge.guard fact and check `foreman task timeline` CLI output & JSON.
        store.record_facts(
            [
                make_fact(
                    project_id=project.id,
                    owner_id=task.id,
                    name=MERGE_GUARD_FACT,
                    value=evaluation.fact_value(),
                    level=ENGINE_RAN,
                    actor="_builtin:merge",
                    step="merge",
                    visit=1,
                    subject=head,
                )
            ]
        )

    out_text = StringIO()
    with redirect_stdout(out_text):
        assert main(["task", "timeline", task.id, "--db", database]) == 0
    rendered = out_text.getvalue()
    assert f"Met by engine: tests_passed [engine_ran by _builtin:run_tests, fact {test_fact.id}]" in rendered
    assert "Passed over: code_review (by mia," in rendered

    out_json = StringIO()
    with redirect_stdout(out_json):
        assert main(["task", "timeline", task.id, "--json", "--db", database]) == 0
    payload = json.loads(out_json.getvalue())
    merge_visit = next(e for e in payload["entries"] if e["kind"] == "visit" and e["step"] == "merge")
    guard_fact = next(f for f in merge_visit["engine"] if f["name"] == MERGE_GUARD_FACT)
    assert guard_fact["guard"]["met_by_engine"][0]["name"] == "tests_passed"
    assert guard_fact["guard"]["passed_over"][0]["passed_over_by"] == "mia"


def test_merge_approved_requirement_met_by_person_or_policy(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _init_repo(tmp_path)
    project, olga, _, _ = _team(store)
    project.repo_path = str(repo)
    store.save_project(project)
    sprint = _as(store, olga).create_sprint(project, title="S1")
    task = store.get_task(_as(store, olga).add_task(sprint, title="Approved").id)
    task.task_type = "feature"
    task.acceptance_criteria = "- ok"
    task.branch_name = "feat/approved"
    store.save_task(task)
    head = "bbbb2222bbbb2222bbbb2222bbbb2222bbbb2222"
    evidence = CompletionEvidence(
        task_id=task.id, task_title=task.title, acceptance_criteria="- ok",
        criteria_count=1, changed_files=("app.py",), head_sha=head,
        tests_status="passed", tested_sha=head, review_outcome="approve",
        reviewed_sha=head, proof_status="passed",
    )
    guard = CompletionGuard()
    reqs = (MergeRequirement("tests_passed"), MergeRequirement("merge_approved"))

    # Unmet initially.
    ev_unmet = guard.evaluate_guard(task, evidence, project, store, requires=reqs)
    assert not ev_unmet.passed
    assert [name for name, _ in ev_unmet.refusals] == ["merge_approved"]

    # Met by policy transition, out of the merge's gate.
    task.workflow_current_step = "merge_approval"
    policy_move = move_task(
        task, "merge", made_by=POLICY, outcome="approve", actor="merge_approval=auto", subject=head
    )
    assert policy_move is not None
    store.write_moves_alone([policy_move])
    task.pending_moves.clear()
    ev_policy = guard.evaluate_guard(task, evidence, project, store, requires=reqs)
    assert ev_policy.passed
    assert ev_policy.requirements[1].level == POLICY
    assert ev_policy.requirements[1].actor == "merge_approval=auto"

    # Met by person_said gate.decision fact (takes precedence).
    gate_fact = make_fact(
        project_id=project.id, owner_id=task.id, name="gate.decision",
        value={"decision": "approve", "note": "ship it", "policy": "merge_approval"},
        level=PERSON_SAID, actor=person_actor(olga.id), step="merge_approval", visit=1, subject=head,
    )
    store.record_facts([gate_fact])
    ev_person = guard.evaluate_guard(task, evidence, project, store, requires=reqs)
    assert ev_person.passed
    assert ev_person.requirements[1].level == PERSON_SAID
    assert ev_person.requirements[1].fact_id == gate_fact.id


# --- 6. Guard source contains no workflow name, step name, or kind of review -----------------


def test_guard_code_names_no_workflow_step_or_review_kind() -> None:
    """Acceptance criterion: no workflow's name, step's name, or kind of review is written in the guard's code."""

    source = GUARD_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(GUARD_PATH))

    shipped_workflows = load_workflows()
    workflow_names = set(shipped_workflows)
    step_names = {
        step.id
        for wf in shipped_workflows.values()
        if not wf.is_sprint_workflow
        for step in wf.steps
    }
    forbidden_strings = workflow_names | step_names | set(REVIEW_KINDS)

    # Check every string literal in code (ignoring module/function/class docstrings).
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                docstrings.add(id(node.body[0].value))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            assert node.value not in forbidden_strings, (
                f"Guard code ({GUARD_PATH.name}:{node.lineno}) contains forbidden workflow/step/review-kind literal {node.value!r}"
            )
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name not in {"review_kinds", "REVIEW_KINDS"}, (
                    f"Guard code ({GUARD_PATH.name}:{node.lineno}) must not import {alias.name!r}"
                )
        if isinstance(node, ast.Name):
            assert node.id not in {"review_kinds", "REVIEW_KINDS"}, (
                f"Guard code ({GUARD_PATH.name}:{node.lineno}) must not reference {node.id!r}"
            )
        if isinstance(node, ast.FunctionDef):
            assert "review_kind" not in node.name, (
                f"Guard code ({GUARD_PATH.name}:{node.lineno}) must not define {node.name!r}"
            )
            for arg in (*node.args.args, *node.args.kwonlyargs):
                assert "review_kind" not in arg.arg, (
                    f"Guard code ({GUARD_PATH.name}:{node.lineno}) must not take parameter {arg.arg!r}"
                )

"""What an agent is told: the pieces of repository state a prompt carries."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from ..repo.context import ProjectContextProjection, build_project_context
from ..repo.frozen import frozen_changes_text
from ..repo.git import GitError, changed_files, recent_commits, status_text
from ..domain.given import FIELD, TEMPLATE, AssembledPrompt, PromptPart, Source
from ..domain.judged_criteria import changes_text, criteria_changed
from ..domain.models import CompletionEvidence, Project, Run, Task
from ..domain.rests_on import pointers_text
from .document_changes import changes_by_document
from ..definitions.roles import RoleDefinition, render_prompt_parts, signal_format_doc
from ..store import ForemanStore
from .branch_sync import task_working_dir
from .evidence import EvidenceBuilder, branch_diff_content
from .limits import project_timeout_seconds, resolve_project_settings, time_limit_words
from .plan import PLAN_KIND, latest_plan, plan_text
from .verdict import REVIEW_VERDICT
from .report_words import record_text
from .task_writes import TaskWrites


def load_repo_instructions(repo_path: str) -> str:
    agents_path = Path(repo_path) / "AGENTS.md"
    if not agents_path.is_file():
        return ""
    return agents_path.read_text(encoding="utf-8")


#: A line of a CLAUDE.md that imports AGENTS.md (``@AGENTS.md``, ``@./AGENTS.md``).
_AGENTS_IMPORT = re.compile(r"(?m)(?<![\w@])@(?:\./)?AGENTS\.md\b")
_CLAUDE_FILES = ("CLAUDE.md", ".claude/CLAUDE.md")


def backend_loads_agents_md(repo_path: str, backend: str) -> bool:
    """Whether the agent program reads the repository's AGENTS.md by itself.

    Codex always does, and so does agy (checked live with agy 1.5.27 on
    2026-12-15). Claude Code reads CLAUDE.md, following its ``@`` imports,
    and falls back to AGENTS.md only when the repository has no CLAUDE.md. A
    CLAUDE.md that does not import AGENTS.md leaves it unread. Observed with
    Claude Code 2.1.331 (docs/ARCHITECTURE.md, Native runner boundary).
    """

    if backend in ("codex", "agy"):
        return True
    if backend != "claude_code":
        return False
    claude_files = [
        Path(repo_path) / name for name in _CLAUDE_FILES if (Path(repo_path) / name).is_file()
    ]
    if not claude_files:
        return True
    for path in claude_files:
        try:
            if _AGENTS_IMPORT.search(path.read_text(encoding="utf-8")):
                return True
        except (OSError, UnicodeDecodeError):
            continue
    return False


def repo_instructions_for_prompt(repo_path: str, backend: str) -> str:
    """AGENTS.md as the prompt carries it: once, never twice.

    The text itself when the backend would not load it; a one-line pointer
    when it does, so the prompt's own heading is not left empty.
    """

    instructions = load_repo_instructions(repo_path)
    if not instructions or not backend_loads_agents_md(repo_path, backend):
        return instructions
    return "AGENTS.md is loaded by the agent program itself; follow it."


_VENV_PATH = re.compile(r"(?<![\w./-])(?:(\./)(\.?venv)|(\.venv)|venv(?=/))(?![\w-])")


def detect_virtualenv(instructions: str) -> str | None:
    """The virtual environment path a repository's instructions name, if any.

    Recognises ``./venv``, ``./.venv``, ``.venv`` and ``venv/``; a bare word
    "venv" in prose is not a path. Returns the path as ``./venv`` or ``.venv``.
    """

    match = _VENV_PATH.search(instructions)
    if match is None:
        return None
    if match.group(3):
        return ".venv"
    if match.group(2):
        return f"./{match.group(2)}"
    return "./venv"


def environment_rules(instructions: str) -> str:
    """The Python rule for a prompt: empty when no virtual environment is named."""

    venv = detect_virtualenv(instructions)
    if venv is None:
        return ""
    return (
        f"- Never run `python`, `python3` or `pip` from the system, for anything, "
        f"including one-off scripts, edits and checks. Use `{venv}/bin/python` "
        f"and `{venv}/bin/pip`."
    )


def safe_git_status(repo_path: str | Path) -> str:
    try:
        return status_text(repo_path)
    except GitError:
        return ""


def safe_changed_files(
    repo_path: str,
    target_branch: str,
    branch_name: str | None,
) -> str:
    try:
        return changed_files(
            repo_path,
            target_branch=target_branch,
            branch_name=branch_name,
        )
    except GitError:
        return ""


def safe_recent_commits(repo_path: str, branch_name: str | None) -> str:
    try:
        return recent_commits(repo_path, branch_name=branch_name)
    except GitError:
        return ""


_COMPLETION_ANCHORS = ("{signal_format}", "{completion_marker}", "{record_format}", "{ask_format}")


def _with_plan_before_completion(template: str) -> str:
    """``template`` with ``{plan}`` placed before its signal, completion and record instructions (or last)."""

    found = [template.find(anchor) for anchor in _COMPLETION_ANCHORS if anchor in template]
    if not found:
        return f"{template.rstrip()}\n\n{{plan}}\n"
    at = template.rfind("\n", 0, min(found)) + 1
    # Keep a heading with the text under it, even across blank lines.
    lines = template[:at].splitlines(keepends=True)
    index = len(lines)
    while index and not lines[index - 1].strip():
        index -= 1
    if index and lines[index - 1].lstrip().startswith("#"):
        at = len("".join(lines[: index - 1]))
    return f"{template[:at]}{{plan}}\n\n{template[at:]}"


def builds_on_branch(role: RoleDefinition) -> bool:
    """Whether a role builds the work, as opposed to judging it.

    Keyed on what the role writes and returns, not on where it runs: a
    reviewer may run on the branch (``run_scope = "branch"``) and still only
    judge, so it is not told "Do not edit these files" as if it were the one
    making the checks pass (sprint 70 final review).
    """

    if role.run_scope != "branch" or role.write_scope == "none":
        return False
    record = role.completion.record
    if record is not None and record.kind == REVIEW_VERDICT:
        return False
    return not role.completion.output.extract_decision


class PromptBuilder:
    """Renders the prompt for one agent step from the task and its history."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        evidence: EvidenceBuilder,
        tasks: TaskWrites,
        build_evidence: Callable[[Task, Project], CompletionEvidence | None],
    ) -> None:
        self.store = store
        self.evidence = evidence
        self.tasks = tasks
        #: Called to build evidence for a reviewer's prompt. A callable, not
        #: ``evidence.build`` directly, so the engine's own entry point (and
        #: anything wrapped around it) is what runs.
        self.build_completion_evidence = build_evidence

    def latest_agent_run(self, task_id: str) -> Run | None:
        """Return the most recent completed agent (non-builtin) run for a task.

        Prompts that quote the "previous output" want the last thing an agent
        said, not the output of the test or merge built-in that ran after it.
        """

        candidates = [
            run
            for run in self.store.list_runs(task_id=task_id)
            if not run.role_id.startswith("_builtin:")
            and run.status == "completed"
            and run.outcome_detail
        ]
        return candidates[-1] if candidates else None

    def developer_report(self, task_id: str, previous_output: str) -> str:
        """What a reviewer is told of the developer's work.

        The developer's report as sections when its step returned one (the
        newest on the task); otherwise the step's free text, as before.
        """

        return self._developer_report(task_id, previous_output, None)[0]

    def _developer_report(
        self, task_id: str, previous_output: str, previous_run: Run | None
    ) -> tuple[str, Run | None]:
        """The developer's report (``developer_report``) and the run it is from."""

        for run in reversed(self.store.list_runs(task_id=task_id)):
            if run.status == "completed" and run.record:
                text = record_text(run.record)
                if text:
                    return text, run
        return previous_output, previous_run if previous_output else None

    def _changed_criteria(self, role: RoleDefinition, task: Task) -> tuple[str, tuple[Source, ...]]:
        """What changed in the criteria since the last approval of the role's kind of review, and its run.

        Empty when nothing did, when nothing was approved yet, or when the
        approval was recorded before a verdict named its criteria.
        """

        kind = role.completion.review_kind
        approvals = [
            fact
            for fact in self.store.facts(task.id, names=("review.verdict",))
            if fact.value.get("outcome") == "approve" and (fact.value.get("review_kind") or "code") == kind
        ]
        if not approvals or not criteria_changed(approvals[-1].value, task.acceptance_criteria):
            return "", ()
        approval = approvals[-1]
        changes = changes_text(approval.value, task.acceptance_criteria)
        fence = "```"
        while fence in changes:
            fence += "`"
        at = f" at commit {approval.subject.commit[:7]}" if approval.subject.commit else ""
        text = (
            "## The acceptance criteria changed after the last approval\n\n"
            f"A {kind} review approved this task{at}, and a person changed the acceptance criteria after "
            "that review had started, so the approval does not count for them. Judge the branch against "
            "all the criteria as they are now, also where the code has not changed since. "
            "`-` is a line of the criteria approved then, `+` a line of the criteria now:\n\n"
            f"{fence}\n{changes}\n{fence}"
        )
        return text, (Source("run", approval.run_id),) if approval.run_id else ()

    def build(
        self,
        role: RoleDefinition,
        project: Project,
        task: Task,
        carried_output: str | None,
        *,
        context_projection: ProjectContextProjection | None = None,
        freezes: bool = False,
    ) -> str:
        """The prompt of one agent step; ``freezes`` is whether the step sets ``freeze``."""

        return self.assemble(
            role,
            project,
            task,
            carried_output,
            context_projection=context_projection,
            freezes=freezes,
        ).text

    def assemble(
        self,
        role: RoleDefinition,
        project: Project,
        task: Task,
        carried_output: str | None,
        *,
        context_projection: ProjectContextProjection | None = None,
        freezes: bool = False,
    ) -> AssembledPrompt:
        """The prompt of one agent step and its named parts, in order (ADR-0053 decision 3).

        ``build`` is its text. A part that comes from a record names it: the
        role, the documents the task rests on (each at its commit), the run
        whose words it carries, the plan's run.
        """

        latest_run = self.latest_agent_run(task.id)
        previous_output = latest_run.outcome_detail if latest_run else ""
        developer_report, report_run = self._developer_report(task.id, previous_output, latest_run)
        if context_projection is None:
            context_projection = build_project_context(
                self.store,
                project,
                current_task=task,
                carried_output=carried_output,
            )
        # A reviewer is shown the evidence as it is now, never a copy saved
        # earlier: tests can run again on the same commit, and a copy kept
        # because the branch head had not moved said "tests ran on" the
        # commit before (FOR-52, 2026-11-24). Building it is a few git reads.
        evidence = None
        if role.completion.output.extract_decision:
            evidence = self.build_completion_evidence(task, project)
            task.completion_evidence = evidence
            self.tasks.save(task)
        # The virtualenv rule comes from the file itself, pasted or not.
        repo_instructions = load_repo_instructions(project.repo_path)
        context = {
            "task_title": task.title,
            "task_description": task.description or "",
            "task_type": task.task_type,
            "acceptance_criteria": task.acceptance_criteria or "",
            "branch_name": task.branch_name or "",
            "sprint_context": context_projection.context_markdown,
            "project_status": context_projection.status_markdown,
            "repo_instructions": repo_instructions_for_prompt(
                project.repo_path, role.agent.backend
            ),
            "environment_rules": environment_rules(repo_instructions),
            "test_command": resolve_project_settings(project).test_command.strip()
            or "(the project sets none)",
            "time_limit": time_limit_words(
                project_timeout_seconds(project, role_timeout_minutes=role.completion.timeout_minutes)
            ),
            "spec_path": project.spec_path or "",
            "previous_feedback": carried_output or "",
            # A reviewer's {previous_output} is the developer's report (the
            # record, not only the words outside it); any other role keeps the
            # last agent run's words, as before (FOR-76).
            "previous_output": (
                developer_report if role.completion.output.extract_decision else previous_output
            ),
            "developer_report": developer_report,
            # Status describes the tree the agent works in; diffs and log come
            # from refs, which every worktree shares.
            "git_status": safe_git_status(task_working_dir(project, task)),
            "changed_files": safe_changed_files(
                project.repo_path,
                project.default_branch,
                task.branch_name,
            ),
            "recent_commits": safe_recent_commits(project.repo_path, task.branch_name),
            "completion_evidence": (
                str(evidence)
                if role.completion.output.extract_decision
                and task.branch_name
                and evidence is not None
                else ""
            ),
            # Curated diff payload, only for decision roles so they can review
            # the change without exploring the repo. Other roles get "".
            "completion_diff": (
                branch_diff_content(
                    project.repo_path,
                    project.default_branch,
                    task.branch_name,
                    max_chars=resolve_project_settings(project).review_diff_max_chars,
                )
                if role.completion.output.extract_decision and task.branch_name
                else ""
            ),
        }
        if evidence is not None:
            context.update({
                "completion_proof_status": evidence.proof_status,
                "completion_tests_status": evidence.tests_status,
                "completion_review_outcome": evidence.review_outcome,
                "completion_criteria_count": evidence.criteria_count,
                "completion_criteria_addressed": evidence.criteria_addressed,
                "completion_criteria_partially_addressed": evidence.criteria_partially_addressed,
                "completion_changed_files": evidence.changed_files,
                "completion_branch_diff_stat": evidence.branch_diff_stat,
                "completion_builtin_test_passed": evidence.builtin_test_passed,
                "completion_builtin_test_result": evidence.builtin_test_result,
                "completion_builtin_test_detail": evidence.builtin_test_detail,
            })
        if resolve_project_settings(project).notes:
            # Where the project has notes on, a role that may write one is
            # told how and what a note is for, in its signals' part; off,
            # the part is what it always was (ADR-0053 decision 7).
            context["signal_format"] = signal_format_doc(role.signals, notes=True)
        documents = pointers_text(task.rests_on, changes_by_document(self.store, task) if task.rests_on else None)
        context["task_documents"] = documents
        # The planner's plan (the checks and the expected files) for the roles
        # that build on it; never the planner's reasoning, and never to the
        # planner itself.
        record = role.completion.record
        plan = ""
        found = None
        if record is None or record.kind != PLAN_KIND:
            found = latest_plan(
                self.store.list_runs(task_id=task.id), self.store.list_events(task_id=task.id)
            )
            # The one who builds is told not to edit the frozen files; the
            # one who judges the work is told which they are.
            plan = (
                plan_text(
                    found[1],
                    task.frozen.files,
                    reader="developer" if builds_on_branch(role) else "reviewer",
                )
                if found
                else ""
            )
        context["plan"] = plan
        # What changed in the files this task froze since, for a step that freezes:
        # it is the one to judge those changes (ADR-0041 section 3). Another role
        # is told only which files are frozen (the plan's list), never the diff.
        frozen_changes = (
            frozen_changes_text(project.repo_path, task, project.default_branch)
            if task.frozen and freezes
            else ""
        )
        context["frozen_changes"] = frozen_changes
        if plan and "{plan}" not in role.prompt_template:
            # A project's own copy of a role gets it too, before the
            # instructions for finishing, which are what the agent reads last.
            role = replace(role, prompt_template=_with_plan_before_completion(role.prompt_template))
        rendered, named = render_prompt_parts(role, context)
        # The records each part came from, where it came from one.
        sources: dict[str, tuple[Source, ...]] = {
            "template": (Source("role", role.id),),
            "task_documents": tuple(
                Source("document", f"{ref.label()}@{ref.commit}" if ref.commit else ref.label())
                for ref in task.rests_on
            ),
            "previous_feedback": _runs_carried(self.store.list_runs(task_id=task.id), carried_output),
            "developer_report": (Source("run", report_run.id),) if report_run and developer_report else (),
            "previous_output": (
                (Source("run", report_run.id),) if report_run and developer_report else ()
            )
            if role.completion.output.extract_decision
            else ((Source("run", latest_run.id),) if latest_run and previous_output else ()),
            "plan": (Source("run", found[0].id),) if plan and found else (),
        }
        prompt = AssembledPrompt.of(
            PromptPart(name, text, sources.get(name, ()), TEMPLATE if number == 0 else FIELD)
            for number, (name, text) in enumerate(named)
        )
        # The parts make the text the template rendered, by the one function
        # every prompt is built by (``domain/given.compose``).
        prompt.accounts_for(rendered)
        if frozen_changes and "{frozen_changes}" not in role.prompt_template:
            # A project's own copy of the role gets it too.
            prompt = prompt.section("frozen_changes", frozen_changes)
        if role.completion.output.extract_decision:
            # What a person changed in the criteria since they were approved.
            changed, approval = self._changed_criteria(role, task)
            prompt = prompt.section("criteria_changed", changed, approval)
        if documents and "{task_documents}" not in role.prompt_template:
            # Every role is given them, a project's own template included.
            prompt = prompt.section("task_documents", documents, sources["task_documents"])
        return prompt


def _runs_carried(runs: list[Run], carried_output: str | None) -> tuple[Source, ...]:
    """The run whose words the feedback carried to a step holds: the newest whose result is in it.

    The feedback is the result of the step before (``carry_output``), with,
    for a step run again, why its last attempt ended; the newest run whose
    words it holds is the one it was carried from.
    """

    carried = (carried_output or "").strip()
    if not carried:
        return ()
    for run in reversed(runs):
        detail = (run.outcome_detail or "").strip()
        if detail and detail in carried:
            return (Source("run", run.id),)
    return ()

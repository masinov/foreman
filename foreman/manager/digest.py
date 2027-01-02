"""Compact attention digests for engine → manager supervision turns.

When the engine needs a human/manager decision (a task blocked, evidence
failed, a loop limit hit, a sprint resolved), it emits an
``engine.attention_needed`` event. The dashboard can then run one supervision
turn through the persisted meta session; ``build_attention_digest`` produces the
compact, fixed-format prompt body for that turn.
"""

from __future__ import annotations

from typing import Any

# Human-readable description per trigger id.
_TRIGGER_LABELS: dict[str, str] = {
    "dependency_cancelled": "A task this one depends on was cancelled; it needs re-planning before it can run.",
    "task_blocked": "A task was blocked and needs a decision.",
    "evidence_failed": "Completion evidence failed the proof gate.",
    "loop_limit": "A task hit the workflow step-visit loop limit.",
    "models_exhausted": "A step failed on the last of its role's models and a person decides what next.",
    "new_code_refused": "Foreman's own code changed and its engine cannot start with it; it goes on with the old code.",
    "definitions_unusable": "A stored role or workflow cannot be used, so nothing runs for the project until it is corrected.",
    "day_limit": "The project spent what it may in a day; no new step starts until tomorrow or until a person raises the limit.",
    "ci_failed": "CI failed on a commit of the default branch; it waits until CI passes or a person puts it aside.",
    "ci_unread": "CI of the default branch could not be read for an hour, so whether it passes is not known.",
    "sprint_resolved": "Every task of the sprint is finished and the next move is a user's.",
}


def _truncate(text: str | None, width: int) -> str:
    value = (text or "").strip()
    if len(value) <= width:
        return value
    return value[: max(0, width - 1)].rstrip() + "…"


def build_attention_digest(
    store: Any,
    project: Any,
    *,
    trigger: str,
    task_id: str | None,
) -> str:
    """Return a compact (~≤800 token) supervision digest for one trigger.

    The digest names the trigger, summarizes the affected task (status, step,
    visits, blocked reason, evidence verdict + failure reasons, last run outcome
    detail), and lists the manager's allowed responses.
    """

    lines: list[str] = [
        "## ATTENTION NEEDED",
        _TRIGGER_LABELS.get(trigger, f"Engine raised: {trigger}."),
        f"Trigger: {trigger}",
        f"Project: {project.name} ({project.id}) | autonomy={project.autonomy_level}",
    ]

    task = store.get_task(task_id) if task_id else None
    if task is not None:
        visits = ", ".join(
            f"{step}={n}" for step, n in sorted((task.step_visit_counts or {}).items())
        ) or "none"
        lines += [
            "",
            "### Affected task",
            f"id: {task.id}",
            f"title: {_truncate(task.title, 100)}",
            f"status: {task.status} | type: {task.task_type}",
            f"current step: {task.workflow_current_step or '-'}",
            f"step visits: {visits}",
        ]
        if task.blocked_reason:
            lines.append(f"blocked reason: {_truncate(task.blocked_reason, 200)}")

        evidence = task.completion_evidence
        if evidence is not None:
            lines.append(
                f"evidence: proof={evidence.proof_status} | tests={evidence.tests_status} "
                f"| review={evidence.review_outcome or 'none'}"
            )
            if evidence.failure_reasons:
                lines.append("evidence failure reasons:")
                for reason in evidence.failure_reasons:
                    lines.append(f"  - {_truncate(reason, 160)}")

        runs = store.list_runs(task_id=task.id)
        if runs:
            last = runs[-1]
            lines.append(
                f"last run: {last.role_id} / {last.workflow_step} -> "
                f"{last.outcome or last.status}"
            )
            if last.outcome_detail:
                lines.append(f"last run detail: {_truncate(last.outcome_detail, 400)}")
    elif task_id:
        lines += ["", f"### Affected task\nid: {task_id} (not found)"]

    directed = getattr(project, "autonomy_level", "supervised") == "directed"
    lines += ["", "### Your allowed responses"]
    if directed:
        lines += [
            "This project is in DIRECTED mode: you may NOT run state-mutating",
            "`foreman` commands. Recommend a course of action in prose; the human",
            "will execute it, or confirm it if you propose it.",
        ]
    lines += [
        "You change nothing yourself; a user confirms every change (ADR-0022).",
        "- inspect: foreman board / task show (with the question an agent asked) / history /",
        "  cost / sprint list / backlog list / finding list",
        f"- propose: foreman proposal create {project.id} --json - (the operations in",
        "  your operating contract: plan, file, accept, block, unblock, cancel,",
        "  send back with guidance, approve a gate, answer an agent's question, accept or",
        "  decline findings, and the rest)",
        "Every other state-changing command is refused in this session.",
    ]

    return "\n".join(lines)

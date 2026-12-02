"""Reading the escape log (ADR-0045 section 5), for the API and the CLI alike.

Whether a finding is an escape, and when it is closed, are the pure rules of
``foreman.domain.escapes``; this module reads their facts from the store and
shapes what every surface shows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..domain.escapes import (
    CANNOT_TELL,
    CHECK_PERSON,
    CHECK_VERIFIED,
    ESCAPE,
    MISSED_BY_WORDS,
    WAITS_FOR_CHECK,
    WAITS_FOR_FIX,
    EscapeFacts,
    EscapeRow,
    check_recorded,
    counts_as_escape,
    escape_numbers,
    escape_progress,
    escape_status,
    log_order,
)
from ..domain.findings import Finding
from ..domain.findings import REVIEW_VERDICT_KIND
from ..domain.models import Project
from ..store import ForemanStore

#: How a person is told what an open escape waits for.
WAITING_WORDS: dict[str, str] = {
    WAITS_FOR_FIX: "the fix",
    WAITS_FOR_CHECK: "the check",
}


def check_words(finding: Finding) -> str | None:
    """How the check was recorded, written so a person's word is never taken for a verified one."""

    if finding.check_kind == CHECK_VERIFIED:
        commit = f" (merge {finding.check_commit[:10]})" if finding.check_commit else ""
        return (
            f"verified: {finding.check_path} was added or modified by {finding.check_task_key}"
            f"{commit} and is on the default branch"
        )
    if finding.check_kind == CHECK_PERSON:
        by = f" ({finding.check_added_by})" if finding.check_added_by else ""
        return f"a person's word{by}, not verified: {finding.check_note}"
    return None


def escape_block(
    finding: Finding, state: str, facts: EscapeFacts | None
) -> dict[str, Any]:
    """What a finding shows of the escape log: what a person said, and what is worked out."""

    status = escape_status(finding, facts or EscapeFacts())
    progress = escape_progress(finding, state)
    named = bool(finding.introduced_by)
    counted = counts_as_escape(finding, state)
    is_escape = named and status.is_escape and counted
    return {
        "introduced_by": finding.introduced_by,
        "missed_by": finding.missed_by,
        "missed_by_words": MISSED_BY_WORDS.get(finding.missed_by or ""),
        "missing_check": finding.missing_check,
        "built_by_role": finding.introduced_built_by,
        "reviewed_by_role": finding.introduced_reviewed_by,
        # ``kind``: escape, not_escape or cannot_tell; ``counted`` is False
        # for a declined finding or a duplicate, which are never counted.
        "kind": status.kind if named else None,
        "is_escape": is_escape,
        "counted": counted,
        "reason": status.reason if named else None,
        "closed": progress.closed if is_escape else None,
        "waits_for": list(progress.waits_for) if is_escape and not progress.closed else [],
        "check": (
            {
                "kind": finding.check_kind,
                "path": finding.check_path,
                "task_key": finding.check_task_key,
                "commit": finding.check_commit,
                "note": finding.check_note,
                "by": finding.check_added_by,
                "at": finding.check_added_at,
                "words": check_words(finding),
            }
            if check_recorded(finding)
            else None
        ),
    }


def escape_rows(store: ForemanStore, project_id: str) -> list[EscapeRow]:
    """Every finding of the project that names an introducing task, with its facts worked out."""

    findings = store.list_escape_findings(project_id)
    if not findings:
        return []
    states = store.finding_states(findings)
    facts = store.escape_facts(findings)
    return [
        EscapeRow(
            finding=finding,
            state=states[finding.id],
            status=escape_status(finding, facts[finding.id]),
            progress=escape_progress(finding, states[finding.id]),
        )
        for finding in findings
    ]


def _row_payload(row: EscapeRow) -> dict[str, Any]:
    finding = row.finding
    return {
        "finding_key": finding.finding_key,
        "title": finding.title,
        "severity": finding.severity,
        "state": row.state,
        "decision": finding.decision,
        "task_key": finding.task_key,
        "created_at": finding.created_at,
        "introduced_by": finding.introduced_by,
        "missed_by": finding.missed_by,
        "missing_check": finding.missing_check,
        "kind": row.status.kind,
        "reason": row.status.reason,
        "closed": row.progress.closed,
        "waits_for": list(row.progress.waits_for),
        "waits_for_words": " and ".join(WAITING_WORDS[w] for w in row.progress.waits_for),
        "check": check_words(finding),
    }


def read_escapes(store: ForemanStore, project: Project) -> dict[str, Any]:
    """A project's escape log: open escapes first, with what each still waits for.

    ``escapes`` are the findings that are escapes, ``undetermined`` those
    that cannot be told yet (their task's review collecting waits or failed),
    ``not_escapes`` those that name a task but are not escapes, each with
    why. Declined findings and duplicates are left out of all three.
    """

    rows = [
        row for row in escape_rows(store, project.id) if counts_as_escape(row.finding, row.state)
    ]
    escapes = log_order(row for row in rows if row.status.kind == ESCAPE)
    return {
        "project_id": project.id,
        "escapes": [_row_payload(row) for row in escapes],
        "undetermined": [_row_payload(row) for row in rows if row.status.kind == CANNOT_TELL],
        "not_escapes": [
            _row_payload(row) for row in rows if row.status.kind not in (ESCAPE, CANNOT_TELL)
        ],
        "open": sum(1 for row in escapes if not row.progress.closed),
        "closed": sum(1 for row in escapes if row.progress.closed),
    }


def escape_outcome_numbers(
    store: ForemanStore,
    project: Project,
    *,
    merged_tasks: int,
    task_keys: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The numbers of section 5 for a project, or for the tasks ``task_keys`` (a sprint's)."""

    rows = escape_rows(store, project.id)
    if task_keys is not None:
        wanted = set(task_keys)
        rows = [row for row in rows if row.finding.introduced_by in wanted]
    deleted_merged = (
        store.count_merged_tasks(project.id, deleted_only=True) if task_keys is None else 0
    )
    tasks_with_escape = len(
        {
            row.finding.introduced_by
            for row in rows
            if counts_as_escape(row.finding, row.state)
            and row.status.is_escape
            and row.finding.introduced_by
        }
    )
    return escape_numbers(
        rows, merged_tasks=max(merged_tasks + deleted_merged, tasks_with_escape)
    )


def review_findings_of_task(
    store: ForemanStore, project_id: str, task_key: str
) -> dict[str, Any]:
    """Every finding of every review of a task, at every severity, whatever each decided.

    A person who says a task let a defect through reads these to see whether
    one of its reviews already caught it, in a deny or a steer too, which
    Foreman does not collect. Wording differs, so Foreman does not decide by
    matching: the person does. A deleted task's runs went with it; if a live
    task's reviews were pruned by retention, ``reviews_pruned`` says so.
    """

    task = store.task_by_key(project_id, task_key)
    if task is None:
        return {"task_key": task_key, "task_exists": False, "reviews_pruned": False, "reviews": []}
    reviews: list[dict[str, Any]] = []
    for run in store.list_runs(task_id=task.id):
        record = run.record if isinstance(run.record, Mapping) else None
        if record is None or record.get("kind") != REVIEW_VERDICT_KIND or run.status != "completed":
            continue
        fields = record.get("fields")
        entries = fields.get("findings") if isinstance(fields, Mapping) else None
        findings: list[dict[str, Any]] = []
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, Mapping):
                text = entry.get("finding")
                findings.append(
                    {
                        "severity": str(entry.get("severity") or "").strip().upper() or None,
                        "finding": (text if isinstance(text, str) else str(text or ""))[:20_000],
                    }
                )
        reviews.append(
            {
                "run_id": run.id,
                "step": run.workflow_step,
                "role": run.role_id,
                "decision": run.outcome,
                "refused": bool(run.verdict_refused),
                "created_at": run.created_at,
                "findings": findings,
            }
        )
    pruned = store.task_reviews_pruned(task.id)
    if not pruned and not reviews:
        collection = store.review_collection(project_id, task_key)
        if collection is not None and (collection.reported > 0 or collection.sighted > 0):
            pruned = True
    return {
        "task_key": task_key,
        "task_exists": True,
        "reviews_pruned": pruned,
        "reviews": reviews,
    }

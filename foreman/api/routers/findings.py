"""Findings (ADR-0045): what is found wrong, its worked-out state, and a person's decisions.

The routes sit under the project, like the backlog's, and open with the
dashboard's credential like every route but intake: a project API token is
refused by the access check (ADR-0013, ADR-0017). Only a person may decide;
the mutation layer refuses anyone else whatever the route.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ...services.findings import FINDINGS_PAGE_LIMIT
from ..context import MAX_PAGE_LIMIT, ApiContext, split_values
from ..schemas import (
    FindingAccept,
    FindingCollect,
    FindingDecline,
    FindingCheck,
    FindingDuplicate,
    FindingEscape,
    FindingReport,
    FindingSeverity,
    RequestedBy,
    body_as,
)


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/projects/{project_id}/findings")
    def list_findings(
        project_id: str,
        state: list[str] = Query(default=[]),
        severity: list[str] = Query(default=[]),
        only_escapes: bool = Query(default=False),
        q: str | None = None,
        limit: int = Query(default=FINDINGS_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
        brief: bool = Query(default=False),
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.list_findings(
                project_id,
                states=split_values(state),
                severities=split_values(severity),
                only_escapes=only_escapes,
                query=q,
                limit=limit,
                offset=offset,
                brief=brief,
            )
        )

    @router.post("/projects/{project_id}/findings", status_code=201)
    def report_finding(
        project_id: str, body: FindingReport = Depends(body_as(FindingReport))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.report_finding(
                project_id,
                title=body.title,
                severity=body.severity,
                detail=body.detail,
                evidence=body.evidence,
                path=body.path,
                found_task=body.task,
                found_run_id=body.run_id,
                found_commit=body.commit,
                requested_by=body.requested_by,
                introduced_by=body.introduced_by,
                missed_by=body.missed_by,
                missing_check=body.missing_check,
            )
        )

    @router.get("/projects/{project_id}/findings/escapes")
    def list_escapes(project_id: str) -> dict[str, Any]:
        """The escape log: open escapes first, with what each still waits for."""

        return with_api(lambda api: api.findings.escapes(project_id))

    @router.get("/projects/{project_id}/findings/reviews/{task}")
    def reviews_of_task(project_id: str, task: str) -> dict[str, Any]:
        """Every finding of every review of a task, at every severity."""

        return with_api(lambda api: api.findings.task_reviews(project_id, task))

    @router.post("/projects/{project_id}/findings/accept")
    def accept_findings(
        project_id: str, body: FindingAccept = Depends(body_as(FindingAccept))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.accept_findings(
                project_id,
                findings=body.findings,
                title=body.title,
                labels=body.labels,
                requested_by=body.requested_by,
            )
        )

    @router.post("/projects/{project_id}/findings/collect")
    def collect_review_findings(
        project_id: str, body: FindingCollect = Depends(body_as(FindingCollect))
    ) -> dict[str, Any]:
        """Retry collecting a merged task's review findings: a person only, never twice."""

        return with_api(
            lambda api: api.findings.collect_review_findings(
                project_id, task=body.task, requested_by=body.requested_by
            )
        )

    @router.get("/projects/{project_id}/findings/{finding}")
    def get_finding(project_id: str, finding: str) -> dict[str, Any]:
        return with_api(lambda api: api.findings.get_finding(project_id, finding))

    @router.post("/projects/{project_id}/findings/{finding}/decline")
    def decline_finding(
        project_id: str, finding: str, body: FindingDecline = Depends(body_as(FindingDecline))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.decline_finding(
                project_id, finding, reason=body.reason, requested_by=body.requested_by
            )
        )

    @router.post("/projects/{project_id}/findings/{finding}/escape")
    def set_escape(
        project_id: str, finding: str, body: FindingEscape = Depends(body_as(FindingEscape))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.set_escape(
                project_id,
                finding,
                introduced_by=body.introduced_by,
                missed_by=body.missed_by,
                missing_check=body.missing_check,
                clear=body.clear,
                requested_by=body.requested_by,
            )
        )

    @router.post("/projects/{project_id}/findings/{finding}/check")
    def record_check(
        project_id: str, finding: str, body: FindingCheck = Depends(body_as(FindingCheck))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.record_check_added(
                project_id,
                finding,
                path=body.path,
                task=body.task,
                note=body.note,
                requested_by=body.requested_by,
            )
        )

    @router.post("/projects/{project_id}/findings/{finding}/check/clear")
    def clear_check(
        project_id: str, finding: str, body: RequestedBy = Depends(body_as(RequestedBy))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.clear_check_added(
                project_id, finding, requested_by=body.requested_by
            )
        )

    @router.post("/projects/{project_id}/findings/{finding}/duplicate")
    def mark_duplicate(
        project_id: str,
        finding: str,
        body: FindingDuplicate = Depends(body_as(FindingDuplicate)),
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.mark_duplicate(
                project_id, finding, of=body.of, requested_by=body.requested_by
            )
        )

    @router.post("/projects/{project_id}/findings/{finding}/severity")
    def correct_severity(
        project_id: str,
        finding: str,
        body: FindingSeverity = Depends(body_as(FindingSeverity)),
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.correct_severity(
                project_id, finding, severity=body.severity, requested_by=body.requested_by
            )
        )

    @router.post("/projects/{project_id}/findings/{finding}/undo")
    def undo_decision(
        project_id: str, finding: str, body: RequestedBy = Depends(body_as(RequestedBy))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.findings.undo_decision(
                project_id, finding, requested_by=body.requested_by
            )
        )

    return router

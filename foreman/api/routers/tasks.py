"""Tasks and the decisions a person takes on them."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ..schemas import DocumentRestamp, FrozenAcceptance, GuidanceNote, MergeCorrection, MergeWaiver, RequestedBy, TaskAnswer, TaskApproval, TaskBlock, TaskBlockScope, TaskComplete, TaskDenial, TaskMove, TaskOrderMove, TaskResponsible, TaskUnblock, body_as
from ...services.task_reads import TaskReads
from ...services.task_models import FileDiff, RunOutput, TaskDocument, TaskDocumentChange, TaskChanges, TaskChecks, TaskRuns
from ..context import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    ApiContext,
    read_json_body,
)


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/tasks/{task_id}")
    def get_task(task_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.get_task(task_id))

    @router.get("/tasks/{task_id}/timeline")
    def get_task_timeline(task_id: str) -> dict[str, Any]:
        """A task's visits, moves and facts, as `foreman task timeline --json` prints them (ADR-0053)."""

        return with_api(lambda api: api.reports.timeline(task_id))

    @router.get("/tasks/{task_id}/workflow")
    def get_task_workflow(task_id: str) -> dict[str, Any]:
        """The workflow a task runs through, at the version it started with (ADR-0053)."""

        return with_api(lambda api: api.definitions.get_task_workflow(task_id))

    @router.delete("/tasks/{task_id}")
    def delete_task(task_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.delete_task(task_id))

    @router.patch("/tasks/{task_id}")
    def update_task(task_id: str, data: dict[str, Any] = Depends(read_json_body)) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.update_task_fields(task_id, updates=data))

    @router.post("/tasks/{task_id}/block")
    def block_task(task_id: str, body: TaskBlock = Depends(body_as(TaskBlock))) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.block_task(
                task_id, reason=body.reason, requested_by=body.requested_by
            )
        )

    @router.post("/tasks/{task_id}/unblock")
    def unblock_task(
        task_id: str, body: TaskUnblock = Depends(body_as(TaskUnblock))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.unblock_task(
                task_id,
                note=body.note,
                reset_visits=body.reset_visits,
                requested_by=body.requested_by,
            )
        )

    @router.post("/tasks/{task_id}/order")
    def reorder_task(task_id: str, body: TaskOrderMove = Depends(body_as(TaskOrderMove))) -> dict[str, Any]:
        """Move a task not started one place up or down among its sprint's."""

        return with_api(lambda api: api.tasks.reorder_task(task_id, direction=body.direction))

    @router.post("/tasks/{task_id}/move")
    def move_task(task_id: str, body: TaskMove = Depends(body_as(TaskMove))) -> dict[str, Any]:
        """Move a task to a step of its workflow, with a reason: a person's override (ADR-0053)."""

        return with_api(
            lambda api: api.tasks.move_task(
                task_id,
                to_step=body.to_step,
                reason=body.reason,
                pass_over=body.pass_over,
                requested_by=body.requested_by,
            )
        )

    @router.post("/tasks/{task_id}/block-scope")
    def set_block_scope(
        task_id: str, body: TaskBlockScope = Depends(body_as(TaskBlockScope))
    ) -> dict[str, Any]:
        """Widen a task's block to the project, or narrow it to the task."""

        return with_api(
            lambda api: api.tasks.set_block_scope(
                task_id, scope=body.scope, requested_by=body.requested_by
            )
        )

    @router.get("/tasks/{task_id}/frozen")
    def get_touched_frozen(task_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.touched_frozen(task_id))

    @router.post("/tasks/{task_id}/accept-frozen")
    def accept_frozen(
        task_id: str, body: FrozenAcceptance = Depends(body_as(FrozenAcceptance))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.accept_frozen(
                task_id,
                paths=body.paths or None,
                expected_head=body.expected_head,
                requested_by=body.requested_by,
            )
        )

    @router.post("/tasks/{task_id}/complete")
    def complete_task(
        task_id: str, body: TaskComplete = Depends(body_as(TaskComplete))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.complete_task(
                task_id, reason=body.reason, merged=body.merged, requested_by=body.requested_by
            )
        )

    @router.post("/tasks/{task_id}/correct-merge")
    def correct_merge(
        task_id: str, body: MergeCorrection = Depends(body_as(MergeCorrection))
    ) -> dict[str, Any]:
        """Correct which commit is recorded as a merged task's merge, with a reason."""

        return with_api(
            lambda api: api.tasks.correct_merge(
                task_id, merged=body.merged, reason=body.reason, requested_by=body.requested_by
            )
        )

    @router.post("/tasks/{task_id}/waivers")
    def waive_merge(
        task_id: str, body: MergeWaiver = Depends(body_as(MergeWaiver))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.waive_merge(
                task_id,
                waiver_type=body.waiver_type,
                reason=body.reason,
                approved_by=body.approved_by,
            )
        )

    @router.post("/waivers/{waiver_id}/revoke")
    def revoke_waiver(waiver_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.revoke_waiver(waiver_id))

    @router.post("/tasks/{task_id}/reopen")
    def reopen_task(
        task_id: str, body: RequestedBy = Depends(body_as(RequestedBy))
    ) -> dict[str, Any]:
        requested_by = body.requested_by or None
        return with_api(lambda api: api.tasks.reopen_task(task_id, requested_by=requested_by))

    @router.post("/tasks/{task_id}/accept")
    def accept_task(task_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.accept_task(task_id))

    @router.post("/tasks/{task_id}/cancel")
    def cancel_task(task_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.cancel_task(task_id))

    @router.post("/tasks/{task_id}/approve")
    def approve_task(
        task_id: str, body: TaskApproval = Depends(body_as(TaskApproval))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.approve_task(task_id, note=body.note, version=body.version)
        )

    @router.post("/tasks/{task_id}/answer")
    def answer_task(
        task_id: str, body: TaskAnswer = Depends(body_as(TaskAnswer))
    ) -> dict[str, Any]:
        """Answer the question an agent asked, by option, in words, or both."""

        return with_api(
            lambda api: api.tasks.answer_question(
                task_id,
                option=body.option,
                text=body.text,
                requested_by=body.requested_by,
                keep_note=body.keep_note,
                note_text=body.note_text,
                note_until=body.note_until,
                note_for=body.note_for,
                note_for_all=body.note_for_all,
            )
        )

    @router.post("/tasks/{task_id}/deny")
    def deny_task(
        task_id: str, body: TaskDenial = Depends(body_as(TaskDenial))
    ) -> dict[str, Any]:
        return with_api(lambda api: api.tasks.deny_task(task_id, note=body.note))

    @router.post("/tasks/{task_id}/messages")
    def create_human_message(
        task_id: str, body: GuidanceNote = Depends(body_as(GuidanceNote))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.create_human_message(task_id, text=body.text)
        )

    @router.put("/tasks/{task_id}/responsible")
    def set_task_responsible(
        task_id: str, body: TaskResponsible = Depends(body_as(TaskResponsible))
    ) -> dict[str, Any]:
        """Name the task's responsible person, or nobody: the project's owners."""

        return with_api(
            lambda api: api.tasks.set_responsible(task_id, responsible=body.responsible)
        )

    @router.post("/tasks/{task_id}/steer")
    def steer_task(
        task_id: str, body: GuidanceNote = Depends(body_as(GuidanceNote))
    ) -> dict[str, Any]:
        """Record guidance and interrupt the running agent step so it reads it now."""

        return with_api(lambda api: api.engine.steer_task(task_id, text=body.text))

    @router.get("/tasks/{task_id}/changes", response_model=TaskChanges)
    def get_task_changes(task_id: str) -> TaskChanges:
        return ctx.with_store(lambda store: TaskReads(store).get_changes(task_id))

    @router.get("/tasks/{task_id}/changes/diff", response_model=FileDiff)
    def get_task_file_diff(task_id: str, path: str = Query(min_length=1)) -> FileDiff:
        return ctx.with_store(lambda store: TaskReads(store).get_file_diff(task_id, path))

    @router.get("/tasks/{task_id}/documents", response_model=TaskDocument)
    def get_task_document(
        task_id: str, path: str = Query(min_length=1), heading: str | None = Query(default=None)
    ) -> TaskDocument:
        return ctx.with_store(lambda store: TaskReads(store).get_document(task_id, path, heading))

    @router.get("/tasks/{task_id}/documents/diff", response_model=TaskDocumentChange)
    def get_task_document_change(
        task_id: str, path: str = Query(min_length=1), heading: str | None = Query(default=None)
    ) -> TaskDocumentChange:
        return ctx.with_store(lambda store: TaskReads(store).get_document_change(task_id, path, heading))

    @router.post("/tasks/{task_id}/documents/restamp")
    def restamp_task_document(
        task_id: str, body: DocumentRestamp = Depends(body_as(DocumentRestamp))
    ) -> dict[str, Any]:
        """Mark one document the task rests on as read at the default branch's commit now."""

        return with_api(
            lambda api: api.tasks.restamp_document(task_id, path=body.path, heading=body.heading)
        )

    @router.get("/tasks/{task_id}/checks", response_model=TaskChecks)
    def get_task_checks(task_id: str) -> TaskChecks:
        return ctx.with_store(lambda store: TaskReads(store).get_checks(task_id))

    @router.get("/tasks/{task_id}/runs", response_model=TaskRuns)
    def list_task_runs(
        task_id: str,
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> TaskRuns:
        return ctx.with_store(
            lambda store: TaskReads(store).list_runs(task_id, limit=limit, offset=offset)
        )

    @router.get("/runs/{run_id}/output", response_model=RunOutput)
    def get_run_output(run_id: str, raw: bool = Query(default=False)) -> RunOutput:
        return ctx.with_store(lambda store: TaskReads(store).get_run_output(run_id, raw=raw))

    return router

"""An agent's step: running the role and reading what its run says.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from ...definitions.roles import PromptRenderError, RoleDefinition, role_digest
from ...definitions.workflows import WorkflowStep
from ...domain.guidance import (
    GUIDANCE_DELIVERED_EVENT,
    guidance_notes,
    guidance_context_section,
    guidance_section,
    pending_guidance,
)
from ...domain.given import AssembledPrompt, GivenFile, PromptPart, Source, UnaccountedText
from ...domain.judged_criteria import judged_criteria
from ...domain.models import Project, Run, Task
from ...definitions.question import ANSWER_ROLE, answer_message, earlier_answers_section
from ...domain.outcomes import (
    ASK,
    ERROR,
    normalize_agent_outcome,
    normalize_reviewer_decision,
)
from ...repo.context import build_project_context
from ...repo.transport import MergeTarget, base_ref_for
from ..branch_sync import context_mirror_dirs
from ..errors import OrchestratorError, QuotaPauseError
from ..limits import step_time_limit
from ..model_selection import ModelSelection, resolve_step_model_selection
from ..results import AgentExecutionResult
from ..step_given import GivenMeta, Handover, step_given_writer
from ..step_facts import facts_of_changes, facts_of_report, facts_of_review
from ..limits import resolve_project_settings
from ...repo.facts import step_changes_payload
from ...domain.step_reads import STEP_READS_EVENT, reads_before_first_change
from ..output_contract import (
    UNREAD_APPROVAL_DETAIL,
    UNREAD_CORRECTION_DETAIL,
    approved_without_reading,
    contract_retry_reason,
    refusal_told,
    retry_correction,
)
from .base import WorkflowRunnerBase


@dataclass(frozen=True, slots=True)
class _Attempt:
    """What every attempt at one agent step shares."""

    role: RoleDefinition
    project: Project
    task: Task
    step: str
    carried_output: str | None
    model: str | None
    #: The step's visit, for the facts its runs write.
    visit: int | None = None
    #: The default branch commit to fetch on a worker when this step resolves a conflict against it.
    merge_target: MergeTarget | None = None


def _merge_target_from_sync(
    branch_sync_event: tuple[str, dict[str, Any]] | None,
) -> MergeTarget | None:
    """The default branch commit to give a worker when branch sync ended in conflict."""

    if branch_sync_event is None:
        return None
    event_type, payload = branch_sync_event
    if event_type != "engine.branch_sync_conflict":
        return None
    branch = str(payload.get("target") or "").strip()
    commit = str(payload.get("target_sha") or "").strip()
    if not branch or not commit:
        return None
    return MergeTarget(branch=branch, commit=commit, ref=base_ref_for(branch))


def _answers(
    runs: list[Run], *, except_run_id: str | None = None, except_step: str | None = None
) -> list[dict[str, Any]]:
    """The fields of every answer a person gave on a task, oldest first.

    Each is marked ``pending`` when its step has not done any work since it
    was given (no run of the step's agent finished with an outcome other
    than a question): the step still needs it, so it is never cut.
    """

    return [fields for _, fields in _answer_runs(runs, except_run_id=except_run_id, except_step=except_step)]


def _answer_runs(
    runs: list[Run], *, except_run_id: str | None = None, except_step: str | None = None
) -> list[tuple[Run, dict[str, Any]]]:
    """Each answer of ``_answers`` with the run that records it."""

    found: list[tuple[Run, dict[str, Any]]] = []
    for index, run in enumerate(runs):
        if run.role_id != ANSWER_ROLE or run.id == except_run_id or run.workflow_step == except_step:
            continue
        fields = dict((run.record or {}).get("fields") or {})
        if fields:
            found.append(
                (run, {**fields, "step": run.workflow_step, "pending": not _worked_since(runs[index + 1:], run.workflow_step)})
            )
    return found


def _answer_sources(answers: list[tuple[Run, dict[str, Any]]]) -> tuple[Source, ...]:
    return tuple(Source("run", run.id) for run, _ in answers)


def _note_sources(notes: list[Any]) -> tuple[Source, ...]:
    """A person's notes a prompt carries, by the event that records each."""

    return tuple(Source("note", str(note.event_id)) for note in notes if getattr(note, "event_id", None))


def _worked_since(later: list[Run], step: str | None) -> bool:
    """Whether the step's agent did work in ``later``: a run that finished with an outcome, not a question."""

    return any(
        run.workflow_step == step
        and run.role_id != ANSWER_ROLE
        and not run.role_id.startswith("_builtin:")
        and run.status == "completed"
        and run.outcome not in (None, "", "error", ASK)
        for run in later
    )


def _pending_answer(runs: list[Run], step: str) -> Run | None:
    """The answer at *step* its agent has not used yet, or None."""

    for earlier in reversed(runs):
        if earlier.workflow_step != step:
            continue
        if earlier.role_id == ANSWER_ROLE:
            return earlier
        if (
            not earlier.role_id.startswith("_builtin:")
            and earlier.status == "completed"
            and earlier.outcome not in (None, "", "error")
        ):
            # The step's agent already ran on whatever answer came before.
            return None
    return None


def _seen_when_asked(runs: list[Run], answer_run: Run, text: str) -> bool:
    """Whether the run that asked the question an answer answers was given ``text`` in its prompt."""

    before = runs[: next((i for i, run in enumerate(runs) if run.id == answer_run.id), len(runs))]
    for earlier in reversed(before):
        if earlier.workflow_step != answer_run.workflow_step or earlier.role_id.startswith("_builtin:"):
            continue
        if earlier.outcome == ASK:
            return text in (earlier.prompt_text or "")
    return False


@dataclass(frozen=True, slots=True)
class _FirstAnswer:
    """The answer a corrective retry was asked to put right."""

    #: The step's whole prompt, which holds the diff the role was shown.
    prompt: str
    result: AgentExecutionResult
    #: Whether it was sent back for approving unread, and so asked to read.
    asked_to_read: bool


class AgentSteps(WorkflowRunnerBase):
    """Agent steps."""

    def _run_agent_step(
        self,
        project: Project,
        task: Task,
        step_def: WorkflowStep,
        *,
        step: str,
        visit_count: int,
        carried_output: str | None,
        branch_sync_event: tuple[str, dict[str, Any]] | None,
        session_ids: dict[tuple[str, str], str],
    ) -> tuple[Run, str, str]:
        """Run an agent step: build the prompt, run the role, record the run.

        A response that breaks the role's output contract gets one corrective
        retry. A quota stop pauses the task and raises ``QuotaPauseError``.
        """

        role = self.roles.get(step_def.role)
        if role is None:
            raise OrchestratorError(f"Unknown role {step_def.role!r}.")
        # The criteria this step is given, whatever a person makes of them
        # while it runs: a review's verdict is of these.
        given_criteria = task.acceptance_criteria
        task.assigned_role = role.id
        self.tasks.save(task)

        context_projection = build_project_context(
            self.store,
            project,
            current_task=task,
            carried_output=carried_output,
            mirror_dirs=context_mirror_dirs(project, task),
        )
        session_key = (role.id, role.agent.backend)
        session_id = self._step_session(role, task, session_ids, session_key)
        # A prompt the parts cannot make (a role stored before its template
        # was checked) is refused: the step opens its run and ends with the
        # reason, never handing anything over (FOR-298).
        refused: str | None = None
        try:
            prompt, fallback_prompt, guidance = self._step_prompts(
                role, project, task, step, step_def, carried_output, context_projection, session_id
            )
        except (UnaccountedText, PromptRenderError) as exc:
            refused = f"The prompt of role {role.id!r} cannot be made: {exc}"
            prompt, fallback_prompt, guidance = AssembledPrompt(), None, []
        model_selection = resolve_step_model_selection(
            task=task,
            role=role,
            project=project,
            step_id=step,
        )
        run, files = self._open_agent_run(
            role,
            project,
            task,
            step=step,
            visit_count=visit_count,
            prompt=prompt.text,
            guidance=guidance,
            model_selection=model_selection,
            context_projection=context_projection,
            branch_sync_event=branch_sync_event,
        )
        attempt = _Attempt(
            role=role,
            project=project,
            task=task,
            step=step,
            carried_output=carried_output,
            model=model_selection.model,
            visit=task.visit_number(step),
            merge_target=_merge_target_from_sync(branch_sync_event),
        )
        result = self._execute_and_record(
            attempt, run, prompt, session_id, fallback_prompt=fallback_prompt, files=files, refused=refused
        )
        run, result = self._corrective_retry(
            attempt,
            run,
            result,
            prompt=prompt,
            session_id=session_id,
            visit_count=visit_count,
            context_projection=context_projection,
            full_prompt=fallback_prompt or prompt,
        )
        if result.failure_type == "quota":
            self.pause_for_quota(
                project,
                task,
                run,
                step=step,
                carried_output=carried_output,
                result=result,
            )
            raise QuotaPauseError(
                task.id,
                backend=role.agent.backend,
                retry_after=result.retry_after,
                detail=result.detail,
            )
        if role.agent.session_persistence and result.session_id:
            session_ids[session_key] = result.session_id
        return (
            run,
            self._settled_outcome(
                role, project, task, run, result, given_criteria, visit=task.visit_number(step)
            ),
            result.detail,
        )

    def _step_prompts(
        self,
        role: RoleDefinition,
        project: Project,
        task: Task,
        step: str,
        step_def: WorkflowStep,
        carried_output: str | None,
        context_projection: Any,
        session_id: str | None,
    ) -> tuple[AssembledPrompt, AssembledPrompt | None, list[Any]]:
        """The step's prompt, its fallback, and the notes it delivers."""

        prompt, guidance = self._prompt_with_notes(
            role, project, task, carried_output, context_projection, freezes=step_def.freeze
        )
        runs = self.store.list_runs(task_id=task.id)
        # What other rounds and steps were answered: every task context, so a
        # reviewer or a round after a send-back does not ask it again.
        full_prompt = self._prompt_with_earlier_answers(prompt, runs, step)
        prompt = self._prompt_with_answer(
            full_prompt,
            guidance,
            task,
            step,
            resumes=bool(session_id),
            carried_output=carried_output,
            judges=role.completion.output.extract_decision,
        )
        # A resumed session the backend refuses starts fresh: with the whole
        # prompt, not only the answer it was resumed with.
        fallback_prompt = (
            self._prompt_with_answer(full_prompt, guidance, task, step, resumes=False)
            if session_id and prompt.text != full_prompt.text
            else None
        )
        return prompt, fallback_prompt, guidance

    def _prompt_with_answer(
        self,
        prompt: AssembledPrompt,
        guidance: list[Any],
        task: Task,
        step: str,
        *,
        resumes: bool,
        carried_output: str | None = None,
        judges: bool = False,
    ) -> AssembledPrompt:
        """The prompt of a step that runs again with a person's answer to its question.

        A step is answered when a person's answer at this step has not been
        used yet: no run of the step's agent came after it and finished with
        an outcome. Runs of the engine in between (a Stop, a pause, crash
        recovery, a notice that a document changed) and attempts that were
        killed or failed do not use it (sprint 69 review: the answer was lost
        when it was not the task's very latest run). One that resumes its
        session receives the question and the answer as the next message, the
        session holding the rest, with what the task carried while it waited
        (a refreshed branch's notice); one that does not receives them as a
        section of its prompt (ADR-0041 section 4). One that ``judges`` is also
        told the criteria as they are now, none included: its verdict is
        recorded as of them.
        """

        runs = self.store.list_runs(task_id=task.id)
        answer_run = _pending_answer(runs, step)
        if answer_run is None:
            return prompt
        fields = (answer_run.record or {}).get("fields") or {}
        message = answer_message({"question": fields.get("question", "")}, fields)
        answered = (Source("run", answer_run.id),)
        if resumes:
            parts = [PromptPart("answer", message, answered)]
            carried = (carried_output or "").strip()
            # Only what came while it waited: what the session was given when
            # it asked is in the session already (sprint 70 final review).
            if carried and not _seen_when_asked(runs, answer_run, carried):
                parts.append(PromptPart("carried_while_waiting", "### Carried while you waited\n" + carried))
            if judges:
                # Always, changed or not: the verdict is recorded as of them, and
                # whether the session was given these is not guessed from its text.
                criteria = (task.acceptance_criteria or "").strip()
                parts.append(
                    PromptPart(
                        "acceptance_criteria",
                        "### The acceptance criteria as they are now\n"
                        "A person may have changed them while you waited. Judge the work against these, "
                        "not against those you were given before:\n\n"
                        + (criteria or "(none: the task has no acceptance criteria now)"),
                    )
                )
            # The session holds this step's own answers; the others it never saw.
            other_runs = _answer_runs(runs, except_step=step)
            others = earlier_answers_section([fields for _, fields in other_runs])
            if others:
                parts.append(PromptPart("earlier_answers", others, _answer_sources(other_runs)))
            return AssembledPrompt.of(parts).section(
                "guidance", guidance_section(guidance), _note_sources(guidance)
            )
        return prompt.message("answer", message, answered)

    def _prompt_with_earlier_answers(
        self, prompt: AssembledPrompt, runs: list[Run], step: str
    ) -> AssembledPrompt:
        """The prompt with every question a person answered on the task, but the one now delivered.

        The one being delivered goes in its own section; the rest are the
        task's context for any later round of the step or step after it.
        """

        pending = _pending_answer(runs, step)
        answers = _answer_runs(runs, except_run_id=pending.id if pending else None)
        section = earlier_answers_section([fields for _, fields in answers])
        if not section:
            return prompt
        return prompt.message("earlier_answers", section, _answer_sources(answers))

    def _prompt_with_notes(
        self,
        role: RoleDefinition,
        project: Project,
        task: Task,
        carried_output: str | None,
        context_projection: Any,
        *,
        freezes: bool = False,
    ) -> tuple[AssembledPrompt, list[Any]]:
        """The step's prompt, and the notes it delivers to the agent.

        Notes are for the agent doing the work. A role that does not decide
        gets the notes written since it last ran, and they are marked
        delivered once the run that carries them exists. A step that was
        killed (an interruption, a shutdown) starts again with whatever
        guidance it had been given, as well as any since. A reviewer is
        shown every note as context and is delivered none.
        """

        prompt = self.prompts.assemble(
            role,
            project,
            task,
            carried_output,
            context_projection=context_projection,
            freezes=freezes,
        )
        killed = {earlier.id for earlier in self.store.list_runs(task_id=task.id, status="killed")}
        task_events = self.store.list_events(task_id=task.id)
        if role.completion.output.extract_decision:
            notes = guidance_notes(task_events, void_runs=killed)
            return (
                prompt.section(
                    "notes_to_the_developer", guidance_context_section(notes), _note_sources(notes)
                ),
                [],
            )
        guidance = pending_guidance(task_events, void_runs=killed)
        return prompt.section("guidance", guidance_section(guidance), _note_sources(guidance)), guidance

    def _open_agent_run(
        self,
        role: RoleDefinition,
        project: Project,
        task: Task,
        *,
        step: str,
        visit_count: int,
        prompt: str,
        guidance: list[Any],
        model_selection: ModelSelection,
        context_projection: Any,
        branch_sync_event: tuple[str, dict[str, Any]] | None,
    ) -> tuple[Run, list[GivenFile]]:
        """Create the step's run and record what it is started with; with the files written for it to read."""

        run = self.records.create_running_run(
            task,
            role_id=role.id,
            workflow_step=step,
            agent_backend=role.agent.backend,
            model=model_selection.model,
            branch_name=task.branch_name,
            prompt_text=prompt,
            role_digest=role_digest(role),
        )
        self.records.emit_event(
            run,
            "workflow.model_selected",
            {
                "step": step,
                "model": model_selection.model,
                "visit_count": visit_count,
                "source": model_selection.source,
                # How far up its role's models the step is, and how many
                # failures of its own work it has had on this one.
                "moves_up": model_selection.moves_up,
                "failures": model_selection.failures,
            },
        )
        self.records.emit_event(
            run,
            "engine.role_policy",
            {
                "role_id": role.id,
                "backend": role.agent.backend,
                "permission_mode": role.agent.permission_mode,
                "allowed_tools": list(role.agent.tools.allowed),
                "disallowed_tools": list(role.agent.tools.disallowed),
                "no_tools": role.agent.tools.none,
            },
        )
        files = self.write_runtime_context(
            run,
            project,
            context_projection=context_projection,
        )
        self.records.emit_event(
            run,
            "agent.prompt",
            {"text": prompt},
            role_id=role.id,
        )
        if guidance:
            self.records.emit_event(
                run,
                GUIDANCE_DELIVERED_EVENT,
                {
                    "message_event_ids": [note.event_id for note in guidance],
                    "role": role.id,
                    "step": step,
                },
            )
        self.records.emit_event(
            run,
            "workflow.step_started",
            {
                "step": step,
                "visit_count": visit_count,
                "visit": task.visit_number(step),
                # The limit the step runs with and where it came from (FOR-223).
                **step_time_limit(
                    project, role_timeout_minutes=role.completion.timeout_minutes
                ).event_payload(),
            },
        )
        self._emit_policy_resolved(run, project, task)
        if branch_sync_event is not None:
            event_type, payload = branch_sync_event
            self.records.emit_event(run, event_type, payload)
        return run, files

    def _step_session(
        self,
        role: RoleDefinition,
        task: Task,
        session_ids: dict[tuple[str, str], str],
        session_key: tuple[str, str],
    ) -> str | None:
        """The session a role that keeps one resumes: this pass's, else the task's latest."""

        if not role.agent.session_persistence:
            return None
        session_id = session_ids.get(session_key)
        if session_id is None:
            session_id = self.store.get_latest_session_id(
                task_id=task.id,
                role_id=role.id,
                agent_backend=role.agent.backend,
            )
            if session_id:
                session_ids[session_key] = session_id
        return session_id

    def _execute_and_record(
        self,
        attempt: _Attempt,
        run: Run,
        assembled: AssembledPrompt,
        session_id: str | None,
        *,
        first: _FirstAnswer | None = None,
        fallback_prompt: AssembledPrompt | None = None,
        files: list[GivenFile] | None = None,
        refused: str | None = None,
    ) -> AgentExecutionResult:
        """Run the role once under *run* and complete the run with what it did.

        ``first`` is the answer this run corrects, on a retry: an approval of
        a cut diff that neither attempt read for stops the task for a
        person. ``files`` are the ones written for the run to read:
        with the prompt's parts, they are the fact of what it was given,
        written when the prompt is handed over (``step_given.py``).
        ``refused`` says why the step's prompt could not be made: nothing is
        handed over, and the run ends with it as an error.
        """

        role, project, task = attempt.role, attempt.project, attempt.task
        prompt = assembled.text
        # Any sync of the branch with the default branch is done before the
        # step opens, so this is the head the agent starts from.
        head_before = self._branch_commit(project, task)
        write_given, write_sent = step_given_writer(
            self.store,
            task,
            run,
            step=attempt.step,
            visit=attempt.visit,
            files=files or [],
            resumes_session=bool(session_id),
            commit=head_before,
        )
        handover = Handover(
            prompt=assembled,
            fallback=fallback_prompt,
            write=write_given,
            write_sent=write_sent,
            refused=refused,
            meta=GivenMeta(
                run_id=run.id,
                step=attempt.step,
                visit=attempt.visit,
                files=tuple(files or ()),
                resumes_session=bool(session_id),
                commit=head_before,
            ),
        )
        result = self.agent_steps.execute_guarded(
            run=run,
            role=role,
            project=project,
            task=task,
            workflow_step=attempt.step,
            prompt=prompt,
            session_id=session_id,
            fallback_prompt=fallback_prompt.text if fallback_prompt is not None else None,
            carried_output=attempt.carried_output,
            model=attempt.model,
            handover=handover,
            merge_target=attempt.merge_target,
            event_recorder=lambda event_record: self.signals.persist_agent_event(
                run,
                task,
                project,
                role.id,
                event_record,
            ),
        )
        if not result.events_streamed:
            self.signals.emit_agent_events(run, task, project, role.id, result.events)
        if first is not None and approved_without_reading(
            role, first.prompt, result, first=first.result
        ):
            # Corrected, and still approved unread. That is not a review; the
            # task stops for a person.
            detail = UNREAD_APPROVAL_DETAIL if first.asked_to_read else UNREAD_CORRECTION_DETAIL
            result = replace(result, outcome=ERROR, detail=detail, failure_type="policy")
        # The decision to refuse an approval and ask again is saved with the
        # run that was refused, in the same write: events can be pruned, and
        # the run's outcome still says approve.
        refused = first is None and approved_without_reading(role, prompt, result)
        head_after = self._branch_commit(project, task)
        self.records.complete_run(
            run,
            status=result.status,
            outcome=result.outcome,
            detail=result.detail,
            model=result.model or attempt.model or None,
            session_id=result.session_id,
            cost_usd=result.cost_usd,
            session_cost_usd=result.session_cost_usd,
            token_count=result.token_count,
            token_usage=result.token_usage,
            duration_ms=result.duration_ms,
            retry_count=result.retry_count,
            failure_type=result.failure_type,
            commit_sha=head_after,
            record=result.record,
            verdict_refused=refused,
            # What a developer's report claims is written with the run that holds it.
            facts=lambda completed: facts_of_report(
                task, completed, step=attempt.step, visit=attempt.visit
            ),
        )
        self._record_step_changes(run, project, head_before, head_after, task=task, visit=attempt.visit)
        self._record_step_reads(run)
        return result

    def _record_step_reads(self, run: Run) -> None:
        """Record the reads the run made before its first change (ADR-0041)."""

        events = self.store.list_events(run_id=run.id)
        reads = reads_before_first_change((event.event_type, event.payload) for event in events)
        self.records.emit_event(run, STEP_READS_EVENT, reads.payload())

    def _record_step_changes(
        self,
        run: Run,
        project: Project,
        head_before: str | None,
        head_after: str | None,
        *,
        task: Task,
        visit: int | None,
    ) -> None:
        """When the step moved the branch, record what it changed (ADR-0038), and its fact with it."""

        payload = step_changes_payload(
            project.repo_path, project.default_branch, head_before, head_after
        )
        if payload is not None:
            self.records.emit_event(
                run,
                "engine.step_changes",
                payload,
                facts=lambda event: facts_of_changes(
                    task, run, event, step=run.workflow_step or "", visit=visit
                ),
            )

    def _corrective_retry(
        self,
        attempt: _Attempt,
        run: Run,
        result: AgentExecutionResult,
        *,
        prompt: AssembledPrompt,
        session_id: str | None,
        visit_count: int,
        context_projection: Any,
        full_prompt: AssembledPrompt | None = None,
    ) -> tuple[Run, AgentExecutionResult]:
        """Ask once more when the answer broke the output contract; else keep it.

        ``full_prompt`` is the whole first prompt: a retry that resumes a
        session sends the correction alone, and a session the backend refuses
        starts fresh with the whole prompt and the correction.
        """

        role = attempt.role
        if result.failure_type == "quota":
            return run, result
        retry_reason = contract_retry_reason(role, result)
        if retry_reason is None and run.verdict_refused:
            retry_reason = "approved_unread"
        if retry_reason is None:
            return run, result
        # Why it was refused goes into the retry's prompt: the answer is given
        # again knowing it, and blocks only if refused again.
        refusal = refusal_told(retry_reason, result.detail)
        self.records.emit_event(
            run,
            "engine.output_contract_retry",
            {
                "step": attempt.step,
                "role_id": role.id,
                "reason": retry_reason,
                "retry_attempt": 1,
                **({"refusal": refusal} if refusal else {}),
            },
        )
        retry_session_id = result.session_id or session_id
        correction = retry_correction(role, retry_reason, refusal=refusal) or ""
        # A retry that resumes the session sends the correction alone: the
        # session holds the first prompt and the work done on it.
        retry_prompt = (
            AssembledPrompt().message("retry_instruction", correction)
            if retry_session_id and correction
            else prompt.message("retry_instruction", correction)
        )
        whole = full_prompt or prompt
        retry_fallback = (
            whole.message("retry_instruction", correction) if retry_session_id else None
        )
        retry_run = self.records.create_running_run(
            attempt.task,
            role_id=role.id,
            workflow_step=attempt.step,
            agent_backend=role.agent.backend,
            model=attempt.model or None,
            branch_name=attempt.task.branch_name,
            prompt_text=retry_prompt.text,
            role_digest=role_digest(role),
        )
        files = self.write_runtime_context(
            retry_run,
            attempt.project,
            context_projection=context_projection,
        )
        self.records.emit_event(
            retry_run,
            "workflow.step_started",
            {
                "step": attempt.step,
                "visit_count": visit_count,
                "visit": attempt.visit,
                "retry_attempt": 1,
                **step_time_limit(
                    attempt.project, role_timeout_minutes=role.completion.timeout_minutes
                ).event_payload(),
            },
        )
        retry_result = self._execute_and_record(
            attempt,
            retry_run,
            retry_prompt,
            retry_session_id,
            first=_FirstAnswer(prompt.text, result, asked_to_read=run.verdict_refused),
            fallback_prompt=retry_fallback,
            files=files,
        )
        return retry_run, retry_result

    def _settled_outcome(
        self,
        role: RoleDefinition,
        project: Project,
        task: Task,
        run: Run,
        result: AgentExecutionResult,
        given_criteria: str | None,
        *,
        visit: int | None = None,
    ) -> str:
        """The step's outcome in the workflow's words; a decision records its commit.

        The review's facts (its verdict, what its record says, the commands
        the engine saw it run) are written with the decision's record.
        """

        if result.outcome == ASK:
            # A question is no verdict: nothing is recorded as a review.
            return ASK
        if not role.completion.output.extract_decision:
            return normalize_agent_outcome(result.outcome)
        outcome = normalize_reviewer_decision(result.outcome)
        # A decision is about the commit the reviewer saw. Record it, so
        # evidence can tell an approval of the head commit from an approval
        # of an earlier one, and with it the criteria the review was given.
        self.records.emit_event(
            run,
            "engine.review_recorded",
            {
                "role": role.id,
                "review_kind": role.completion.review_kind,
                "outcome": outcome,
                "head_sha": self.evidence.branch_head(project, task),
                "criteria": judged_criteria(given_criteria),
            },
            facts=lambda event: facts_of_review(
                self.store,
                task,
                run,
                event,
                step=run.workflow_step or "",
                visit=visit,
                test_command=resolve_project_settings(project).test_command,
            ),
        )
        return outcome

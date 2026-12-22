"""Running one agent step and turning its event stream into a result.

``AgentStepRunner`` launches the role's backend through ``run_with_retry``,
persists each event as it arrives, keeps the task lease alive while the
agent is silent, lets an operator's command interrupt the step, and settles
the run when the step is abandoned.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import contextvars
import logging
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
import json
import time
from pathlib import Path
from typing import Any

from .verdict import CommandLog, RanCommand, criteria_items, session_runs
from ..domain.errors import EngineCommandInterrupt, FencedWriteError
from ..domain.models import Project, Run, Task, TokenUsage
from ..domain.outcomes import ERROR
from ..domain.text import clean_incoming
from ..definitions.roles import COMMAND_TOOLS, RoleDefinition
from ..runner import AgentRunConfig, PreflightError, run_with_retry
from ..domain.sandbox import SandboxPolicy
from ..domain.settings import REQUIRE_POSTGRES_ENV, TEST_POSTGRES_URL_ENV, without_database_env
from ..store.postgres_container import ContainerLogin, PostgresContainer, PostgresContainerError, sweep_stale
from ..store.review_copy import ReviewCopy, copy_failure, make_review_copy
from ..runner.base import AgentRunner as NativeAgentRunner
from ..runner.env import passthrough_env, resolve_env
from ..runner.hold_broker import HoldBroker
from ..runner import process
from ..runner.process import EngineShutdown
from ..store import ForemanStore
from .command_holds import EngineHoldBackend, HoldPlace
from ..runner.worker_steps import WorkerStepRunner
from ..repo.git import GitError, is_ancestor
from ..repo.scaffold import DEFAULT_CONTEXT_DIR
from ..repo.transport import MODE_BRANCH, MergeTarget, context_files, repository_of
from ..repo.worktrees import WorktreeError, WorktreeManager
from .branch_sync import task_working_dir
from .coerce import coerce_float_value, coerce_int_value, optional_string
from .errors import LeaseLostError, OrchestratorError
from .leasing import TaskLeases
from .limits import project_timeout_seconds, resolve_project_settings, run_cost_ceiling
from .model_selection import resolve_step_model
from .output_contract import FINAL_MESSAGE_PHASES, read_completion
from ..domain.given import UnaccountedText
from .step_given import Handover, SentLog
from .step_notes import apply_notes_to_handover
from ..history.records import RunRecords
from .results import AgentEventRecord, AgentExecutionResult, AgentExecutor

#: How often a silent agent step renews its lease and polls for commands.
DEFAULT_NATIVE_STEP_HEARTBEAT_SECONDS = 30.0

#: How often an agent that keeps printing is checked for a user's Stop and
#: for engine commands. A silent agent is checked on every tick.
COMMAND_POLL_SECONDS = 5.0


#: Where a sandbox is given its database (``scripts/review_screenshots.py`` reads it).
REVIEW_COPY_DIRECTORY = ".review"

logger = logging.getLogger(__name__)


#: The login of the Postgres container the step being run was given, for the
#: config that step's runner is started with (``AgentStepRunner._test_postgres``).
_STEP_POSTGRES: contextvars.ContextVar[tuple[ContainerLogin, Path] | None] = contextvars.ContextVar(
    "step_postgres", default=None
)


#: Said to a Codex step of a project that gives its steps a Postgres.
CODEX_POSTGRES_NOTE = (
    "Postgres: this project gives its steps a Postgres container to test against, but this step "
    "runs under Codex's sandbox, which cannot reach it (it refuses the unix socket the server is "
    "reached through), so FOREMAN_TEST_POSTGRES_URL is not set here and the Postgres test cases "
    "are skipped. Do not report them as passed: say in your report that they were not run."
)


#: Said to a review whose database copy could not be made; ``{reason}`` is what the copy said.
NO_REVIEW_DATABASE_NOTE = (
    "Database: this project gives a review a copy of its database, and the copy could not be made, "
    "so there is none: `scripts/review_screenshots.py` has no database to serve and will say so. "
    "Do not report pages you could not see as checked; say in your review that they were not looked at. "
    "Why: {reason}"
)


def _release_quietly(container: Any) -> None:
    """Remove a step's container; a failure is logged, never raised over what ended the step."""

    try:
        container.release()
    except Exception as error:  # noqa: BLE001
        logger.warning("the step's Postgres container was not removed: %s", error)


class _NoTestPostgres(Exception):
    """A project that gives its steps a Postgres could not be given one."""


class AgentStepRunner:
    """Executes agent steps for one engine."""

    #: Makes the container a project's steps test against; replaced in tests.
    postgres_container_factory: Callable[[], PostgresContainer] = staticmethod(PostgresContainer.private)
    #: Removes the containers of steps whose engine died; replaced in tests.
    sweep_stale_postgres: Callable[[], int] = staticmethod(sweep_stale)

    def __init__(
        self,
        *,
        agent_executor: AgentExecutor | None,
        agent_runners: dict[str, NativeAgentRunner],
        leases: TaskLeases,
        records: RunRecords,
        runner_sleep: Callable[[float], None] | None,
        utc_now: Callable[[], datetime],
        heartbeat_seconds: float,
        poll_commands: Callable[[str], None],
    ) -> None:
        self.agent_executor = agent_executor
        self.agent_runners = agent_runners
        self.leases = leases
        self.records = records
        self.runner_sleep = runner_sleep
        self.utc_now = utc_now
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_commands = poll_commands

    def execute_guarded(
        self,
        *,
        run: Run,
        task: Task,
        project: Project,
        **kwargs: Any,
    ) -> AgentExecutionResult:
        """Run one agent step and settle its run row if the engine is interrupted.

        A shutdown signal or a lost lease is not an agent outcome: the run is
        recorded as ``killed`` with an explicit ``agent.killed`` event, the
        task keeps the resume point persisted before the step, and the
        interruption propagates so the engine exits.
        """

        try:
            return self.execute(task=task, project=project, **kwargs)
        except LeaseLostError as exc:
            self.abandon_run(
                run,
                task,
                project,
                reason=str(exc),
                gate_type="lease_lost",
                release_lease=False,
            )
            raise
        except EngineCommandInterrupt as exc:
            # An operator asked for this. The run is settled exactly as a
            # shutdown settles it — killed, task resumable at its persisted
            # step — and the resident engine decides afterwards whether the
            # task stays resumable: paused by a user's Stop (ADR-0043), or
            # started again for a `steer_task`.
            self.abandon_run(
                run,
                task,
                project,
                reason=str(exc),
                gate_type="command",
                release_lease=True,
            )
            raise
        except (EngineShutdown, KeyboardInterrupt) as exc:
            self.abandon_run(
                run,
                task,
                project,
                reason=f"Engine stopped before the agent finished: {exc}",
                gate_type="shutdown",
                release_lease=True,
            )
            raise

    def abandon_run(
        self,
        run: Run,
        task: Task,
        project: Project,
        *,
        reason: str,
        gate_type: str,
        release_lease: bool,
    ) -> None:
        try:
            self._settle_abandoned(run, reason=reason, gate_type=gate_type)
        except FencedWriteError:
            # The lease is gone and the task is another engine's: this engine
            # records nothing more about it. The new holder's recovery settles
            # the run.
            pass
        if release_lease:
            self.leases.release(task, project)
        else:
            self.leases.forget(task.id)

    def _settle_abandoned(self, run: Run, *, reason: str, gate_type: str) -> None:
        self.records.emit_event(
            run,
            "agent.killed",
            {"reason": reason, "gate_type": gate_type},
        )
        # The backend announced its session id at start; keep it on the run
        # so the resumed step continues that conversation instead of
        # re-reading the repository from scratch.
        self.records.complete_run(
            run,
            status="killed",
            outcome=ERROR,
            detail=reason,
            session_id=self.records.session_id_from_events(run) or run.session_id,
        )

    def execute(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        prompt: str,
        session_id: str | None,
        carried_output: str | None,
        model: str | None = None,
        event_recorder: Callable[[AgentEventRecord], None] | None = None,
        fallback_prompt: str | None = None,
        handover: Handover | None = None,
        merge_target: MergeTarget | None = None,
    ) -> AgentExecutionResult:
        """Run one agent step.

        ``handover`` holds the parts the prompt was assembled from: its fact
        (``step.given``) is written when the prompt is handed over, with the
        notes added here as parts of their own (``step_given.py``).
        """

        try:
            if handover is None:
                handover = Handover.unrecorded(prompt, fallback_prompt)
            # The texts are the ones the parts make; one that is not is refused.
            handover.accounts_for(prompt, fallback_prompt)
            if self._postgres_cannot_reach(project, role):
                handover = handover.noted("postgres_note", CODEX_POSTGRES_NOTE)
            with self._test_postgres(project, task, workflow_step, role):
                return self._dispatch(
                    role=role, project=project, task=task, workflow_step=workflow_step,
                    session_id=session_id, carried_output=carried_output,
                    model=model, event_recorder=event_recorder, handover=handover,
                    merge_target=merge_target,
                )
        except UnaccountedText as exc:
            # Never handed over: the record would not be of what the agent got.
            detail = str(exc)
            return AgentExecutionResult(
                outcome=ERROR,
                detail=detail,
                status="failed",
                model=model or None,
                events=(
                    AgentEventRecord(
                        event_type="agent.error",
                        payload={"error": detail, "preflight_failed": True, "unaccounted_text": True},
                    ),
                ),
                failure_type="preflight",
            )
        except _NoTestPostgres as exc:
            detail = str(exc)
            return AgentExecutionResult(
                outcome=ERROR,
                detail=detail,
                status="failed",
                model=model or None,
                events=(
                    AgentEventRecord(
                        event_type="agent.error",
                        payload={"error": detail, "preflight_failed": True},
                    ),
                ),
                failure_type="preflight",
            )
        except (LeaseLostError, FencedWriteError):
            raise
        except Exception as exc:  # pragma: no cover - defensive fallback
            # Foreman could not run the agent at all (the runner is missing, the
            # process failed to start): not the step's own work (ADR-0041).
            return AgentExecutionResult(
                outcome="error",
                detail=str(exc),
                status="failed",
                failure_type="infrastructure",
                events=(
                    AgentEventRecord(
                        event_type="agent.error",
                        payload={"error": str(exc)},
                    ),
                ),
            )

    @staticmethod
    def _postgres_cannot_reach(project: Project, role: RoleDefinition) -> bool:
        """Whether the project gives its steps a Postgres that this step's backend cannot reach.

        Codex's sandbox refuses a process the unix socket the container is
        reached through (its seccomp filter allows no ``connect`` to one in
        workspace-write mode, checked on 2026-12-03), and has no network.
        """

        return resolve_project_settings(project).agent_test_postgres and role.agent.backend == "codex"

    @contextmanager
    def _test_postgres(self, project: Project, task: Task, workflow_step: str, role: RoleDefinition):
        """Give the step a Postgres container of its own, and remove it when the step ends.

        Only for a project that asks (``agent_test_postgres``), and a step whose
        backend can reach it (not Codex: ``CODEX_POSTGRES_NOTE`` tells that step
        so, and it is not given ``FOREMAN_REQUIRE_POSTGRES``, which every Postgres
        case would then fail on). The container is Foreman's own
        (``store/postgres_container.py``), never a server named in the
        configuration, so it cannot be the database Foreman runs on, and it is the
        step's alone: nothing else is in it to reach. A step that was to have one
        and cannot is refused rather than run without: its Postgres cases would be
        skipped, and a review would approve what it did not run.
        """

        if not resolve_project_settings(project).agent_test_postgres or self._postgres_cannot_reach(project, role):
            yield
            return
        container = None
        try:
            # One an engine that died left behind goes first.
            self.sweep_stale_postgres()
            container = self.postgres_container_factory()
            container.ensure_running()
            login = container.create_login(f"{task.id}-{workflow_step}", create_databases=True)
        except BaseException as exc:
            # Whatever went wrong, what was started goes, and never with an error of its own over this one.
            if container is not None:
                _release_quietly(container)
            if isinstance(exc, PostgresContainerError):
                raise _NoTestPostgres(
                    f"This project gives its steps a Postgres to test against "
                    f"(agent_test_postgres) and it could not be made: {exc}"
                ) from exc
            raise
        token = _STEP_POSTGRES.set((login, container.socket_dir))
        try:
            yield
        finally:
            _STEP_POSTGRES.reset(token)
            _release_quietly(container)

    def _dispatch(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        session_id: str | None,
        carried_output: str | None,
        model: str | None,
        event_recorder: Callable[[AgentEventRecord], None] | None,
        handover: Handover,
        merge_target: MergeTarget | None = None,
    ) -> AgentExecutionResult:
        if role.run_scope == "sandbox":
            return self._execute_sandboxed(
                role=role,
                project=project,
                task=task,
                workflow_step=workflow_step,
                session_id=session_id,
                carried_output=carried_output,
                model=model,
                event_recorder=event_recorder,
                handover=handover,
            )
        return self._execute_in(
            role=role,
            project=project,
            task=task,
            workflow_step=workflow_step,
            session_id=session_id,
            carried_output=carried_output,
            model=model,
            event_recorder=event_recorder,
            handover=handover,
            merge_target=merge_target,
        )

    def _execute_sandboxed(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        session_id: str | None,
        carried_output: str | None,
        model: str | None,
        event_recorder: Callable[[AgentEventRecord], None] | None,
        handover: Handover,
    ) -> AgentExecutionResult:
        """Run a ``run_scope = "sandbox"`` role in a throwaway worktree (ADR-0041).

        The worktree is gone when this returns or raises, whatever ended the
        step. A step that moved the task's branch fails with the reason,
        however it ended otherwise.
        """

        try:
            with WorktreeManager(project).sandbox(task) as box:
                copy: ReviewCopy | None = None
                try:
                    if resolve_project_settings(project).sandbox_database_copy:
                        copy = self._give_database_copy(box.path, project.id)
                        if copy is None:
                            # Reported, not hidden: the reviewer is told why it has no database.
                            reason = copy_failure(box.path / REVIEW_COPY_DIRECTORY)
                            if reason:
                                handover = handover.noted(
                                    "database_note", NO_REVIEW_DATABASE_NOTE.format(reason=reason)
                                )
                    result = self._execute_in(
                        role=role,
                        project=project,
                        task=task,
                        workflow_step=workflow_step,
                        session_id=session_id,
                        carried_output=carried_output,
                        model=model,
                        event_recorder=event_recorder,
                        working_dir=box.path,
                        sandbox=_with_socket_dir(box.policy, copy.socket_dir if copy else None),
                        handover=handover,
                    )
                finally:
                    # Whatever ended the step, a database made for it goes with it.
                    if copy is not None:
                        copy.drop()
                violation = box.check()
        except WorktreeError as exc:
            return AgentExecutionResult(
                outcome=ERROR,
                detail=f"The sandbox for this step could not be made: {exc}",
                status="failed",
                events=(
                    AgentEventRecord(
                        event_type="agent.error",
                        payload={"error": str(exc), "preflight_failed": True},
                    ),
                ),
                failure_type="preflight",
            )
        if violation is None:
            return result
        return replace(
            result,
            outcome=ERROR,
            detail=violation,
            status="failed",
            failure_type="sandbox",
            record=None,
            events=(
                *result.events,
                AgentEventRecord(event_type="agent.error", payload={"error": violation}),
            ),
        )

    def _give_database_copy(self, sandbox_path: Path, project_id: str) -> ReviewCopy | None:
        """Give the sandbox a database of its own with this project's records, where the review scripts look.

        Only for a project that asks (``sandbox_database_copy``): the sandbox
        cannot read the main checkout, where the live database is, and the
        reviewer's screenshot script serves the dashboard from a database. The
        copy is a database and a role of its own (``.review/live.url`` holds
        the address, which is not the server's). It holds only this project's
        rows: another project's records, every API token, notification
        destination and delivery, the manager's conversations and the leases
        are taken out (``foreman/store/review_copy.py``). The caller drops the
        copy when the step ends. A step without a store has none to give, and
        one that cannot be copied runs without (the script says it has none).
        """

        store = getattr(self.records, "store", None)
        if store is None:
            return None
        # One an engine that died left behind goes first; the copy is made in a
        # container of its own, that its drop removes.
        try:
            self.sweep_stale_postgres()
        except PostgresContainerError as error:
            # The copy says why it cannot be made, and the reviewer is told.
            logger.warning("stale Postgres containers were not swept: %s", error)
        return make_review_copy(
            store, project_id, sandbox_path / REVIEW_COPY_DIRECTORY,
            container_factory=self.postgres_container_factory,
        )

    def _execute_in(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        session_id: str | None,
        carried_output: str | None,
        model: str | None,
        event_recorder: Callable[[AgentEventRecord], None] | None,
        handover: Handover,
        working_dir: Path | None = None,
        sandbox: SandboxPolicy | None = None,
        merge_target: MergeTarget | None = None,
    ) -> AgentExecutionResult:
        """One run of the role, in ``working_dir`` when given, else the task's worktree.

        This is where the prompt leaves the engine, for the backend here or
        the queue for a worker: what the step was given is written now, before
        the agent starts, so a step that is lost has it too (ADR-0053).
        """

        engine_store = getattr(self.records, "store", None)
        notes_handover: dict[str, Any] | None = None
        if engine_store is not None:
            handover, notes_handover = apply_notes_to_handover(
                engine_store, project, task, role, handover, now=self.utc_now()
            )
        handover.hand_over()
        prompt, fallback_prompt = handover.prompt_text, handover.fallback_text
        if self.agent_executor is not None:
            return self.agent_executor.execute(
                role=role,
                project=project,
                task=task,
                workflow_step=workflow_step,
                prompt=prompt,
                session_id=session_id,
                carried_output=carried_output,
            )
        try:
            return self.execute_native(
                role=role,
                project=project,
                task=task,
                workflow_step=workflow_step,
                prompt=prompt,
                session_id=session_id,
                model=model,
                event_recorder=event_recorder,
                working_dir=working_dir,
                sandbox=sandbox,
                fallback_prompt=fallback_prompt,
                sent=handover.sent,
                notes_handover=notes_handover,
                merge_target=merge_target,
            )
        finally:
            # What the attempts were sent after the hand-over, when the agent
            # ends, however it ends; a lost lease leaves it to the events.
            try:
                handover.record_sent()
            except (LeaseLostError, FencedWriteError):
                logger.warning("what a run was sent after its hand-over was not recorded: the lease is gone")

    def execute_native(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        prompt: str,
        session_id: str | None,
        model: str | None = None,
        event_recorder: Callable[[AgentEventRecord], None] | None = None,
        working_dir: Path | None = None,
        sandbox: SandboxPolicy | None = None,
        fallback_prompt: str | None = None,
        sent: SentLog | None = None,
        notes_handover: Mapping[str, Any] | None = None,
        merge_target: MergeTarget | None = None,
    ) -> AgentExecutionResult:
        """Run the role's backend here, or through a worker; ``sent`` is told what each attempt is sent."""

        runner = self.agent_runners.get(role.agent.backend)
        if runner is None:
            raise OrchestratorError(
                f"No native runner is configured for backend {role.agent.backend!r}."
            )
        settings = resolve_project_settings(project)
        on_a_worker = goes_to_a_worker(settings, sandboxed=sandbox is not None)
        if on_a_worker:
            # The step is sent to a worker, which starts the harness where it
            # runs (ADR-0047 section 4); the events come back the same way.
            step_dir = working_dir or task_working_dir(project, task)
            runner = WorkerStepRunner(
                self.records.store,
                project_id=project.id,
                task_id=task.id,
                labels=settings.worker_labels,
                repository=_repository_for_a_worker(
                    project,
                    task,
                    step_dir,
                    sandboxed=sandbox is not None,
                    merge_target=merge_target,
                ),
                notes_handover=notes_handover,
                now=self.utc_now,
                # A worker that stops answering is not the step's failure: the
                # step goes to a worker again (``run_with_retry``).
                raise_when_lost=True,
            )

        if model is None:
            model = resolve_step_model(
                task=task,
                role=role,
                project=project,
                step_id=workflow_step,
            )
        model = model or ""
        config = self._native_config(
            role=role,
            project=project,
            task=task,
            prompt=prompt,
            session_id=session_id,
            model=model,
            working_dir=working_dir,
            sandbox=sandbox,
            fallback_prompt=fallback_prompt,
        )
        if isinstance(config, AgentExecutionResult):
            return config
        if (
            sandbox is not None
            and settings.sandboxed_steps_run_on == "worker_unsandboxed"
            and goes_to_a_worker(settings, sandboxed=True)
        ):
            # The worker takes the sandbox off only where its machine has none
            # and its owner allows it (``Worker.without_sandbox``).
            config = replace(config, sandbox_optional=True)

        retry_kwargs: dict[str, Any] = {
            "max_retries": resolve_project_settings(project).max_infra_retries
        }
        if self.runner_sleep is not None:
            retry_kwargs["sleep"] = self.runner_sleep

        # Where the agent's `foreman resource hold` asks for a resource: this
        # engine, for the step's length. A worker opens its own (ADR-0051 R3).
        broker: HoldBroker | None = None
        hold_backend: EngineHoldBackend | None = None
        engine_store = getattr(self.records, "store", None)
        if not on_a_worker and engine_store is not None:
            location = engine_store.location
            hold_backend = EngineHoldBackend(
                lambda: ForemanStore(location),
                HoldPlace(
                    project_id=project.id,
                    task_id=task.id,
                    worker_id=None,
                    holder_id=getattr(self.leases, "holder_id", None) or "engine",
                ),
            )
            broker = HoldBroker(hold_backend).start()
            config = replace(config, env={**config.env, **broker.env()})
        try:
            return self._stream_native(
                runner, config, retry_kwargs, role=role, project=project, task=task,
                workflow_step=workflow_step, session_id=session_id, model=model,
                event_recorder=event_recorder, sent=sent,
            )
        finally:
            if broker is not None:
                broker.close()
            if hold_backend is not None:
                hold_backend.close()

    def _stream_native(
        self,
        runner: Any,
        config: AgentRunConfig,
        retry_kwargs: dict[str, Any],
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        workflow_step: str,
        session_id: str | None,
        model: str,
        event_recorder: Callable[[AgentEventRecord], None] | None,
        sent: SentLog | None = None,
    ) -> AgentExecutionResult:
        """Run the agent and take in what it streams, renewing the task's lease as it goes."""

        tally = _NativeRunTally(
            role=role,
            session_id=session_id,
            task_criteria=criteria_items(task.acceptance_criteria),
            earlier_commands=self._session_commands(task, workflow_step, session_id),
            test_command=resolve_project_settings(project).test_command,
        )
        seen_signals: set[str] = set()
        # Heartbeat the task lease while the native runner streams so a long
        # run keeps the lease alive between steps. We track the last heartbeat
        # wall-clock time and only renew once the configured interval has
        # elapsed to avoid hammering the database on every event.
        heartbeat_interval = self.heartbeat_seconds
        last_heartbeat: datetime | None = None
        last_poll = time.monotonic()

        for event in run_with_retry(runner, config, **retry_kwargs):
            now = self.utc_now()
            if (
                heartbeat_interval > 0
                and (
                    last_heartbeat is None
                    or (now - last_heartbeat).total_seconds() >= heartbeat_interval
                )
            ):
                self.leases.renew(task, project)
                last_heartbeat = now
            if event.event_type == "agent.tick":
                # Silent-child ticks exist only to drive the heartbeat above
                # and the command poll below; they are never persisted. This is
                # the only place a Stop can reach an agent that has been
                # working quietly for twenty minutes.
                last_poll = time.monotonic()
                self.poll_commands(task.id)
                continue
            if time.monotonic() - last_poll >= COMMAND_POLL_SECONDS:
                # An agent that keeps printing never ticks; a Stop must
                # still reach it within seconds.
                last_poll = time.monotonic()
                self.poll_commands(task.id)
            # Text from an agent is cleaned as it comes in, before it is
            # read, kept in an event or saved in a run: half of a surrogate
            # pair cannot be written, and one never loses the step.
            clean_payload = clean_incoming(dict(event.payload))
            if event.event_type.startswith("signal."):
                # A backend may surface the same signal from more than one
                # stream event, and a replayed attempt re-emits earlier ones.
                signal_key = event.event_type + json.dumps(
                    clean_payload, sort_keys=True, default=str
                )
                if signal_key in seen_signals:
                    continue
                seen_signals.add(signal_key)
            event_record = AgentEventRecord(
                event_type=event.event_type,
                payload=clean_payload,
                timestamp=event.timestamp,
            )
            tally.events.append(event_record)
            if event_recorder is not None:
                event_recorder(event_record)
            tally.absorb(event.event_type, clean_payload)
            if sent is not None:
                sent.take(event.event_type, clean_payload)

        # In a place (a task run beside others, ADR-0051) a shutdown signal
        # ends the agent from another thread: its end is not the step's.
        process.raise_if_shutting_down()
        return tally.result(model=model or None, events_streamed=event_recorder is not None)

    def _session_commands(self, task: Task, step: str, session_id: str | None) -> list[RanCommand]:
        if not session_id or self.records is None:
            return []
        return session_runs(self.records.store, task.id, step, session_id)

    def _native_config(
        self,
        *,
        role: RoleDefinition,
        project: Project,
        task: Task,
        prompt: str,
        session_id: str | None,
        model: str,
        working_dir: Path | None = None,
        sandbox: SandboxPolicy | None = None,
        fallback_prompt: str | None = None,
    ) -> AgentRunConfig | AgentExecutionResult:
        """What the runner is started with, or the failed result of a role that cannot start."""

        try:
            resolved_env = resolve_env(role.agent.env)
        except PreflightError as exc:
            return AgentExecutionResult(
                outcome=ERROR,
                detail=str(exc),
                status="failed",
                model=model or None,
                events=(
                    AgentEventRecord(
                        event_type="agent.error",
                        payload={
                            "error": str(exc),
                            "preflight_failed": True,
                        },
                    ),
                ),
                failure_type="preflight",
            )
        # What the backend already counted for the session being resumed; the
        # runner takes it off, so this run is charged only for itself.
        session_baseline_usd = (
            self.records.store.latest_session_cost(
                session_id=session_id, agent_backend=role.agent.backend
            )
            if session_id
            else 0.0
        )
        return AgentRunConfig(
            backend=role.agent.backend,
            model=model or None,
            prompt=prompt,
            # The agent edits its task's own worktree, never the operator's
            # checkout; a sandboxed step is given its throwaway copy instead.
            working_dir=working_dir or task_working_dir(project, task),
            session_id=session_id,
            permission_mode=role.agent.permission_mode,
            disallowed_tools=_disallowed_tools(role),
            allowed_tools=role.agent.tools.allowed,
            no_tools=role.agent.tools.none,
            extra_flags=role.agent.flags,
            # What the project passes through from the host, then what the
            # role sets; the runner adds both to the short list of host
            # variables every agent gets (ADR-0023).
            # Never FOREMAN_DB, whatever a role's [agent.env] says: the agent
            # runs in a worktree, out of the live database's reach (FOR-101).
            env={
                **without_database_env({
                    **passthrough_env(resolve_project_settings(project).agent_env_passthrough),
                    **resolved_env,
                }),
                # The step's own login in the project's Postgres container, set
                # last: neither a role nor the host's environment names another.
                **_test_postgres_env(),
            },
            timeout_seconds=project_timeout_seconds(
                project,
                role_timeout_minutes=role.completion.timeout_minutes,
            ),
            max_cost_usd=run_cost_ceiling(project, role.completion.max_cost_usd),
            session_cost_baseline_usd=session_baseline_usd,
            sandbox=_with_test_postgres(sandbox),
            fallback_prompt=fallback_prompt,
        )


def goes_to_a_worker(settings: Any, *, sandboxed: bool) -> bool:
    """Whether a step of a project with these settings is sent to a worker.

    A project whose workers have no sandbox (Windows) keeps its sandboxed
    steps on the server, where there is one (ADR-0047 section 5), unless it
    chose ``worker_unsandboxed``.
    """

    if settings.steps_run_on != "worker":
        return False
    return not (sandboxed and settings.sandboxed_steps_run_on == "engine")


def _repository_for_a_worker(
    project: Project,
    task: Task,
    step_dir: Path,
    *,
    sandboxed: bool,
    merge_target: MergeTarget | None = None,
) -> dict[str, Any] | None:
    """The commit a step works on, for a worker with a disk of its own (ADR-0047 section 6).

    Only a step in the task's own checkout adds to its branch: a sandboxed
    review, or a step in the project's checkout, works on a copy and sends
    nothing back. The context files the engine wrote into the checkout are
    not committed, so they go beside it. When the engine handed a conflict
    against the default branch, ``merge_target`` names the exact commit it
    tried to merge so the worker fetches it under a ref the developer can merge.
    """

    accepts_commits = bool(
        not sandboxed
        and task.branch_name
        and task.worktree_path
        and Path(task.worktree_path) == step_dir
    )
    try:
        repository = repository_of(step_dir, accepts_commits=accepts_commits)
    except GitError:
        return None
    if repository is None:
        return None
    if merge_target is not None and repository.get("mode") == MODE_BRANCH:
        try:
            already_merged = is_ancestor(step_dir, merge_target.commit, str(repository["head"]))
        except GitError:
            already_merged = False
        if not already_merged:
            repository["merge_target"] = merge_target.as_dict()
    context_dir = resolve_project_settings(project).context_dir.strip() or DEFAULT_CONTEXT_DIR
    if not Path(context_dir).expanduser().is_absolute():
        repository["context_dir"] = Path(context_dir).as_posix()
        repository["context_files"] = context_files(step_dir / context_dir)
    return repository


def _test_postgres_env() -> dict[str, str]:
    given = _STEP_POSTGRES.get()
    if given is None:
        return {}
    return {TEST_POSTGRES_URL_ENV: given[0].address, REQUIRE_POSTGRES_ENV: "1"}


def _with_test_postgres(sandbox: SandboxPolicy | None) -> SandboxPolicy | None:
    """A review sandbox's policy, able to reach the container's socket and nothing else new.

    The sandbox has no network of its own, so the server is reached through a
    unix socket: the socket's directory is readable, and creating unix sockets
    is allowed (which closes the host's own socket directories to the step,
    ``runner.sandbox.socket_policy``). No host is opened for it.
    """

    given = _STEP_POSTGRES.get()
    if sandbox is None or given is None:
        return sandbox
    return replace(
        sandbox,
        allow_unix_sockets=True,
        read_paths=(*sandbox.read_paths, given[1]),
    )


def _with_socket_dir(sandbox: SandboxPolicy | None, socket_dir: Path | None) -> SandboxPolicy | None:
    """A review sandbox's policy able to read a copy's socket directory (the sandbox has no network)."""

    if sandbox is None or socket_dir is None:
        return sandbox
    return replace(sandbox, allow_unix_sockets=True, read_paths=(*sandbox.read_paths, socket_dir))


def _disallowed_tools(role: RoleDefinition) -> tuple[str, ...]:
    """The tools the agent is refused: the role's own, and every command tool for ``run_scope = "none"``.

    A role that runs nothing may list no ``allowed`` tools at all, which leaves
    the backend's whole set, Bash, Monitor and PowerShell included; refusing
    them here keeps the scope true whatever the tool list says. (Codex runs
    commands in its own sandbox without asking: the scope is not enforced
    there; see the MANUAL.)
    """

    disallowed = tuple(role.agent.tools.disallowed)
    if role.run_scope == "none":
        disallowed = (*disallowed, *(tool for tool in COMMAND_TOOLS if tool not in disallowed))
    return disallowed


class _NativeRunTally:
    """What one native run's stream adds up to: its messages, totals and ending."""

    def __init__(
        self,
        *,
        role: RoleDefinition,
        session_id: str | None,
        task_criteria: int | Sequence[str] = 0,
        earlier_commands: Sequence[RanCommand] = (),
        test_command: str = "",
    ) -> None:
        self.role = role
        self.task_criteria = task_criteria
        #: The project's test command, for what counts as a test run.
        self.test_command = test_command
        #: The commands a verdict's ``ran`` and ``tests`` are checked against:
        #: those of the session the verdict comes from. This run's, and, while
        #: the run really continues the session it was started to resume (a
        #: corrective retry continues the same review), those of that
        #: session's earlier runs. Never unchecked. Each with its exit status
        #: where the runner recorded one (FOR-F59).
        self.commands = CommandLog()
        #: The earlier runs' commands, and the session they belong to. They
        #: stop counting when the backend refuses the resume and a fresh
        #: session starts: a retry that ran nothing cannot cite them (FOR-239).
        self.earlier_commands: list[RanCommand] = list(earlier_commands)
        self.resumed_session_id = session_id
        self.events: list[AgentEventRecord] = []
        self.message_fragments: list[str] = []
        self.final_message = ""
        self.saw_final_phase = False
        self.final_status = "failed"
        self.outcome = "error"
        self.detail = ""
        self.record: dict[str, Any] | None = None
        self.session_id = session_id
        self.cost_usd = 0.0
        self.session_cost_usd: float | None = None
        self.aborted_cost_usd = 0.0
        self.token_count = 0
        self.token_usage: TokenUsage | None = None
        self.duration_ms: int | None = None
        self.failure_type: str | None = None
        self.retry_after: str | None = None

    def absorb(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Fold one persisted stream event into the run's totals and ending."""

        if event_type in ("agent.command", "agent.command_result"):
            self.commands.take(event_type, payload)
        elif event_type == "agent.message":
            text = optional_string(payload.get("text"))
            if text and (not self.message_fragments or self.message_fragments[-1] != text):
                self.message_fragments.append(text)
            if text:
                phase = optional_string(payload.get("phase"))
                if phase in FINAL_MESSAGE_PHASES:
                    self.final_message = text
                    self.saw_final_phase = True
                elif not self.saw_final_phase:
                    self.final_message = text
        elif event_type == "agent.infra_error":
            # The attempt that just failed was charged for; keep its cost on
            # the books and start the next attempt's count from zero.
            self.aborted_cost_usd += coerce_float_value(
                payload.get("cost_usd"), default=self.cost_usd
            )
            self.cost_usd = 0.0
            self.token_count = 0
            dropped = optional_string(payload.get("dropped_session_id"))
            if dropped:
                # The next attempt is a fresh session: what ran before it,
                # in the session it replaces, is not its work.
                self.earlier_commands = []
                self.commands.clear()
            if dropped and self.session_id == dropped:
                self.session_id = None
        elif event_type == "agent.cost_update":
            self.cost_usd = coerce_float_value(payload.get("cumulative_usd"), default=self.cost_usd)
            self.token_count = coerce_int_value(
                payload.get("cumulative_tokens"), default=self.token_count
            )
        elif event_type == "agent.completed":
            self._take_totals(payload)
            reading = read_completion(
                self.role,
                self.final_message,
                transcript="\n\n".join(self.message_fragments),
                task_criteria=self.task_criteria,
                commands=[*self.earlier_commands, *self.commands.commands],
                test_command=self.test_command,
            )
            self.outcome, self.detail, self.record = reading.outcome, reading.detail, reading.record
            self.final_status = "completed"
        elif event_type == "agent.session":
            self.session_id = optional_string(payload.get("session_id")) or self.session_id
            if self.session_id != self.resumed_session_id:
                # Not the session this run was started to resume.
                self.earlier_commands = []
        elif event_type == "agent.killed":
            gate_type = optional_string(payload.get("gate_type")) or "gate"
            self.final_status = "timeout" if gate_type == "time" else "killed"
            self.outcome = "error"
            # A limit the project set, not the step's own work (ADR-0041): the
            # task blocks for a person rather than moving up a model.
            self.failure_type = "gate"
            self.detail = optional_string(payload.get("reason")) or "Agent run was killed by a gate."
            # A backend that stops a run at its budget reports what the run
            # cost; a kill must not erase that from the books.
            self._take_totals(payload)
        elif event_type == "agent.error":
            self._take_totals(payload)
            self.final_status = "failed"
            self.failure_type = _failure_type_for_error(payload)
            self.retry_after = optional_string(payload.get("retry_after"))
            self.detail = (
                optional_string(payload.get("error"))
                or "\n\n".join(self.message_fragments)
                or "Agent execution failed."
            )

    def _take_totals(self, payload: Mapping[str, Any]) -> None:
        """The session, cost, tokens and duration a terminal event reports."""

        self.session_id = optional_string(payload.get("session_id")) or self.session_id
        self.cost_usd = coerce_float_value(payload.get("cost_usd"), default=self.cost_usd)
        self.session_cost_usd = _reported_session_cost(payload, self.session_cost_usd)
        self.token_count = coerce_int_value(payload.get("token_count"), default=self.token_count)
        self.token_usage = TokenUsage.from_mapping(payload.get("token_usage")) or self.token_usage
        self.duration_ms = coerce_int_value(payload.get("duration_ms"), default=self.duration_ms)

    def result(self, *, model: str | None, events_streamed: bool) -> AgentExecutionResult:
        detail = self.detail or "\n\n".join(self.message_fragments).strip()
        if not detail:
            detail = "Agent execution finished without output."
        # Each agent.infra_error means run_with_retry aborted an attempt and
        # replayed the step; surface that as the run's retry count so partial
        # duplicate transcripts are diagnosable.
        infra_retry_count = sum(
            1 for record in self.events if record.event_type == "agent.infra_error"
        )
        return AgentExecutionResult(
            outcome=self.outcome,
            detail=detail,
            status=self.final_status,
            session_id=self.session_id,
            cost_usd=self.cost_usd + self.aborted_cost_usd,
            session_cost_usd=self.session_cost_usd,
            token_count=self.token_count,
            token_usage=self.token_usage,
            duration_ms=self.duration_ms,
            model=model,
            events=tuple(self.events),
            events_streamed=events_streamed,
            retry_count=infra_retry_count,
            failure_type=self.failure_type,
            retry_after=self.retry_after,
            record=self.record,
        )

def _reported_session_cost(payload: Mapping[str, Any], current: float | None) -> float | None:
    """The session's running total a terminal event carries, if it carries one."""

    reported = payload.get("session_cost_usd")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool):
        return float(reported)
    return current


def _failure_type_for_error(payload: Mapping[str, Any]) -> str:
    """Classify an ``agent.error`` payload for ``Run.failure_type``."""

    if payload.get("quota_exhausted"):
        return "quota"
    if payload.get("preflight_failed"):
        return "preflight"
    if payload.get("retries_exhausted") or payload.get("worker_lost"):
        return "infrastructure"
    return "agent"

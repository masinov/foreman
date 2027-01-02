"""Reading what CI said of the default branch, beside the engine and never in its way.

A project's resident engine starts one :class:`CiWatch`: a thread with a
store of its own. Every few seconds it looks at the commit the remote has the
default branch at, which git knows without asking anybody. Only while a
commit it saw has no final result is the forge asked, as seldom as the
allowance says, which every project and engine of the server share. What the
forge says is recorded, a failure is told to a person once, and a later pass
ends it. The engine waits for none of this, and nothing that goes wrong here
reaches it.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from ..domain.ci import (
    CI_FAILED,
    CI_FAILED_EVENT,
    CI_PASSED_EVENT,
    CI_UNREAD,
    FAILED,
    FAILED_AT_THE_LATEST,
    FIRST_LOOK_AFTER,
    JOBS_KEPT,
    NO_RESULT,
    PASSED,
    RETRY_NOT_THERE,
    TELL_UNREAD_AFTER,
    WAITING,
    CiCommit,
    CiJob,
    CiReading,
    CiRun,
    judge,
    look_again_after,
    moment,
    names_of,
    red_since,
    retry_after,
)
from ..domain.models import Event, Project
from ..forge import CiReader, ForgeError, ForgeRepository, GitHub, Listing
from ..forge.github import is_a_token
from ..forge.reading import MOVED, NOT_THERE, REFUSED
from ..history.logs import get_logger, log_event
from ..history.records import ENGINE_ROLE, RunRecords, new_id
from ..notifications.delivery import NotificationDeliveryWorker, NotificationDispatcher
from ..notifications.policy import resolve_notification_policy
from ..store import ForemanStore
from .ci_source import CiSource, ci_source, keep_tokens_from_children

#: How often the thread looks at the repository. Nothing leaves the server for it.
TICK_SECONDS = 15.0
#: How long a stop waits for the thread. A request under way is left to end with the process.
STOP_SECONDS = 1.0

#: The requests Foreman sends a forge in an hour, over every project of the
#: server. GitHub allows 60 without a token, counted by the server's address,
#: which other programs on it use too; and 5,000 with one.
REQUESTS_AN_HOUR = 50
REQUESTS_AN_HOUR_WITH_A_TOKEN = 1000
#: After a person was told that CI cannot be read for want of a right, it is tried this often.
RETRY_ONCE_TOLD = timedelta(hours=1)
#: The commits whose result may still change: their failed jobs can be run again.
COMMITS_READ_AGAIN = 50

_LOGGER = get_logger("ci")

#: Makes the reader of a repository, with its token where there is one.
MakeReader = Callable[[ForgeRepository, str | None], CiReader]


class _NotYet(Exception):
    """The allowance is used up until ``at``."""

    def __init__(self, at: datetime) -> None:
        super().__init__()
        self.at = at


class CiWatch:
    """Reads CI for one project, on a thread of its own (:meth:`start`), one :meth:`look` at a time."""

    def __init__(
        self,
        location: str,
        project_id: str,
        *,
        reader: MakeReader | None = None,
        environ: Mapping[str, str] | None = None,
        utc_now: Callable[[], datetime] | None = None,
        tick_seconds: float = TICK_SECONDS,
        open_store: Callable[[], ForemanStore] | None = None,
        deliver: Callable[[ForemanStore], NotificationDeliveryWorker] | None = None,
    ) -> None:
        self.project_id = project_id
        self._reader = reader or (lambda repository, token: GitHub(repository, token=token))
        self._environ = environ if environ is not None else os.environ
        self._utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        self._tick = tick_seconds
        self._open_store = open_store or (lambda: ForemanStore(location))
        self._deliver = deliver or NotificationDeliveryWorker
        #: A notice of this thread's is still to be sent.
        self._to_send = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ── the thread ───────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"foreman-ci-{self.project_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the thread. It is not waited for while a forge keeps it: it ends with the process."""

        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=STOP_SECONDS)

    def _run(self) -> None:
        store: ForemanStore | None = None
        failures = 0
        while True:
            try:
                store = store or self._open_store()
                self.look(store)
                self._send(store)
                failures = 0
            except Exception as exc:  # noqa: BLE001 - said, and looked at again; the engine is not concerned
                failures += 1
                # The kind of error alone: what it says is not ours to vouch for.
                log_event(
                    _LOGGER, "ci.look_failed", level=logging.WARNING if failures == 1 else logging.DEBUG,
                    project_id=self.project_id, reason=type(exc).__name__, attempt=failures,
                )
                store = _closed(store)
            if self._stop.wait(self._tick):
                _closed(store)
                return

    def _send(self, store: ForemanStore) -> None:
        """Send the notice this thread queued: the engine sends between its passes, and one may last hours."""

        if self._to_send:
            sent = self._deliver(store).drain(self.project_id)
            self._to_send = sent.retrying > 0

    # ── one look ─────────────────────────────────────────────────────────

    def look(self, store: ForemanStore) -> None:
        """See what was pushed, ask the forge if a commit has no result yet and it is time, and tell what failed."""

        if store.is_copy():
            return
        project = store.get_project(self.project_id)
        if project is None:
            return
        keep_tokens_from_children(store)
        source = ci_source(project)
        if source.repository is None:
            return
        reading = self._reading_of(store, source)
        self._note_what_was_pushed(store, source, reading)
        if self._is_time(store, source, reading):
            self._read(store, source, reading)
        self._tell_failures(store, project)

    def _reading_of(self, store: ForemanStore, source: CiSource) -> CiReading:
        """How reading goes; it begins anew for another repository or another token."""

        found = store.get_ci_reading(self.project_id)
        if found is not None and (found.source, found.token_env) == (str(source.repository), source.token_env):
            return found
        return CiReading(self.project_id, str(source.repository), source.token_env)

    def _note_what_was_pushed(self, store: ForemanStore, source: CiSource, reading: CiReading) -> None:
        pushed = source.pushed()
        if pushed is None or store.get_ci_commit(self.project_id, pushed) is not None:
            return
        now = self._utc_now()
        first_ever = not store.list_ci_commits(self.project_id, limit=1)
        others_wait = bool(self._waiting(store, source))
        store.note_ci_commit(self.project_id, pushed, branch=source.branch, source=str(source.repository), at=now)
        # The first commit ever seen was pushed before anybody looked, so it is
        # asked about at once. A forge that fails is asked no sooner for a push.
        if first_ever or reading.failing_since is not None:
            return
        first_look = (now + FIRST_LOOK_AFTER).isoformat()
        if not others_wait or (reading.next_at is not None and moment(reading.next_at) > moment(first_look)):
            reading.next_at = first_look
            store.save_ci_reading(reading)

    def _waiting(self, store: ForemanStore, source: CiSource) -> list[CiCommit]:
        return store.ci_commits_waiting_for_a_result(
            self.project_id, branch=source.branch, source=str(source.repository)
        )

    def _is_time(self, store: ForemanStore, source: CiSource, reading: CiReading) -> bool:
        if reading.next_at is not None and moment(reading.next_at) > self._utc_now():
            return False
        return bool(self._waiting(store, source))

    def _read(self, store: ForemanStore, source: CiSource, reading: CiReading) -> None:
        """Ask the forge, record what it says, and when to ask again."""

        try:
            self._ask_and_record(store, source)
        except _NotYet as later:
            reading.next_at = later.at.isoformat()
            store.save_ci_reading(reading)
            return
        except ForgeError as error:
            self._could_not_read(store, source, reading, error)
            return
        now = self._utc_now()
        waiting = self._waiting(store, source)
        again = look_again_after(now - moment(waiting[-1].seen_at), with_token=bool(source.token_env)) if waiting else None
        store.save_ci_reading(
            CiReading(
                self.project_id, reading.source, reading.token_env, read_at=now.isoformat(),
                next_at=(now + again).isoformat() if again is not None else None,
            )
        )

    def _ask_and_record(self, store: ForemanStore, source: CiSource) -> None:
        assert source.repository is not None
        reader = self._reader(source.repository, self._token(source))
        with self._one_request(store, source, reader):
            listing = reader.pushed_runs(source.branch)
        runs: dict[str, list[CiRun]] = {}
        for run in listing.runs:
            runs.setdefault(run.commit, []).append(run)
        # The first one seen first, so that a failure is on record before the pass that ends it.
        for commit in reversed(store.list_ci_commits(self.project_id, limit=COMMITS_READ_AGAIN)):
            if commit.source != str(source.repository) or commit.branch != source.branch or commit.state == PASSED:
                continue
            of_commit = runs.get(commit.commit, [])
            if commit.state != WAITING and not of_commit:
                continue
            now = self._utc_now()
            age = now - moment(commit.seen_at)
            verdict = judge(of_commit, age=age, all_listed=_reaches(listing, commit))
            if verdict is None or verdict.state == commit.state or (commit.state, verdict.state) == (FAILED, NO_RESULT):
                continue
            jobs = self._failed_jobs(store, source, reader, verdict.failed, age=age)
            self._record(store, source, commit, state=verdict.state, detail=verdict.detail, jobs=jobs)

    def _failed_jobs(
        self, store: ForemanStore, source: CiSource, reader: CiReader, failed: Sequence[CiRun], *, age: timedelta
    ) -> list[CiJob]:
        """The jobs that failed, by name. A run that names none, or will not say for an hour, stands for its jobs."""

        jobs: list[CiJob] = []
        for run in failed:
            if len(jobs) >= JOBS_KEPT:
                break
            named: Sequence[CiJob] = ()
            try:
                with self._one_request(store, source, reader):
                    named = reader.failed_jobs(run)
            except ForgeError:
                if age < FAILED_AT_THE_LATEST:
                    raise
            jobs.extend(named or [CiJob(run.name, run.url)])
        return jobs[:JOBS_KEPT]

    def _token(self, source: CiSource) -> str | None:
        """The token from the server's environment; it goes into the reader and nowhere else."""

        if not source.token_env:
            return None
        token = self._environ.get(source.token_env, "").strip()
        if not token:
            raise ForgeError(REFUSED, f"The variable {source.token_env} is not set where the engine runs.")
        if not is_a_token(token):
            raise ForgeError(REFUSED, f"What the variable {source.token_env} holds is not a token.")
        return token

    @contextmanager
    def _one_request(self, store: ForemanStore, source: CiSource, reader: CiReader) -> Iterator[None]:
        """One request, counted before it is sent, whatever becomes of it."""

        assert source.repository is not None
        host = source.repository.host
        name = f"{host} with {source.token_env}" if source.token_env else host
        limit = REQUESTS_AN_HOUR_WITH_A_TOKEN if source.token_env else REQUESTS_AN_HOUR
        later = store.claim_forge_request(name, limit=limit, at=self._utc_now())
        if later is not None:
            raise _NotYet(later)
        try:
            yield
        finally:
            if reader.closed_until is not None:
                store.close_forge_allowance(name, reader.closed_until)

    # ── what came of it ──────────────────────────────────────────────────

    def _record(
        self, store: ForemanStore, source: CiSource, commit: CiCommit, *, state: str, detail: str, jobs: Sequence[CiJob]
    ) -> None:
        """Keep a commit's result, and put a failure and the pass that ends one on the project's record."""

        tasks = store.tasks_merged_as(self.project_id, source.came_with(commit.commit, commit.previous))
        event: Event | None = None
        about: dict[str, Any] = {"commit": commit.commit, "branch": commit.branch, "task_ids": tasks}
        with store.atomic():
            ended = store.settle_ci_commit(
                self.project_id, commit.commit, state=state, detail=detail, jobs=jobs, task_ids=tasks, at=self._utc_now()
            )
            if state == FAILED:
                event = self._event(CI_FAILED_EVENT, {**about, "jobs": [job.as_dict() for job in jobs], "reason": names_of(jobs)})
            elif ended:
                event = self._event(CI_PASSED_EVENT, {**about, "failed_at": [item.commit for item in ended]})
            if event is not None:
                store.save_event(event)
        if event is not None:
            self._records(store).announce(event)

    def _tell_failures(self, store: ForemanStore, project: Project) -> None:
        """One notice for each commit CI failed on, unless a later one has passed since."""

        for failure in store.ci_failures_to_tell(self.project_id):
            tasks = [task for task in map(store.get_task, failure.task_ids) if task is not None]
            first = red_since(store.list_ci_commits(self.project_id, limit=200), failure)
            event = self._event(
                "engine.attention_needed",
                {
                    "trigger": CI_FAILED,
                    "task_id": None,
                    "reason": failure_sentence(failure, [task.task_key or task.title for task in tasks], first),
                    "notify": resolve_notification_policy(project),
                    "commit": failure.commit,
                    "branch": failure.branch,
                    "tasks": [{"id": task.id, "key": task.task_key, "title": task.title} for task in tasks],
                    "jobs": [job.as_dict() for job in failure.jobs],
                    "red_since": first.commit if first is not None else None,
                },
            )
            with store.atomic():
                told = store.claim_ci_notice(self.project_id, failure.commit, at=self._utc_now())
                if told:
                    store.save_event(event)
            if told:
                self._records(store).announce(event)
                self._to_send = True

    def _could_not_read(self, store: ForemanStore, source: CiSource, reading: CiReading, error: ForgeError) -> None:
        """Keep why, ask again later, and tell a person once it has gone on for an hour.

        A repository that was never read and is not there without a token is
        most likely a private one: the settings say so, and nobody is told.
        """

        now = self._utc_now()
        reading.failing_since = reading.failing_since or now.isoformat()
        reading.failures += 1
        reading.problem = str(error)
        if error.kind == NOT_THERE and not source.token_env:
            reading.problem += " A private repository is read with a token (the setting ci_token_env)."
        expected = error.kind == NOT_THERE and not source.token_env and reading.read_at is None
        wait = RETRY_NOT_THERE if expected else retry_after(reading.failures)
        event: Event | None = None
        if not expected and reading.told_at is None and now - moment(reading.failing_since) >= TELL_UNREAD_AFTER:
            reading.told_at = now.isoformat()
            event = self._event(
                "engine.attention_needed",
                {
                    "trigger": CI_UNREAD,
                    "task_id": None,
                    "reason": f"Since {reading.failing_since[:16].replace('T', ' ')} UTC: {reading.problem}",
                    "notify": resolve_notification_policy(source.project),
                    "branch": source.branch,
                    "repository": reading.source,
                },
            )
        if reading.told_at is not None and error.kind in (MOVED, NOT_THERE, REFUSED):
            wait = max(wait, RETRY_ONCE_TOLD)
        next_at = now + wait
        reading.next_at = (max(next_at, error.not_before) if error.not_before else next_at).isoformat()
        with store.atomic():
            store.save_ci_reading(reading)
            if event is not None:
                store.save_event(event)
        log_event(
            _LOGGER, "ci.not_read", level=logging.INFO if reading.failures == 1 else logging.DEBUG,
            project_id=self.project_id, reason=reading.problem, attempt=reading.failures,
        )
        if event is not None:
            self._records(store).announce(event)
            self._to_send = True

    def _event(self, event_type: str, payload: dict[str, Any]) -> Event:
        return Event(
            id=new_id("event"), run_id=None, task_id=None, project_id=self.project_id,
            event_type=event_type, role_id=ENGINE_ROLE, timestamp=self._utc_now().isoformat(), payload=payload,
        )

    def _records(self, store: ForemanStore) -> RunRecords:
        return RunRecords(store, NotificationDispatcher(store, utc_now=self._utc_now))


def failure_sentence(failure: CiCommit, tasks: Sequence[str], first: CiCommit | None) -> str:
    """A failure in a sentence: the commit, what it was merged with, the jobs, and since when CI fails."""

    merged = f", merged with {' and '.join(tasks)}" if tasks else ""
    since = f" It has failed since {first.commit[:7]}." if first is not None else ""
    return f"CI failed on {failure.branch} at {failure.commit[:7]}{merged}: {names_of(failure.jobs)}.{since}"


def _reaches(listing: Listing, commit: CiCommit) -> bool:
    """Whether the forge's list goes back far enough to hold every run of the commit."""

    if not listing.cut:
        return True
    return any(run.created_at < moment(commit.seen_at) for run in listing.runs)


def _closed(store: ForemanStore | None) -> None:
    """Close a store that may be broken; None, which is what there is then."""

    if store is not None:
        try:
            store.close()
        except Exception:  # noqa: BLE001 - it is given up either way
            pass

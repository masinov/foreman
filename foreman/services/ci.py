"""What CI says of a project's default branch, as the dashboard, the API and the command line show it.

Everything here is read from the record and the repository: nothing asks a
forge (``foreman.engine.ci_watch`` does). What is not known is said to be not
known: a branch is called passing only when CI passed on the very commit the
remote has it at.
"""

from __future__ import annotations

from typing import Any

from ..domain.ci import FAILED, NO_RESULT, PASSED, WAITING, CiCommit, CiReading, names_of, red_since
from ..domain.models import Project
from ..engine.ci_source import CiSource, ci_source
from ..mutations import MutationError
from ..store import ForemanStore
from .base import Service
from .errors import InvalidRequestError

#: Said beside the states of a commit: CI is not read, or could not be.
NOT_READ = "not_read"

#: How many of the last commits are shown when nobody says.
COMMITS_SHOWN = 10
#: How far back to look for the commit CI has failed since.
_LOOKED_BACK = 200


class CiService(Service):
    """CI of the default branch, for a person's page or terminal."""

    def read(self, project_id: str, *, limit: int = COMMITS_SHOWN) -> dict[str, Any]:
        return read_ci(self.store, self._require_project(project_id), limit=limit)

    def put_aside(self, project_id: str, *, commit: str | None = None, reason: str | None = None) -> dict[str, Any]:
        """Put the failures that wait aside, up to the commit the person saw."""

        project = self._require_project(project_id)
        try:
            self._mutations().put_ci_aside(project, commit=commit, reason=reason)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return read_ci(self.store, project)


def ci_status(store: ForemanStore, project: Project) -> dict[str, Any]:
    """``{state, words, reads, source, token_env, why, read_at, commit}``: whether CI passes, in a sentence.

    ``state`` is ``passed``, ``failed``, ``waiting``, ``none`` (CI gave no
    result) or ``not_read``, and ``why`` is set when it is not read.
    """

    source = ci_source(project)
    reading = _reading_of(store, project, source)
    state, words, why, commit = _said(store, source, reading)
    return {
        "branch": source.branch,
        "state": state,
        "words": words,
        "on": source.on,
        # Whether CI is read at all, and if not why.
        "reads": source.repository is not None,
        "why": why,
        "source": str(source.repository) if source.repository is not None else None,
        "token_env": source.token_env or None,
        "read_at": reading.read_at if reading is not None else None,
        "failing_since": reading.failing_since if reading is not None else None,
        "commit": serialize_commit(store, commit) if commit is not None else None,
    }


def read_ci(store: ForemanStore, project: Project, *, limit: int = COMMITS_SHOWN) -> dict[str, Any]:
    """:func:`ci_status`, with the failures that wait for a person and the last commits, newest first."""

    waiting = store.ci_failures_waiting([project.id]).get(project.id, [])
    return {
        "project_id": project.id,
        **ci_status(store, project),
        "waiting": [serialize_commit(store, item) for item in waiting],
        "commits": [serialize_commit(store, item) for item in store.list_ci_commits(project.id, limit=limit)],
    }


def serialize_commit(store: ForemanStore, item: CiCommit) -> dict[str, Any]:
    """One commit and what CI said of it. The names of its jobs are text from outside."""

    tasks = [task for task in map(store.get_task, item.task_ids) if task is not None]
    return {
        "commit": item.commit,
        "branch": item.branch,
        "state": item.state,
        "detail": item.detail or None,
        "seen_at": item.seen_at,
        "settled_at": item.settled_at,
        "jobs": [job.as_dict() for job in item.jobs],
        "tasks": [{"id": task.id, "task_key": task.task_key, "title": task.title} for task in tasks],
        "green_at": item.green_at,
        "green_commit": item.green_commit,
        "aside_at": item.aside_at,
        "aside_by": item.aside_by,
        "aside_reason": item.aside_reason,
        "waits": item.waits,
    }


def waiting_failure(store: ForemanStore, failures: list[CiCommit]) -> dict[str, Any]:
    """What a project's line in Needs you says: the last failure, and since which commit CI fails."""

    last = failures[0]
    first = red_since(store.list_ci_commits(last.project_id, limit=_LOOKED_BACK), last)
    return {**serialize_commit(store, last), "red_since": first.commit if first is not None else None}


def _reading_of(store: ForemanStore, project: Project, source: CiSource) -> CiReading | None:
    """How reading goes, if it is of the repository and the token the project names now."""

    reading = store.get_ci_reading(project.id)
    if reading is None or (reading.source, reading.token_env) != (str(source.repository), source.token_env):
        return None
    return reading


def _said(
    store: ForemanStore, source: CiSource, reading: CiReading | None
) -> tuple[str, str, str | None, CiCommit | None]:
    """The state, the sentence, why CI is not read, and the commit it is about."""

    branch = source.branch
    if source.repository is None:
        return NOT_READ, f"CI of {branch} is not read: {source.why_not}.", source.why_not, None
    seen = next(
        (
            item
            for item in store.list_ci_commits(source.project.id, limit=1)
            if (item.branch, item.source) == (branch, str(source.repository))
        ),
        None,
    )
    pushed = source.pushed()
    if seen is None or (pushed is not None and pushed != seen.commit):
        if pushed is None:
            return WAITING, f"CI of {branch} is not known: nothing was pushed to {source.remote} yet.", None, None
        return WAITING, f"CI of {branch} is not known yet for {pushed[:7]}: the project's engine reads it while it runs.", None, None
    short = seen.commit[:7]
    if seen.state == WAITING:
        if reading is not None and reading.failing_since is not None:
            why = reading.problem.rstrip(".")
            return NOT_READ, f"CI of {branch} could not be read for {short}: {why}.", why, seen
        return WAITING, f"CI has no result yet for {short}, pushed to {branch}.", None, seen
    if seen.state == PASSED:
        return PASSED, f"CI passed on {branch} at {short}.", None, seen
    if seen.state == FAILED:
        return FAILED, f"CI failed on {branch} at {short}: {names_of(seen.jobs)}.", None, seen
    assert seen.state == NO_RESULT
    return NO_RESULT, f"CI gave no result for {short} on {branch}. {seen.detail}", None, seen


__all__ = ["COMMITS_SHOWN", "NOT_READ", "CiService", "ci_status", "read_ci", "serialize_commit", "waiting_failure"]

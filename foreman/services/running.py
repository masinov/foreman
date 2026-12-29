"""What a task's step does now, on which worker and since when, and the backend a waiting one waits for."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from ..domain.models import Run
from ..engine.control import describe_engine
from ..store import ForemanStore

#: What a list says a running step does now: the agent's own words, or the file
#: it wrote. A command is often a whole script, and says little in a line.
TOLD_EVENTS = ("agent.message", "agent.file_change")

#: The most of the agent's words a list is given: it shows one line of them.
TOLD_CAP = 300

#: The most of an agent's last message a page is given: it shows a few lines and opens to the rest.
SAID_CAP = 4000

#: A task's working copy, which the path an agent's tool names may begin with.
_WORKING_COPY = re.compile(r"^.*/\.foreman/worktrees/[^/]+/")


def told_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """The last thing a running step did, as a list row is given it: ``{kind, text | tool, path}``, the path in the repository."""

    payload = json.loads(event["payload_json"] or "{}")
    if event["event_type"] == "agent.message":
        return {"kind": "agent.message", "text": str(payload.get("text") or "").strip()[:TOLD_CAP]}
    path = payload.get("path")
    return {
        "kind": event["event_type"],
        "tool": payload.get("tool"),
        "path": _WORKING_COPY.sub("", path) if isinstance(path, str) else None,
    }


def said_event(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """An agent's message whole, up to a cap, and when it was said: ``{text, at}``; None for an empty one."""

    text = str(json.loads(event["payload_json"] or "{}").get("text") or "").strip()
    if not text:
        return None
    return {"text": text if len(text) <= SAID_CAP else f"{text[:SAID_CAP].rstrip()}…", "at": event["timestamp"]}


def now_running(
    store: ForemanStore, running: dict[str | None, Run], *, told: bool = True
) -> dict[str | None, dict[str, Any]]:
    """The steps that run, by task id: ``{role, started_at, worker, worker_seen_at, queued, last, said}``.

    ``worker_seen_at`` is when the worker it runs on was last heard from.
    ``queued`` is a step sent to a worker that none has taken yet:
    ``{worker, since}``, the one worker that may take it, or None for any.
    ``last`` is the last thing the step did, and ``said`` its agent's last
    message, which stays while the agent goes on to write files. Without
    ``told`` neither is read, nor in the answer: a list of every project says
    where a step runs, not what its agent says.
    """

    if not running:
        return {}
    workers = {worker.id: worker for worker in store.list_workers()}
    on = {step.task_id: workers.get(step.worker_id or "") for step in store.running_worker_steps()}
    project_ids = {run.project_id for run in running.values()}
    queued = {
        step.task_id: step
        for project_id in project_ids
        for step in store.waiting_worker_steps(project_id)
        if step.task_id not in on
    }
    run_ids = [run.id for run in running.values()]
    last = store.latest_run_events(run_ids, TOLD_EVENTS) if told else {}
    said = store.latest_run_events(run_ids, ("agent.message",)) if told else {}
    shown: dict[str | None, dict[str, Any]] = {}
    for task_id, run in running.items():
        worker, sent = on.get(task_id), queued.get(task_id)
        pinned = workers.get(sent.pinned_worker_id or "") if sent is not None else None
        shown[task_id] = {
            "role": run.role_id,
            "started_at": run.started_at or run.created_at,
            "worker": worker.name if worker is not None else None,
            "worker_seen_at": worker.last_seen_at if worker is not None else None,
            "queued": {"worker": pinned.name if pinned else None, "since": sent.created_at} if sent else None,
        }
        if told:
            event, message = last.get(run.id), said.get(run.id)
            shown[task_id]["last"] = told_event(event) if event else None
            shown[task_id]["said"] = said_event(message) if message else None
    return shown


def backend_waits(store: ForemanStore, project_id: str, *, now: datetime) -> dict[str, dict[str, Any]]:
    """The tasks whose next step needs a backend whose usage window is spent, by id: ``{backend, until}``."""

    return {
        step.task.id: {"backend": step.backend, "until": step.wait.until_at}
        for step in describe_engine(store, project_id, now=now).waiting_steps
    }

"""What a notice says: what waits, why, and what answers it.

A notice is read by a person in a chat or a mail, away from Foreman. It is
only useful if it says, by itself, three things: which task (or sprint) waits,
the reason it waits, and the command or dashboard page that moves it on
(FOR-230). This module turns one announceable event into those three, and into
the plain text a receiver can show as it is.

The moments, and what answers each:

- a task the engine blocked (``engine.attention_needed``, a task's trigger):
  ``foreman task unblock <key>``, or the task's page;
- a task waiting at a human gate (``workflow.paused``, ``human_gate``):
  ``foreman approve <key>`` (or ``foreman deny <key>``), or the task's page;
- a question to a person (``workflow.paused``, ``question``):
  ``foreman task answer <key> --option N``, or the task's page;
- a sprint with no task left to run (``engine.attention_needed``,
  ``sprint_resolved``): ``foreman sprint complete <sprint>`` and the sprint's
  page while it is still open; once Foreman finished it and found no next
  sprint, ``foreman sprint add <project>`` and the project's page;
- work filed for triage (``triage``): ``foreman backlog list <project>``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping

from ..domain.models import Event, Project, Sprint, Task

#: Where the dashboard is, so a notice can carry a link that opens. The same
#: variable the CLI reads for the server's address. Without it a notice names
#: the page's path, which is still the page to open.
DASHBOARD_URL_ENV = "FOREMAN_DASHBOARD_URL"


@dataclass(frozen=True, slots=True)
class Notice:
    """The words of one notice."""

    #: ``task_blocked``, ``human_gate``, ``question``, ``sprint_resolved``,
    #: ``triage``, ``task_completed`` or ``test``: what kind of moment this is.
    moment: str
    #: The one-line headline: what waits.
    headline: str
    #: Why it waits, or None when nothing says.
    reason: str | None
    #: The command that answers it, or None when no command does.
    command: str | None
    #: The dashboard page's path.
    page: str
    #: The page's full address, when the dashboard's address is known.
    url: str | None

    def text(self) -> str:
        """The notice as plain text, a receiver shows as it is."""

        lines = [self.headline]
        if self.reason:
            lines.append(f"Reason: {self.reason}")
        answer = [part for part in (self.command, self.url or self.page) if part]
        if answer:
            lines.append("Answer: " + ", or ".join(answer))
        return "\n".join(lines)

    def as_payload(self) -> dict[str, Any]:
        return {
            "moment": self.moment,
            "reason": self.reason,
            "answer": {"command": self.command, "page": self.page, "url": self.url},
            "text": self.text(),
        }


def dashboard_base_url(environ: Mapping[str, str] | None = None) -> str | None:
    """The dashboard's address from the environment, or None."""

    value = (environ if environ is not None else os.environ).get(DASHBOARD_URL_ENV, "")
    value = value.strip().rstrip("/")
    return value or None


def notice_for(
    *,
    event: Event,
    project: Project,
    task: Task | None,
    sprint: Sprint | None = None,
    base_url: str | None = None,
) -> Notice:
    """Say what one announceable event is about, why, and what answers it."""

    payload = event.payload or {}
    trigger = str(payload.get("trigger") or "")
    if event.event_type == "workflow.paused":
        return _paused(payload, project, task, base_url)
    if event.event_type == "notification.test":
        return _with_page(
            "test",
            f"Test notice from Foreman: {project.name}",
            None,
            None,
            f"/dashboard/projects/{project.id}",
            base_url,
        )
    if event.event_type == "task.completed":
        return _with_page(
            "task_completed",
            f"Done: {_name(task, project)}",
            None,
            None,
            _task_page(task, project),
            base_url,
        )
    if trigger == "sprint_resolved":
        return _sprint(project, sprint, payload, base_url)
    if trigger == "triage":
        return _with_page(
            "triage",
            f"Filed work waits for triage: {_name(task, project)}",
            None,
            f"foreman backlog list {project.id}",
            _task_page(task, project),
            base_url,
        )
    reason = _text(payload.get("reason")) or (_text(task.blocked_reason) if task else None)
    ref = _ref(task)
    return _with_page(
        "task_blocked",
        f"Blocked: {_name(task, project)}",
        reason,
        f"foreman task unblock {ref}" if ref else None,
        _task_page(task, project),
        base_url,
    )


def _paused(
    payload: Mapping[str, Any], project: Project, task: Task | None, base_url: str | None
) -> Notice:
    ref = _ref(task)
    step = _text(payload.get("step"))
    if payload.get("reason") == "question":
        question = _text(payload.get("question"))
        return _with_page(
            "question",
            f"A question waits for an answer: {_name(task, project)}",
            question or "An agent asked a question; the task page shows it.",
            f"foreman task answer {ref} --option N" if ref else None,
            _task_page(task, project),
            base_url,
        )
    at = f" at {step}" if step else ""
    return _with_page(
        "human_gate",
        f"Waiting for a decision{at}: {_name(task, project)}",
        (_text(task.blocked_reason) if task else None) or "Awaiting human approval",
        f"foreman approve {ref} (or foreman deny {ref})" if ref else None,
        _task_page(task, project),
        base_url,
    )


def _sprint(
    project: Project, sprint: Sprint | None, payload: Mapping[str, Any], base_url: str | None
) -> Notice:
    title = sprint.title if sprint is not None else _text(payload.get("sprint_id")) or "a sprint"
    sprint_id = sprint.id if sprint is not None else _text(payload.get("sprint_id"))
    if sprint is not None and sprint.status == "completed":
        # Foreman finished it and found no next sprint: the work is out.
        return _with_page(
            "sprint_resolved",
            f"Sprint finished, and no sprint follows: {title}",
            "Every task of the sprint is done or cancelled, and no sprint is planned next.",
            f'foreman sprint add {project.id} --title "..." --goal "..."',
            f"/dashboard/projects/{project.id}",
            base_url,
        )
    return _with_page(
        "sprint_resolved",
        f"Sprint has no task left to run: {title}",
        "Every task of the sprint is done or cancelled; finishing it is a person's move.",
        f"foreman sprint complete {sprint_id}" if sprint_id else None,
        f"/dashboard/sprints/{sprint_id}" if sprint_id else f"/dashboard/projects/{project.id}",
        base_url,
    )


def _with_page(
    moment: str,
    headline: str,
    reason: str | None,
    command: str | None,
    page: str,
    base_url: str | None,
) -> Notice:
    return Notice(
        moment=moment,
        headline=headline,
        reason=reason,
        command=command,
        page=page,
        url=f"{base_url}{page}" if base_url else None,
    )


def _task_page(task: Task | None, project: Project) -> str:
    return f"/dashboard/tasks/{task.id}" if task is not None else f"/dashboard/projects/{project.id}"


def _ref(task: Task | None) -> str | None:
    if task is None:
        return None
    return task.task_key or task.id


def _name(task: Task | None, project: Project) -> str:
    if task is None:
        return project.name
    return f"{task.task_key} {task.title}" if task.task_key else task.title


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None

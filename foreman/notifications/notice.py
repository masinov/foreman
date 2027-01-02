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
  ``foreman task answer <key> --option <1-n>`` when the question has options,
  ``foreman task answer <key> --text "..."`` when it has none, or the task's
  page;
- a sprint with no task left to run (``engine.attention_needed``,
  ``sprint_resolved``): ``foreman sprint complete <sprint>`` and the sprint's
  page while it is still open; once Foreman finished it and found no next
  sprint, ``foreman sprint add <project>`` and the project's page;
- Foreman's own code changed and the engine cannot start with it
  (``new_code_refused``): ``foreman serve <project> --check`` says what is in
  the way, and the project's page;
- a stored role or workflow cannot be used, so nothing runs for the project
  (``definitions_unusable``): ``foreman engine status <project>`` says which
  and why, and the project's settings page, where it is corrected;
- the project spent what it may in a day while the manager is in charge
  (``day_limit``): ``foreman manager change <project> --daily-limit <dollars>``
  raises it, and the project's page;
- CI failed on a commit of the default branch (``ci_failed``):
  ``foreman ci aside <project>`` puts it aside, and the project's page; a
  later pass ends it by itself;
- CI of the default branch could not be read for an hour (``ci_unread``):
  ``foreman ci show <project>`` says why, and the project's settings;
- work filed for triage (``triage``): ``foreman backlog list <project>``.

A notice leaves Foreman for a chat or a mail, so no free text reaches one as
it was written (FOR-235): a block's reason may be a step's whole error, a
stack trace or a test's output, and a question is an agent's words. Each goes
through :func:`safe_text`, which hides what reads as a secret (a database
address's password, an address's login, a named or recognisable token) and
cuts a long text, saying where the whole of it is (``foreman task show``).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Mapping

from ..domain.ci import outside_text
from ..domain.models import Event, Project, Sprint, Task
from ..store.addresses import HIDDEN, redact_text

#: Where the dashboard is, so a notice can carry a link that opens. The same
#: variable the CLI reads for the server's address. Without it a notice names
#: the page's path, which is still the page to open.
DASHBOARD_URL_ENV = "FOREMAN_DASHBOARD_URL"


#: The most characters of one free text a notice carries. A reason is read in
#: a chat line; the whole of it is on the task.
TEXT_LIMIT = 300

#: ``scheme://user:password@host``: the login of any address.
_URL_LOGIN = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^\s/@:]*:[^\s/@]*@")
#: ``Authorization: Bearer ...`` and the like.
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/\-]{8,}=*")
#: ``password=...``, ``API_TOKEN: ...``: a value under a name that says secret.
_NAMED_SECRET = re.compile(
    r"(?i)\b([a-z0-9_.\-]*(?:password|passwd|secret|token|api[_\-]?key|access[_\-]?key)"
    r"[a-z0-9_.\-]*[\"']?\s*[=:]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&]+)"
)
#: Tokens that say what they are by how they start.
_KNOWN_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{16,}"
    r"|sk-[A-Za-z0-9_\-]{16,}|xox[abeoprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,})"
)
#: A long run of mixed letters and digits is a key more often than a word. A
#: commit's id (hex, one case) is not taken for one.
_OPAQUE = re.compile(r"(?<![A-Za-z0-9_\-/.])[A-Za-z0-9_\-]{40,}(?![A-Za-z0-9_\-])")


def _hide_opaque(match: "re.Match[str]") -> str:
    found = match.group(0)
    mixed = (
        any(c.islower() for c in found)
        and any(c.isupper() for c in found)
        and any(c.isdigit() for c in found)
    )
    return HIDDEN if mixed else found


def redacted(text: str) -> str:
    """``text`` with what reads as a secret hidden.

    A database address keeps its host and loses its password (the store's own
    redaction); any other address loses its login; a token is hidden where its
    name or its shape says it is one. This is a net under text nobody chose
    to send, not a promise that an unrecognisable secret is caught.
    """

    text = redact_text(text)
    text = _URL_LOGIN.sub(lambda m: f"{m.group(1)}{HIDDEN}@", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {HIDDEN}", text)
    text = _NAMED_SECRET.sub(lambda m: f"{m.group(1)}{HIDDEN}", text)
    text = _KNOWN_TOKEN.sub(HIDDEN, text)
    return _OPAQUE.sub(_hide_opaque, text)


def safe_text(
    value: Any, *, ref: str | None = None, limit: int = TEXT_LIMIT, where: str | None = None
) -> str | None:
    """A free text as a notice may carry it: secrets hidden, and no longer than ``limit``.

    A longer text is cut at the end of a line, or of a word, and says where
    the whole of it is: ``where``, or ``foreman task show <ref>`` for a
    task's. None when there is no text.
    """

    text = _text(value)
    if text is None:
        return None
    # Hidden first: a cut through an address would leave a password no
    # pattern recognises.
    text = redacted(text)
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = head.rfind("\n")
    if cut < limit // 2:
        cut = max(head.rfind(" "), head.rfind("\t"))
    if cut < limit // 2:
        cut = limit
    where = where or (f"foreman task show {ref}" if ref else "the task's page")
    return f"{head[:cut].rstrip()}… (cut; the whole text: {where})"


def safe_payload(value: Any, *, ref: str | None = None) -> Any:
    """An event's payload as a notice may carry it: every text in it through :func:`safe_text`."""

    if isinstance(value, str):
        return safe_text(value, ref=ref) or ""
    if isinstance(value, Mapping):
        return {key: safe_payload(item, ref=ref) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_payload(item, ref=ref) for item in value]
    return value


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
    if trigger == "new_code_refused":
        return _with_page(
            "new_code_refused",
            "Foreman was updated, and its engine still runs the old code",
            safe_text(payload.get("reason")),
            f"foreman serve {project.id} --check",
            f"/dashboard/projects/{project.id}",
            base_url,
        )
    if trigger == "definitions_unusable":
        return _with_page(
            "definitions_unusable",
            f"Nothing runs for {project.name}: a stored role or workflow cannot be used",
            safe_text(payload.get("reason"), where=f"foreman engine status {project.id}"),
            f"foreman engine status {project.id}",
            f"/dashboard/projects/{project.id}/settings/workflow",
            base_url,
        )
    if trigger == "day_limit":
        return _with_page(
            "day_limit",
            f"{project.name} reached its spending limit for today",
            safe_text(payload.get("reason"), where=f"foreman engine status {project.id}"),
            f"foreman manager change {project.id} --daily-limit <dollars>",
            f"/dashboard/projects/{project.id}",
            base_url,
        )
    if trigger == "ci_failed":
        return _ci_failed(project, payload, base_url)
    if trigger == "ci_unread":
        return _with_page(
            "ci_unread",
            f"Foreman cannot read CI of {project.name}: whether it passes is not known",
            safe_text(payload.get("reason"), where=f"foreman ci show {project.id}"),
            f"foreman ci show {project.id}",
            f"/dashboard/projects/{project.id}/settings/general",
            base_url,
        )
    if trigger == "triage":
        return _with_page(
            "triage",
            f"Filed work waits for triage: {_name(task, project)}",
            None,
            f"foreman backlog list {project.id}",
            _task_page(task, project),
            base_url,
        )
    ref = _ref(task)
    reason = safe_text(payload.get("reason"), ref=ref) or (
        safe_text(task.blocked_reason, ref=ref) if task else None
    )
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
        question = safe_text(payload.get("question"), ref=ref)
        return _with_page(
            "question",
            f"A question waits for an answer: {_name(task, project)}",
            question or "An agent asked a question; the task page shows it.",
            _answer_command(ref, payload.get("options")) if ref else None,
            _task_page(task, project),
            base_url,
        )
    at = f" at {step}" if step else ""
    return _with_page(
        "human_gate",
        f"Waiting for a decision{at}: {_name(task, project)}",
        (safe_text(task.blocked_reason, ref=ref) if task else None) or "Awaiting human approval",
        f"foreman approve {ref} (or foreman deny {ref})" if ref else None,
        _task_page(task, project),
        base_url,
    )


def _answer_command(ref: str, options: Any) -> str:
    """The command that answers a question: an option where it has some, words where it has none.

    ``foreman task answer`` takes ``--option`` (a number from 1), ``--text``,
    or both; a question with no options is answered with ``--text`` alone. A
    pause recorded before the options rode on the event names none, and
    ``--text`` answers every question.
    """

    count = len(options) if isinstance(options, (list, tuple)) else 0
    if count:
        return f"foreman task answer {ref} --option <1-{count}>"
    return f'foreman task answer {ref} --text "..."'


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


#: The most tasks and jobs a notice of CI names, and the most of each name it carries.
_CI_NAMED = 3
_CI_NAME_LIMIT = 80


def _ci_failed(project: Project, payload: Mapping[str, Any], base_url: str | None) -> Notice:
    """The commit CI failed on, the tasks merged with it, the jobs, and since when it fails.

    A job's name is text from outside: it is in quotes, and cut. Its address
    is one Foreman wrote.
    """

    tasks = [f"{item.get('key') or ''} {item.get('title') or ''}".strip() for item in _items(payload.get("tasks"))]
    jobs = _items(payload.get("jobs"))
    said = [f"Merged with {_some(tasks)}." if tasks else "It came with no task's merge."]
    if jobs:
        said.append(f"Failed: {_some([str(job.get('name') or '') for job in jobs], quoted=True)}.")
    since = _text(payload.get("red_since"))
    if since:
        said.append(f"CI has failed since {since[:7]}.")
    address = _text(jobs[0].get("url")) if jobs else None
    if address:
        said.append(f"See {redacted(address)}")
    return _with_page(
        "ci_failed",
        f"CI failed on {payload.get('branch') or project.default_branch} of {project.name}, "
        f"at {str(payload.get('commit') or '')[:7]}",
        " ".join(said),
        f"foreman ci aside {project.id}",
        f"/dashboard/projects/{project.id}",
        base_url,
    )


def _items(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, (list, tuple)) else []


def _some(names: list[str], *, quoted: bool = False) -> str:
    """The first few names, each cut and with what reads as a secret hidden, and how many more there are."""

    shown = [outside_text(redacted(name), limit=_CI_NAME_LIMIT) for name in names[:_CI_NAMED]]
    if quoted:
        shown = [f'"{name}"' for name in shown]
    if len(names) > len(shown):
        shown.append(f"{len(names) - len(shown)} more")
    return " and ".join([", ".join(shown[:-1]), shown[-1]]) if len(shown) > 1 else shown[0]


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
        # A title is a person's or an agent's words too.
        headline=redacted(headline),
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

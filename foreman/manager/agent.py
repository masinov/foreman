"""Meta-agent service: durable, store-backed planning chat per project.

Each project gets one long-lived Claude Code session. Sessions and turns are
persisted in the database (``meta_sessions`` / ``meta_turns``) so chat history and
session resumption survive dashboard restarts. The Claude Code resume id is
read from and written to the store rather than an in-process registry.

Every turn rebuilds a compact, authoritative state header from the database so
the manager always reasons about current world state instead of stale memory.
The first turn of a session also injects an explicit operating contract that
enumerates exactly what the manager may do through the ``foreman`` CLI.

The manager proposes; a person confirms (ADR-0022). Its Claude Code process
runs with ``FOREMAN_MANAGER_SESSION`` and ``FOREMAN_MANAGER_TURN`` set, and the
CLI refuses every command that changes project state from inside it except
``foreman proposal create``.

NDJSON event types emitted by process_message():
  {"type": "text_delta", "text": "..."}       — streaming text fragment
  {"type": "tool_use",   "name": "..."}       — tool invocation seen
  {"type": "proposal",   "proposal_id": "..."} — a proposal made in this turn
  {"type": "done",       "session_id": "..."}  — turn completed
  {"type": "error",      "message": "..."}     — error, turn aborted
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import aclosing
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any

from .proposals import MANAGER_SESSION_ENV, MANAGER_TURN_ENV, OPERATION_KINDS, Proposals
from ..domain.childenv import AGENT_STEP_ENV
from ..domain.models import utc_now_text
from ..domain.on_a_copy import refuse_on_a_copy
from ..mutations.mandates import why_over
from ..store import DATABASE_ERRORS, ForemanStore
from ..store.session_login import SessionLogin, lacks_session_database, session_database
from ..store.thread import StoreThread
from ..store.meta import REPLY_IN_PROGRESS, REPLY_INTERRUPTED
from ..runner.env import agent_environment

_LOGGER = logging.getLogger(__name__)

#: The one folder a manager session can write to, relative to the project's
#: repository: where it puts a proposal document before proposing it.
MANAGER_DRAFTS_DIR = ".foreman/manager"

# The longest line of the manager's output that is read. Claude Code prints
# one JSON object per line, and the result of a tool is inside it: reading a
# 71 KB specification is one line longer than asyncio's 64 KB default, which
# ended the turn with "Separator is not found, and chunk exceed the limit".
MANAGER_STREAM_LINE_LIMIT = 64 * 1024 * 1024

#: The manager's whole tool set (ADR-0022, ADR-0023).
MANAGER_TOOLS: tuple[str, ...] = ("Read", "Grep", "Glob", "Bash", "Write")

#: What those tools may do without asking. Nobody is there to ask in a
#: headless session, so everything else is refused. Checked against the real
#: CLI (2.1.325) on 2026-11-15: `foreman ...` runs; commands the CLI itself
#: classes as read-only run inside the repository (`ls`, `cat`, `git
#: status`); a redirect, a chain with a writing part, a variable prefix,
#: `env`, a database shell, `python`, `git commit`, a read outside the repository
#: and a write outside the drafts folder are all refused.
MANAGER_PERMISSIONS: tuple[str, ...] = (
    "Read",
    "Grep",
    "Glob",
    "Bash(foreman:*)",
    f"Edit({MANAGER_DRAFTS_DIR}/**)",
)

#: Said in every turn, so a session begun under older instructions follows
#: these too.
PROPOSING_REMINDER = "\n".join(
    [
        "### How to propose (the only way to change anything)",
        f"Write the proposal document to `{MANAGER_DRAFTS_DIR}/<name>.json` with the Write",
        "tool, then run `foreman proposal create <project-id> --json` with that path.",
        "Your shell runs `foreman` commands and commands that only read inside the",
        "repository (ls, cat, git log, git diff). Anything that writes, a redirect, a",
        "heredoc, or a read outside the repository is refused.",
        f"You can write files only in `{MANAGER_DRAFTS_DIR}/`.",
    ]
)


def manager_command(
    executable: str, *, model: str | None, session_id: str | None
) -> list[str]:
    """The Claude Code command line for one manager turn."""

    command = [
        executable,
        "--print",
        "--verbose",
        "--output-format", "stream-json",
        # Not bypassPermissions: the permission rules below are what confine
        # the session, and that mode ignores them.
        "--permission-mode", "default",
        "--tools", ",".join(MANAGER_TOOLS),
        "--allowed-tools", ",".join(MANAGER_PERMISSIONS),
        # None of the connectors the dashboard's user set up for themselves.
        "--strict-mcp-config",
    ]
    if model:
        command.extend(["--model", model])
    if session_id:
        command.extend(["--resume", session_id])
    return command


def manager_process_env(env: dict[str, str] | None) -> dict[str, str]:
    """The whole environment of a manager session's process.

    The short list every agent gets (ADR-0023) and the session's marks, with
    this installation's `foreman` first on the path: the session may run only
    commands that begin with that word. Claude Code's auto-memory is off.
    """

    environment = agent_environment(env)
    # A manager session is no step of a task: it has a mark and a list of
    # commands of its own (MANAGER_SESSION_ENV, ADR-0022).
    environment.pop(AGENT_STEP_ENV, None)
    # The operator's Claude Code memory for the repository is theirs, not
    # the manager's: it is not loaded into the session (as for every agent).
    environment["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    bin_dir = Path(sys.executable).parent
    if (bin_dir / "foreman").exists():
        environment["PATH"] = os.pathsep.join(
            part for part in (str(bin_dir), environment.get("PATH", "")) if part
        )
    return environment


# ---------------------------------------------------------------------------
# Store-backed history wrappers
# ---------------------------------------------------------------------------

def get_history(
    store: Any,
    project_id: str,
    *,
    limit: int = 50,
    before_id: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Return persisted conversation turns (oldest-first) plus ``has_more``."""
    return store.list_meta_turns(project_id, limit=limit, before_id=before_id)


_CONTEXT_FIELDS = (
    ("page", "the page"),
    ("sprint_id", "sprint id"),
    ("task_id", "task id"),
)
_CONTEXT_MAX_LENGTH = 200


def describe_page_context(context: Any) -> str | None:
    """Return one line saying where in the dashboard the person is, or None.

    ``context`` is the optional object a client sends with a message:
    ``{"page": "Sprints", "sprint_id": "...", "task_id": "..."}``. Unknown keys
    are ignored and values are clipped, so the line stays short and is never
    free-form instructions. Raises ``ValueError`` for a value that is not an
    object of strings.
    """
    if context is None:
        return None
    if not isinstance(context, dict):
        raise ValueError("context must be an object.")
    parts: list[str] = []
    for key, label in _CONTEXT_FIELDS:
        value = context.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"context.{key} must be a string.")
        value = " ".join(value.split())[:_CONTEXT_MAX_LENGTH]
        if value:
            parts.append(f"{label}: {value}")
    if not parts:
        return None
    return "The user is looking at the dashboard (" + "; ".join(parts) + ")."


def clear_session(store: Any, project_id: str, *, via: str, actor: str | None = None) -> list[str]:
    """Forget a project's conversation; return the proposals declined with it.

    A proposal is shown beside the reply it came with, and nowhere else. Once
    the conversation is gone nothing would show one still waiting, so it is
    declined with the conversation, by the person clearing it, rather than
    left where nobody can answer it.
    """
    pending, _ = store.page_proposals(project_id, states=["proposed"])
    proposals = Proposals(store, via=via, actor=actor)
    declined: list[str] = []
    for proposal in pending:
        proposals.decline(proposal.id, sentence=CLEARED_PROPOSAL)
        declined.append(proposal.id)
    store.clear_meta_session(project_id)
    return declined


#: What a proposal declined because its conversation was cleared says.
CLEARED_PROPOSAL = "Declined when the conversation it was made in was cleared. Nothing was changed."


# ---------------------------------------------------------------------------
# Compact world-state header (rebuilt every turn)
# ---------------------------------------------------------------------------

_NOTEWORTHY_EVENT_MARKERS = ("blocked", "evidence", "sprint", "conflict", "error")


def _truncate(text: str | None, width: int) -> str:
    value = (text or "").replace("\n", " ").strip()
    if len(value) <= width:
        return value
    return value[: max(0, width - 1)].rstrip() + "…"


#: How many filed and how many accepted backlog tasks the header names.
BACKLOG_HEAD_LIMIT = 5


def _backlog_section(store: Any, project: Any) -> list[str]:
    """Return the backlog block: counts, then the head of filed and accepted.

    The backlog is not a sprint (ADR-0021), so ``list_sprints`` never shows
    it; without this block the manager could not see work waiting for a
    decision. Declined work is counted but not listed.
    """

    lines = ["", "### Backlog (not a sprint; unplanned work)"]
    heads: list[tuple[str, list[Any]]] = []
    counts: dict[str, int] = {}
    for label, status in (("filed", "triage"), ("accepted", "todo")):
        tasks, total, counts = store.page_backlog_tasks(
            project.id, statuses=[status], limit=BACKLOG_HEAD_LIMIT
        )
        heads.append((label, tasks))
    lines.append(
        f"filed={counts['triage']}, accepted={counts['todo']}, "
        f"declined={counts['declined']}"
    )
    for label, tasks in heads:
        total = counts["triage" if label == "filed" else "todo"]
        if not tasks:
            continue
        lines.append(f"{label.capitalize()} (showing {len(tasks)} of {total}):")
        for task in tasks:
            lines.append(
                f"- {task.id} | {task.task_type} | {_truncate(task.title, 60)}"
            )
    return lines


def _mandate_section(store: Any, project: Any) -> list[str]:
    """What the manager is in charge of now, and what it still asks; nothing without a mandate.

    What it may do is Foreman's to hold it to (``foreman.manager.alone``);
    this only saves it a proposal that waits.
    """

    mandate = store.running_mandate(project.id)
    if mandate is None or why_over(store, mandate, datetime.now(timezone.utc)) is not None:
        return []
    until = f"at {mandate.until_at}" if mandate.until_at else "when the work of those sprints is finished"
    return [
        "",
        "### You are in charge of this project",
        f"A person put you in charge. Goal: {mandate.goal}",
        f"Sprints: {', '.join(mandate.sprint_ids)}. It ends {until}.",
        f"The project may spend ${mandate.daily_limit_usd:.2f} a day; at the limit no new step starts.",
        "A proposal whose operations are all yours to decide is applied at once, under your name;",
        "one that holds any other waits for a person, whole, and `foreman proposal create` says which",
        "operation and why. So propose what asks a person apart from what you decide. Yours:",
        "- in those sprints: edit_task with only priority and depends_on_task_ids, block_task,",
        "  unblock_task, send_back, activate_sprint, and finish_sprint of one whose tasks are all done",
        "  or cancelled with the next one's activate_sprint after it;",
        "- answer_question with about `work` (how the work is done; `product` asks a person);",
        "- accept_findings, decline_findings, and plan_tasks of the task accepted findings made;",
        "- file_task without accept: it waits in the backlog for a person.",
        "A task blocked because a check failed (its commits on the default branch before the merge, files",
        "outside what its role may change, commits nobody could check) goes on only when a person says so.",
        "Write the reason as the sentence of why each was decided: it is kept on every record.",
        f"`foreman manager show {project.id}` lists what you decided.",
    ]


def build_state_header(store: Any, project: Any) -> str:
    """Return a compact, fixed-format snapshot of current project state.

    The header is regenerated on every turn and reflects the database now. It
    is deliberately bounded (≈≤1,500 tokens) so it can be cheaply re-injected.
    """

    lines: list[str] = [
        "## FOREMAN STATE (regenerated each turn)",
        (
            "This state block is regenerated each turn and reflects the database "
            "now; trust it over your memory of earlier turns."
        ),
        "",
        f"Project: {project.name} ({project.id})",
        f"Workflow: {project.workflow_id} | Autonomy: {project.autonomy_level}",
        "",
        "### Sprints",
    ]

    sprints = store.list_sprints(project.id)
    if not sprints:
        lines.append("(none)")
    else:
        for sprint in sprints:
            tasks = store.list_tasks(sprint_id=sprint.id)
            counts: dict[str, int] = {}
            for task in tasks:
                counts[task.status] = counts.get(task.status, 0) + 1
            count_text = ", ".join(
                f"{status}={n}" for status, n in sorted(counts.items())
            ) or "0 tasks"
            lines.append(
                f"- [{sprint.status}] {sprint.title} ({sprint.id}) — {count_text}"
            )

    lines += _mandate_section(store, project)
    lines += _backlog_section(store, project)

    active = store.get_active_sprint(project.id)
    if active is not None:
        lines += ["", f"### Active sprint task table — {active.title} ({active.id})"]
        active_tasks = store.list_tasks(sprint_id=active.id)
        if not active_tasks:
            lines.append("(no tasks)")
        else:
            lines.append("id | status | type | title | assigned_role | blocked_reason")
            for task in active_tasks:
                override = getattr(task, "assigned_role", None) or "-"
                lines.append(
                    f"{task.id} | {task.status} | {task.task_type} | "
                    f"{_truncate(task.title, 40)} | {override} | "
                    f"{_truncate(task.blocked_reason, 80) or '-'}"
                )

    gates = store.list_decision_gates(project.id, status="pending")
    lines += ["", "### Pending decision gates"]
    if not gates:
        lines.append("(none)")
    else:
        for gate in gates:
            lines.append(f"- {gate.id}: {_truncate(gate.conflict_description, 100)}")

    lines += ["", "### Recent noteworthy events (newest first)"]
    recent = store.list_recent_events(project_id=project.id, limit=40)
    noteworthy = [
        event
        for event in recent
        if any(marker in event.event_type for marker in _NOTEWORTHY_EVENT_MARKERS)
    ]
    if not noteworthy:
        lines.append("(none)")
    else:
        for event in noteworthy[:5]:
            lines.append(f"- {event.timestamp} {event.event_type}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# First-turn operating contract
# ---------------------------------------------------------------------------

def build_operating_contract(project: Any) -> str:
    """Return the explicit manager operating contract for a fresh session.

    The manager reads anything and changes nothing itself: every change is a
    proposal, which a person confirms or the mandate they gave lets through
    (ADR-0022). Foreman enforces it; this says it.
    """

    pid = project.id
    kinds = ", ".join(OPERATION_KINDS)
    return "\n".join(
        [
            "## OPERATING CONTRACT",
            "You are the manager seat for the Foreman engine. You read the project",
            "and propose changes; a user confirms them. Nothing you propose",
            "happens until they do, unless a person put you in charge: the state",
            "block then says so, and what is applied at once. You operate in the",
            f"project repository at {project.repo_path}.",
            "",
            "Read (these work; read the repository freely too):",
            f"  foreman board {pid}",
            f"  foreman status {pid}",
            "  foreman task show <task-id>  (with the question its agent asked and",
            "             the options by number, while it waits for an answer)",
            f"  foreman task list {pid}",
            "  foreman history <task-id>",
            "  foreman transcript <task-id>",
            f"  foreman cost {pid}",
            f"  foreman outcomes {pid} [--sprint <sprint-id>]",
            f"  foreman sprint list {pid}",
            f"  foreman backlog list {pid} [--status filed|accepted|declined]",
            f"  foreman finding list {pid} [--state open,open_again]  (those not decided)",
            f"  foreman finding show <finding-key> --project {pid}",
            f"  foreman worktree list {pid}",
            f"  foreman notify list {pid}",
            f"  foreman notify deliveries {pid} [--status pending|delivered|failed]",
            f"  foreman engine status {pid}",
            f"  foreman manager show {pid}  (what you are in charge of, and decided)",
            f"  foreman proposal list {pid}",
            "  foreman proposal show <proposal-id>",
            "Wherever a command takes a <task-id>, the task's key (FOR-56) works too.",
            "",
            "Change (only this way):",
            f"  1. Write the document to {MANAGER_DRAFTS_DIR}/<name>.json with the Write tool:",
            '     {"reason": "<one paragraph: why>",',
            '      "operations": [<operation>, ...],',
            '      "leaves": [<task-id the plan deliberately leaves where it is>, ...]}',
            "  2. Then run:",
            f"  foreman proposal create {pid} --json {MANAGER_DRAFTS_DIR}/<name>.json",
            "",
            f"Operation kinds: {kinds}.",
            "  create_sprint {title, goal?, ref?}",
            "  edit_sprint {sprint_id, title?, goal?}",
            "  activate_sprint {sprint_id} | finish_sprint {sprint_id}",
            "  file_task {title, task_type?, description?, acceptance_criteria?,",
            "             rests_on?, priority?, accept?, ref?}  (into the backlog)",
            "  add_task {sprint_id, title, task_type?, description?,",
            "            acceptance_criteria?, rests_on?, priority?, ref?, waits_for?}",
            "            (straight into a planned or active sprint; `waits_for`",
            "            lists the tasks it starts after)",
            "  accept_task {task_id} | decline_task {task_id, reason?}",
            "  plan_tasks {task_ids, sprint_id} or {task_ids, new_sprint: {title, goal?}}",
            "  unplan_task {task_id}",
            "  edit_task {task_id, title?, task_type?, description?,",
            "             acceptance_criteria?, rests_on?, priority?,",
            "             depends_on_task_ids?}  (what it waits for; [] for nothing;",
            "             only before the task starts)",
            "  block_task {task_id, reason} | unblock_task {task_id}",
            "  cancel_task {task_id}",
            "  complete_task {task_id, reason}  (done by hand, without running its",
            "             remaining steps: for work finished outside the engine)",
            "  reopen_task {task_id}  (a done or cancelled task, back to the queue)",
            "  send_back {task_id, guidance}  (a task waiting at a gate, or blocked)",
            "  approve_gate {task_id}  (of the version at the gate now; confirming is",
            "             refused if the branch or the plan changes before then)",
            "  answer_question {task_id, about, option?, text?}  (the question the",
            "             task's agent asked: an option by its number, your words, or",
            "             both; confirming is refused if it was answered or another",
            "             was asked before then). `about` says what the question is",
            '             about: "work", how the work is done, or "product", what the',
            '             product does or looks like. When in doubt it is "product".',
            "  accept_findings {finding_ids, title?}  (all of them into one new fix",
            "             task in the backlog, called `title`)",
            "  decline_findings {finding_ids, reason}",
            "             (`finding_ids` takes their keys, FOR-F12; confirming is",
            "             refused if one was decided before then)",
            "A person changes a task's texts with `foreman task edit <task-id-or-key>`:",
            "`--type`, `--description TEXT`, `--criteria TEXT`, and for long texts",
            "`--description-file -` or `--criteria-file -` (standard input, or a",
            "path); `--edit description|criteria` opens their editor. This session",
            "refuses that command: you make the same change as an edit_task",
            "operation, with the full text in the proposal document.",
            "`ref` is a name you give what an operation creates (a sprint or a",
            "task), which has no id until the proposal is confirmed. A later",
            "operation of the same proposal may use it wherever it takes a sprint",
            "id or a task id: create a sprint and add_task into it, or file tasks",
            "and plan_tasks them, in one proposal.",
            "",
            "The command checks every operation against the project as it is now,",
            "in order, and stores nothing if one is refused; it prints why. Fix the",
            "proposal and create it again. Once stored, the user sees it beside",
            "your reply with Confirm and Not now. Say in your reply what it does;",
            "do not claim a change has happened.",
            "",
            "Hard rules:",
            "- Every other `foreman` command that changes state is refused in this",
            "  session. Do not try to work around that: no direct database writes,",
            "  no manual merges, no `foreman run`.",
            "- Your shell runs `foreman` commands and commands that only read inside",
            "  the repository (ls, cat, git log, git diff). Anything that writes, a",
            "  redirect, a heredoc, or a read outside the repository is refused.",
            f"  You can write files only in `{MANAGER_DRAFTS_DIR}/`.",
            "- Always re-read the FOREMAN STATE header above before acting; it is",
            "  the source of truth and overrides your memory.",
        ]
    )


# ---------------------------------------------------------------------------
# Claude Code backend
# ---------------------------------------------------------------------------

async def _run_claude(
    session_id: str | None,
    prompt: str,
    *,
    repo_path: str,
    executable: str,
    model: str | None,
    env: dict[str, str] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Invoke Claude Code and yield structured event dicts.

    ``env`` marks the process as a manager session (ADR-0022). The process is
    started with a fixed tool set and permission rules (``manager_command``)
    and without the dashboard's own environment (``manager_process_env``).
    """

    refuse_on_a_copy()
    cmd = manager_command(executable, model=model, session_id=session_id)
    try:
        (Path(repo_path) / MANAGER_DRAFTS_DIR).mkdir(parents=True, exist_ok=True)
    except OSError:
        # Without the folder the session cannot draft a proposal; it will
        # say so. Reading still works.
        pass

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=repo_path,
            env=manager_process_env(env),
            limit=MANAGER_STREAM_LINE_LIMIT,
        )
    except (OSError, FileNotFoundError) as exc:
        yield {"type": "error", "message": f"Failed to start Claude Code: {exc}"}
        return

    assert proc.stdin is not None
    assert proc.stdout is not None

    try:
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
    except OSError as exc:
        try:
            proc.kill()
        except OSError:
            pass
        yield {"type": "error", "message": f"Failed to write prompt: {exc}"}
        return

    # However the reading ends (the reply finished, a line that could not be
    # read, the person's request cancelled), the process ends with it. Left
    # running, it would go on working, and storing proposals, for a turn that
    # is already over.
    try:
        async for raw_line in proc.stdout:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue

            event_type = str(event.get("type", ""))

            if event_type == "assistant":
                message_obj = event.get("message", event)
                content = message_obj.get("content", [])
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text":
                        text = str(block.get("text", ""))
                        if text:
                            yield {"type": "text_delta", "text": text}
                    elif block.get("type") == "tool_use":
                        yield {
                            "type": "tool_use",
                            "name": str(block.get("name", "tool")),
                            "input": block.get("input") or {},
                        }

            elif event_type == "result":
                sid = event.get("session_id")
                # Said before anything else of it: a turn that ended in an error cost too.
                cost = event.get("total_cost_usd")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
                    yield {"type": "cost", "total_usd": float(cost), "session_id": str(sid) if sid else None}
                if sid:
                    yield {"type": "session", "session_id": str(sid)}
                if bool(event.get("is_error")):
                    result_text = str(event.get("result") or "Claude Code returned an error.")
                    yield {"type": "error", "message": result_text}
                    return

        await proc.wait()
    finally:
        await _end_process(proc)


async def _end_process(proc: asyncio.subprocess.Process) -> None:
    """Kill the manager's process if it is still running, and reap it."""

    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=PROCESS_REAP_SECONDS)
    except (asyncio.TimeoutError, ProcessLookupError):
        pass


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

#: How long a killed manager process is waited for before the turn ends anyway.
PROCESS_REAP_SECONDS = 5.0

#: How often, at most, a reply is saved while it is written, so anyone else
#: looking at the conversation sees it grow.
REPLY_SAVE_SECONDS = 1.0

#: How long, at most, a proposal made while the manager says nothing waits to be looked at.
PROPOSAL_TICK_SECONDS = 1.0

#: Said when a message arrives while the manager is still answering another.
MANAGER_BUSY = (
    "The manager is still answering another message in this project. "
    "Wait for that reply to finish."
)


def manager_session_env(project_id: str, turn_id: str, db_path: str | None) -> dict[str, str]:
    """The environment that marks a Claude Code process as a manager session.

    The CLI refuses state changes when ``FOREMAN_MANAGER_SESSION`` is set
    (ADR-0022); ``FOREMAN_MANAGER_TURN`` ties a proposal to the turn it was
    made in; ``FOREMAN_DB`` points the manager's commands at the database
    this dashboard uses. On Postgres ``db_path`` is the session's own login
    (``make_session_login``), never the server's.
    """

    env = {MANAGER_SESSION_ENV: project_id, MANAGER_TURN_ENV: turn_id}
    if db_path:
        env["FOREMAN_DB"] = str(db_path)
    return env


#: Said when the database server would not make the manager a login of its own.
NO_SESSION_LOGIN = (
    "The manager cannot work on this database: Foreman's login on the Postgres server could not "
    "make the manager's session a login of its own, and the session is never given Foreman's. "
    "Foreman's login needs CREATEROLE. And on Postgres before 15 everyone may create objects in "
    "schema public, so a session login is refused there until that is revoked: as the owner of "
    "schema public run REVOKE CREATE ON SCHEMA public FROM PUBLIC in Foreman's database (or make "
    "Foreman's login the owner of schema public). Foreman's log says which of the two it was."
)


async def _with_ticks(
    events: AsyncIterator[dict[str, Any]], seconds: float
) -> AsyncIterator[dict[str, Any] | None]:
    """``events``, and ``None`` each time ``seconds`` pass without one.

    Closing it ends the event being waited for and closes ``events``.
    """

    async def following() -> dict[str, Any]:
        return await anext(events)

    pending: asyncio.Task[dict[str, Any]] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(following())
            done, _ = await asyncio.wait({pending}, timeout=seconds)
            if not done:
                yield None
                continue
            arrived, pending = pending, None
            try:
                event = arrived.result()
            except StopAsyncIteration:
                return
            yield event
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.wait({pending})
            if not pending.cancelled():
                # Read, so that how it ended is not reported as never looked at.
                pending.exception()
        await events.aclose()


async def _no_database_events():
    yield {"type": "error", "message": NO_SESSION_LOGIN}


class _TurnRecord:
    """One turn as the database holds it: its stored message and reply, and its session's login.

    Every method runs on the turn's ``StoreThread``. A call the turn was
    cancelled in runs on to its end there, and ``finish`` comes after it: so
    what that call stored or made is known here, and is finished too.
    """

    def __init__(self, project: Any, *, origin: str, actor: str | None) -> None:
        self._project = project
        self._origin = origin
        self._actor = actor
        self._login: SessionLogin | None = None
        #: The Claude Code session the turn goes on from, if there is one.
        self.session_id: str | None = None
        self.message_id: str | None = None
        self.reply_id: str | None = None

    def start(self, store: ForemanStore, message: str, tool_uses: list[dict[str, Any]]) -> str | None:
        """Store the message and an empty reply marked in progress, or say why not."""

        project_id = self._project.id
        if store.get_project(project_id) is None:
            return f"Project not found: {project_id}"
        self.session_id = store.get_meta_session(project_id)
        started = store.start_meta_reply(
            project_id, text=message, tool_uses=tool_uses, origin=self._origin, actor=self._actor
        )
        if started is None:
            return MANAGER_BUSY
        self.message_id, self.reply_id = started
        return None

    def state_header(self, store: ForemanStore) -> str:
        return build_state_header(store, self._project)

    def open_session(self, store: ForemanStore) -> dict[str, str] | None:
        """The environment of the turn's session, or None when it can be given no database.

        A Postgres address holds the server's login; the session gets a role of
        its own. A server that would not make one leaves it no database: it is
        told so, and never falls back to a file it may find (FOR-F56, F63).
        """

        assert self.message_id is not None
        location, self._login = session_database(store.location)
        if lacks_session_database(store.location, location):
            return None
        return manager_session_env(self._project.id, self.message_id, location)

    def new_proposals(self, store: ForemanStore, announced: Collection[str]) -> list[tuple[str, bool]]:
        """The proposals made in this turn and not among ``announced``, oldest first, and whether each is decided.

        While a person has put the manager in charge, each is judged here, by
        the server: the turn's own login reads no person and changes no
        mandate (``Proposals.settle``).
        """

        found = []
        for proposal in store.list_turn_proposals(self.message_id):
            if proposal.id in announced:
                continue
            try:
                proposal = Proposals(store, via="dashboard").settle(proposal.id)
            except Exception:  # noqa: BLE001 - it then waits for a person, as without a mandate
                _LOGGER.exception("The proposal %s could not be judged; it waits for a person.", proposal.id)
            found.append((proposal.id, proposal.state != "proposed"))
        return found

    def record_cost(self, store: ForemanStore, total_usd: float, session_id: str | None) -> None:
        """Keep what the turn cost, which counts in the project's day."""

        try:
            store.record_manager_cost(
                self._project.id,
                turn_id=self.message_id,
                session_id=session_id,
                resumed=self.session_id,
                total_usd=total_usd,
                at=utc_now_text(),
            )
        except DATABASE_ERRORS:
            _LOGGER.exception("What the manager's turn %s cost was not recorded.", self.message_id)

    def save_progress(self, store: ForemanStore, text: str, tool_uses: list[dict[str, Any]]) -> None:
        try:
            store.update_meta_turn(self.reply_id, text=text, tool_uses=[*tool_uses, REPLY_IN_PROGRESS])
        except DATABASE_ERRORS:
            # Only what others see while the reply is written; its end is saved.
            pass

    def finish(
        self,
        store: ForemanStore,
        *,
        text: str,
        tool_uses: list[dict[str, Any]],
        announced: Collection[str],
        session_id: str | None,
        interrupted: bool,
    ) -> None:
        """End the session's login and save the reply as it ended."""

        if self._login is not None:
            self._login.drop()
        if self.reply_id is None:
            return
        try:
            if session_id and session_id != self.session_id:
                store.save_meta_session(self._project.id, session_id)
            # A proposal stored just before the stream broke still belongs to
            # this turn's record, so the conversation shows it again.
            try:
                missed = self.new_proposals(store, announced)
            except Exception:  # noqa: BLE001 - never lose the turn over this read
                missed = []
            ended = [*tool_uses, *({"proposal_id": proposal_id} for proposal_id, _ in missed)]
            if interrupted:
                ended.append(REPLY_INTERRUPTED)
            store.update_meta_turn(self.reply_id, text=text, tool_uses=ended)
        except Exception:
            # Said here: nobody waits for the end of a turn that was cancelled.
            _LOGGER.exception("The end of the manager's reply %s was not saved.", self.reply_id)
            raise


async def process_message(
    project_id: str,
    message: str,
    *,
    open_store: Callable[[], ForemanStore],
    project: Any,
    executable: str = "claude",
    origin: str = "chat",
    consumed_event_id: str | None = None,
    page_context: str | None = None,
    instructions: str | None = None,
    after_turn: Callable[[ForemanStore, str], list[str]] | None = None,
    actor: str | None = None,
) -> AsyncIterator[str]:
    """Stream NDJSON events for one user message turn, persisting both turns.

    ``actor`` names the signed-in person whose message this is: what the
    manager proposes in answer is proposed on their behalf (ADR-0050 section 4).

    The user turn is persisted before the model is invoked. The assistant turn
    is persisted in the ``finally`` path with whatever text accumulated, flagged
    ``interrupted`` if the stream errored or was cancelled, so a crash never
    silently drops a turn.

    The generator runs on the server's event loop and never uses the database
    there: ``open_store`` opens the turn's store on a thread of the turn's own
    (``store/thread.py``), which does all of the turn's reading and saving
    (``_TurnRecord``) and closes it. A turn that is cancelled leaves its end to that
    thread and does not wait.

    ``origin`` flags the turn provenance (``"chat"`` or ``"supervision"``).
    ``consumed_event_id`` records, in the user turn metadata, the
    ``engine.attention_needed`` event that triggered a supervision turn so it
    cannot be replayed.

    ``page_context`` is a line from :func:`describe_page_context`. It goes into
    this turn's prompt after the state header and is not stored with the turn,
    so the transcript keeps only what the person wrote.

    ``instructions`` is what the manager is told for this turn beyond
    ``message``; it too goes into the prompt and is not stored. ``after_turn``
    is called with the store and the turn's id when the reply has ended without an error,
    and returns the ids of proposals it settled, which are announced again so
    the conversation shows them as they now are (planning, ``foreman.manager.planning``).
    """

    backend = (project.settings or {}).get("meta_agent_backend", "claude")
    if backend != "claude":
        yield json.dumps({
            "type": "error",
            "message": f"Meta-agent backend '{backend}' is not yet supported.",
        }) + "\n"
        return

    if shutil.which(executable) is None:
        yield json.dumps({
            "type": "error",
            "message": (
                f"Claude Code CLI not found (`{executable}`). "
                "Install it and ensure it is in PATH."
            ),
        }) + "\n"
        return

    model = (project.settings or {}).get("meta_agent_model") or None

    database = StoreThread(open_store, name="foreman-manager")
    turn = _TurnRecord(project, origin=origin, actor=actor)
    assistant_text = ""
    tool_uses: list[dict[str, Any]] = []
    announced: list[str] = []
    new_session_id: str | None = None
    # Until the reply has ended without an error, whatever ends the turn cuts it short.
    interrupted = True
    saved_at = 0.0

    async def new_proposals() -> list[str]:
        """What says that proposals were made in this turn, for those not announced yet, oldest first."""
        fresh = await database.call(turn.new_proposals, announced)
        announced.extend(proposal_id for proposal_id, _ in fresh)
        tool_uses.extend({"proposal_id": proposal_id} for proposal_id, _ in fresh)
        return [
            json.dumps(
                {"type": "proposal", "proposal_id": proposal_id, **({"settled": True} if decided else {})}
            )
            + "\n"
            for proposal_id, decided in fresh
        ]

    try:
        # The message and an empty reply marked in progress are stored before the
        # model is asked: the message survives a failure, and anyone else looking
        # at the conversation sees that it is being answered.
        refusal = await database.call(
            turn.start, message, [{"consumed_event_id": consumed_event_id}] if consumed_event_id else []
        )
        if refusal is not None:
            yield json.dumps({"type": "error", "message": refusal}) + "\n"
            return
        new_session_id = turn.session_id
        # The stored ids of this message and its reply, so a client showing the
        # reply as it streams knows which turns of the history they are.
        yield json.dumps({"type": "turn", "message_id": turn.message_id, "reply_id": turn.reply_id}) + "\n"

        parts = [await database.call(turn.state_header), "---"]
        if turn.session_id is None:
            parts += [build_operating_contract(project), "---"]
        else:
            parts += [PROPOSING_REMINDER, "---"]
        if page_context:
            parts.append(page_context)
        parts.append(message)
        if instructions:
            parts.append(instructions)
        session_env = await database.call(turn.open_session)

        failed = False
        try:
            reply = (
                _no_database_events()
                if session_env is None
                else _run_claude(
                    turn.session_id,
                    "\n\n".join(parts),
                    repo_path=project.repo_path,
                    executable=executable,
                    model=model,
                    env=session_env,
                )
            )
            # Closed whatever ends the turn, so the process ends before the turn's
            # end is saved, also when a call to the database is what was cancelled.
            async with aclosing(_with_ticks(reply, PROPOSAL_TICK_SECONDS)) as events:
                async for event in events:
                    # Without an event the command that proposes may be waiting to
                    # be told what became of its proposal: it is looked for below.
                    etype = event["type"] if event is not None else None
                    if etype == "text_delta":
                        assistant_text += event["text"]
                        yield json.dumps({"type": "text_delta", "text": event["text"]}) + "\n"
                    elif etype == "tool_use":
                        tool_uses.append({"name": event["name"], "input": event["input"]})
                        yield json.dumps({"type": "tool_use", "name": event["name"]}) + "\n"
                    elif etype == "session":
                        new_session_id = event["session_id"]
                    elif etype == "cost":
                        await database.call(turn.record_cost, event["total_usd"], event["session_id"])
                    elif etype == "error":
                        failed = True
                        yield json.dumps({"type": "error", "message": event["message"]}) + "\n"
                    for line in await new_proposals():
                        yield line
                    if time.monotonic() - saved_at >= REPLY_SAVE_SECONDS:
                        saved_at = time.monotonic()
                        await database.call(turn.save_progress, assistant_text, tool_uses)
            for line in await new_proposals():
                yield line
            if after_turn is not None and not failed:
                for proposal_id in await database.call(after_turn, turn.message_id):
                    yield json.dumps({"type": "proposal", "proposal_id": proposal_id, "settled": True}) + "\n"
            interrupted = failed
        except Exception as exc:  # noqa: BLE001 - surface any backend failure as a turn error
            yield json.dumps({"type": "error", "message": f"Meta-agent stream failed: {exc}"}) + "\n"
    finally:
        # Asked for and not awaited: a turn that was cancelled, or is being
        # collected, may wait for nothing any more.
        ending = database.close(
            partial(
                turn.finish,
                text=assistant_text,
                tool_uses=tool_uses,
                announced=announced,
                session_id=new_session_id,
                interrupted=interrupted,
            )
        )

    # Who follows the stream to its end finds the reply saved.
    await asyncio.shield(asyncio.wrap_future(ending))
    if not interrupted:
        yield json.dumps({"type": "done", "session_id": new_session_id}) + "\n"

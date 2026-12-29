"""What every command shares: finding the database, resolving ids, formatting output."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

from ..definitions.roles import RoleLoadError
from ..definitions.task_workflow import task_workflow
from ..definitions.workflows import WorkflowLoadError
from ..domain.models import Event, Project, Sprint, Task
from ..domain.plan_checks import check_text
from ..domain.plan_checks_before import evidence_text
from ..domain.settings import DATABASE_ENV, DATABASE_URL_ENV
from ..engine.step_facts import PLAN_CHECKS_RUN_EVENT
from ..manager.proposals import manager_session
from ..mutations import THE_FILER, MutationError, Mutations
from ..repo.scaffold import inside_runtime_dir
from ..services.actors import named_person, show_actors
from ..services.errors import InvalidRequestError, NotFoundError
from ..store import ForemanStore, NotADatabaseAddressError, redact_json, redact_text, require_database_address
from .remote import api_call_or_print, resolve_api_client

#: Exit code of ``foreman run`` when the pass stopped because the agent backend's
#: usage quota ran out (BSD ``EX_TEMPFAIL``): nothing is broken, try again later.
EXIT_QUOTA_EXHAUSTED = 75
#: Exit status of a worker or dashboard that refused the database's schema, and
#: of an engine that refused a copy of the database (sysexits EX_CONFIG). The
#: systemd units name it in ``RestartPreventExitStatus=``: restarting cannot fix either.
EXIT_SCHEMA_REFUSED = 78


#: A database path a parent process hands down to the commands it runs.
DB_ENV = DATABASE_ENV

DB_OPTION_NOTE = (
    f"Defaults to ${DATABASE_URL_ENV} (a postgresql:// address), else ${DB_ENV}, "
    "else the database `foreman db setup` configured; "
    "pass `--db` a postgresql:// address to override."
)


Handler = Callable[[argparse.Namespace], int]


class CliResolutionError(ValueError):
    """Raised when CLI runtime inputs cannot be resolved safely."""


def add_json_option(parser: argparse.ArgumentParser) -> None:
    """Let a read command print one JSON document for another program to read."""

    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print the result as one JSON document.",
    )


def print_json(payload: Any) -> None:
    """Print one JSON document (keys in insertion order, two-space indent).

    Its addresses are redacted inside its strings, never across the encoded
    text, so what is printed always parses.
    """

    try:
        print(redact_json(json.dumps(payload, indent=2, default=str)))
    except BrokenPipeError:  # pragma: no cover - depends on shell piping
        raise SystemExit(0) from None


def print_lines(*lines: str) -> None:
    try:
        for line in lines:
            print(redact_text(line))
    except BrokenPipeError:  # pragma: no cover - depends on shell piping
        raise SystemExit(0) from None


def print_stream_lines(*lines: str) -> None:
    try:
        for line in lines:
            print(redact_text(line), flush=True)
    except BrokenPipeError:  # pragma: no cover - depends on shell piping
        raise SystemExit(0) from None


def add_db_option(
    parser: argparse.ArgumentParser,
    *,
    required: bool = False,
    help_text: str = f"The database. {DB_OPTION_NOTE}",
) -> None:
    parser.add_argument(
        "--db",
        required=required,
        help=help_text,
    )


def iter_parent_paths(start_path: Path) -> tuple[Path, ...]:
    resolved = start_path.expanduser().resolve()
    return (resolved, *resolved.parents)


def looks_like_repo_root(path: Path) -> bool:
    return (
        (path / "AGENTS.md").is_file()
        or (path / ".git").exists()
        or (path / ".foreman").exists()
    )


def discover_repo_root(start_path: Path | None = None) -> Path | None:
    base = start_path or Path.cwd()
    for candidate in iter_parent_paths(base):
        if looks_like_repo_root(candidate):
            return candidate
    return None


RUNTIME_DIR_REFUSAL = (
    "This is a task worktree or sandbox under Foreman's runtime directory: "
    "Foreman's database is out of its reach on purpose, so code run here "
    "cannot change it. Report work through the step's report; only the "
    "operator's checkout opens the database."
)


def configured_database() -> str | None:
    """The address ``foreman db setup`` wrote, or ``None``; Foreman's own container is started if it is not.

    A configuration that cannot be read is an error, never a reason to fall back
    to another database.
    """

    from ..domain.database_config import DatabaseConfigError, read_config

    try:
        config = read_config()
    except DatabaseConfigError as exc:
        raise CliResolutionError(str(exc)) from exc
    if config is None:
        return None
    if config.kind == "container" and config.state_dir is not None:
        from ..store.server_database import ServerContainer

        container = ServerContainer(state_dir=config.state_dir)
        # Started (after a reboot without lingering, or a stop) only when nothing listens on its socket.
        if not container.is_listening():
            container.ensure_running()
    return config.address


def named_database(explicit_db: str | None) -> str | None:
    """The database this command was told to use (``--db``, else the environment), as written."""

    # DB_ENV is the database a parent process works on, such as the dashboard
    # that runs a manager session (ADR-0022).
    return (
        explicit_db
        or (os.environ.get(DATABASE_URL_ENV) or "").strip()
        or (os.environ.get(DB_ENV) or "").strip()
        or None
    )


def resolve_db_path(
    explicit_db: str | None,
) -> str:
    """The database to open: always a ``postgresql://`` address."""

    named = named_database(explicit_db)
    if named:
        return require_database_address(named)

    if inside_runtime_dir(Path.cwd()):
        raise CliResolutionError(RUNTIME_DIR_REFUSAL)

    configured = configured_database()
    if configured is not None:
        return require_database_address(configured)

    raise CliResolutionError(
        "No database is set up for Foreman. Run `foreman db setup --container` "
        "(or `foreman db setup --existing`) on the server's machine, or pass `--db` a "
        "postgresql:// address. The commands of the server itself (`run`, `serve`, `dashboard`, "
        "`db`, `service`, `init` and the like) run only there. The commands that read and change "
        "a project's work run from any machine, with no database address, after "
        "`foreman login --server <address>`."
    )


def resolve_db_path_or_print(
    explicit_db: str | None,
) -> str | None:
    try:
        return resolve_db_path(explicit_db)
    except (CliResolutionError, NotADatabaseAddressError) as exc:
        print(redact_text(str(exc)), file=sys.stderr)
        return None


#: What each dead-letter kind means to the person reading it, and which command
#: clears it.
def describe_block(block: dict[str, Any]) -> str:
    """One line for a block's record: its kind, its step and where Unblock carries on."""

    parts = [f"Block: {block['kind']}"]
    if block.get("step"):
        parts.append(f"at step {block['step']}")
    if block.get("resume_at"):
        parts.append(f"resumes at {block['resume_at']}")
    elif block.get("route"):
        parts.append(f"chooses its route again ({block['route'].get('trigger')})")
    elif block["kind"] not in ("gate", "question"):
        parts.append("starts the workflow over")
    if block.get("write_scope"):
        parts.append(f"accepts {block['write_scope'].get('path_count') or 0} path(s) outside the role's scope")
    if block.get("range_unchecked"):
        parts.append("its range could not be checked")
    scope = block.get("scope") or "task"
    if block.get("scope_set_by"):
        parts.append(f"scope {scope}, set by {block['scope_set_by']} at {block.get('scope_set_at')}")
    else:
        parts.append(f"scope {scope}")
    return " | ".join(parts)


BLOCKED_KIND_HINTS = {
    "gate": "waiting for `foreman approve` or `foreman deny`",
    "question": "an agent asked a question; answer it with `foreman task answer`",
    "engine": "blocked by the engine; clear with `foreman task unblock`",
}


def format_task_counts(counts: dict[str, int]) -> str:
    return (
        "Tasks: "
        f"triage={counts['triage']} "
        f"todo={counts['todo']} "
        f"in_progress={counts['in_progress']} "
        f"blocked={counts['blocked']} "
        f"done={counts['done']} "
        f"cancelled={counts['cancelled']}"
    )


def format_run_totals(totals: dict[str, int | float]) -> str:
    return (
        f"Activity: runs={totals['run_count']} | "
        f"tokens={totals['total_token_count']} | "
        f"cost_usd={format_usd(float(totals['total_cost_usd']))} | "
        f"duration_ms={totals['total_duration_ms']}"
    )


def format_usd(value: float) -> str:
    return f"${value:.2f}"


def format_idle_timeout(value: float | None) -> str:
    if value is None:
        return "until interrupted"
    return f"{value:.1f}s of inactivity"


def format_step_visits(step_visit_counts: dict[str, int]) -> str:
    if not step_visit_counts:
        return "none"
    return ", ".join(f"{step}={count}" for step, count in step_visit_counts.items())


def truncate_text(text: str, *, limit: int = 96) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


def _version_words(version: dict[str, object]) -> str:
    """The version a gate decision was made on, for a line of ``foreman history``."""

    named = "" if version.get("named") else " (not named)"
    branch, base = version.get("branch_sha"), version.get("base_sha")
    if branch:
        base_part = f", default {str(base)[:7]}" if base else ""
        return f"at={str(branch)[:7]}{base_part}{named}"
    fingerprint = version.get("fingerprint")
    if fingerprint:
        run = f" run={version['plan_run_id']}" if version.get("plan_run_id") else ""
        return f"plan={str(fingerprint)[:7]}{run}{named}"
    return "version=none"


def format_event_details(event_type: str, payload: dict[str, object]) -> str:
    if event_type == "agent.command":
        command = str(payload.get("command", "")).strip()
        return truncate_text(command or "(no command recorded)")

    if event_type == "agent.file_change":
        path = str(payload.get("path", "")).strip()
        return path or "(no path recorded)"

    if event_type == "agent.message":
        text = str(payload.get("text", "")).strip()
        return truncate_text(text or "(no message text)")

    if event_type == "workflow.resumed":
        parts = []
        decision = str(payload.get("decision", "")).strip()
        next_step = str(payload.get("next_step", "")).strip()
        if decision:
            parts.append(f"decision={decision}")
        if next_step:
            parts.append(f"next={next_step}")
        if payload.get("deferred"):
            parts.append("deferred=yes")
        version = payload.get("version")
        if isinstance(version, dict):
            parts.append(_version_words(version))
        note = str(payload.get("note", "")).strip()
        if note:
            parts.append(f"note={truncate_text(note)}")
        return " | ".join(parts) if parts else "(no workflow details)"

    detail_keys = (
        "summary",
        "note",
        "message",
        "step",
        "trigger",
        "path",
        "command",
        "session_id",
        "error",
        "decision",
        "next_step",
    )
    parts = []
    for key in detail_keys:
        value = payload.get(key)
        if value in (None, "", []):
            continue
        parts.append(f"{key}={truncate_text(str(value))}")
    return " | ".join(parts) if parts else "(no payload details)"


def render_event_line(event_type: str, timestamp: str, role_id: str | None, payload: dict[str, object]) -> str:
    line = f"{timestamp} | {event_type}"
    if role_id:
        line = f"{line} | role={role_id}"
    return f"{line} | {format_event_details(event_type, payload)}"


def indented(text: str, spaces: int = 2) -> str:
    """``text`` as it is, each line after its first ``spaces`` in, so that it reads as part of what it follows."""

    return ("\n" + " " * spaces).join(text.splitlines())


def indent_lines(text: str, *, prefix: str = "    ") -> list[str]:
    if not text:
        return [f"{prefix}(empty)"]
    return [f"{prefix}{line}" for line in text.splitlines()]


def format_transcript_payload(event: Event) -> list[str]:
    payload = event.payload
    if not payload:
        return ["    {}"]

    if event.event_type == "agent.prompt":
        return indent_lines(str(payload.get("text", "")))

    if event.event_type == "agent.raw_output":
        stream = str(payload.get("stream", "")).strip() or "unknown"
        if "line" in payload:
            return [f"    stream={stream}", *indent_lines(str(payload.get("line", "")))]
        raw_message = json.dumps(payload.get("message"), indent=2, sort_keys=True)
        return [f"    stream={stream}", *indent_lines(raw_message)]

    if event.event_type in ("engine.test_output", "engine.command_output"):
        stream = str(payload.get("stream", "")).strip() or "unknown"
        return [f"    stream={stream}", *indent_lines(str(payload.get("text", "")))]

    if event.event_type in ("engine.test_run", "engine.command_run", PLAN_CHECKS_RUN_EVENT):
        lines = [
            f"    command={payload.get('command', '')}",
            f"    exit_code={payload.get('exit_code', '')}",
        ]
        report = payload.get("report")
        if isinstance(report, dict):
            lines.append(
                "    tests="
                + " ".join(f"{key}={report.get(key, 0)}" for key in ("tests", "passed", "failed", "skipped"))
            )
        before = payload.get("checks_before")
        if isinstance(before, dict):
            lines.append(f"    checks_before={before.get('outcome', '')}")
            lines.extend(indent_lines(evidence_text(before, payload.get("head_sha")), prefix="      "))
        plan_checks = payload.get("plan_checks")
        if isinstance(plan_checks, dict):
            lines.append(f"    plan_checks={plan_checks.get('outcome', '')}")
            lines.extend(f"      {check_text(check)}" for check in plan_checks.get("checks") or [])
        if "stdout" in payload:
            lines.append("    stdout:")
            lines.extend(indent_lines(str(payload.get("stdout", "")), prefix="      "))
        if "stderr" in payload:
            lines.append("    stderr:")
            lines.extend(indent_lines(str(payload.get("stderr", "")), prefix="      "))
        if "output_tail" in payload:
            lines.append("    output_tail:")
            lines.extend(indent_lines(str(payload.get("output_tail", "")), prefix="      "))
        return lines

    return indent_lines(json.dumps(payload, indent=2, sort_keys=True))


def render_board_task_line(task_id: str, title: str, task_type: str, details: list[str]) -> str:
    parts = [task_id, task_type, title]
    parts.extend(detail for detail in details if detail)
    return f"- {' | '.join(parts)}"


def format_watch_activity_totals(totals: dict[str, int | float]) -> str:
    return format_run_totals(totals)


def format_setting_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True)


def parse_config_value(raw_value: str) -> Any:
    normalized = raw_value.strip()
    lowered = normalized.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in {"null", "none"}:
        return None
    try:
        return int(normalized)
    except ValueError:
        pass
    try:
        return float(normalized)
    except ValueError:
        pass
    if normalized.startswith(("{", "[", '"')):
        try:
            return json.loads(normalized)
        except json.JSONDecodeError:
            pass
    return raw_value


def parse_config_assignment(raw_assignment: str) -> tuple[str, Any]:
    if "=" not in raw_assignment:
        raise CliResolutionError("Configuration assignment must use key=value syntax.")

    key, raw_value = raw_assignment.split("=", 1)
    key = key.strip()
    if not key:
        raise CliResolutionError("Configuration key cannot be empty.")
    return key, parse_config_value(raw_value)


def resolve_project_or_print(store: ForemanStore, project_id: str) -> Project | None:
    project = store.get_project(project_id)
    if project is None:
        print(f"Unknown project: {project_id}", file=sys.stderr)
        return None
    return project


def resolve_sprint_or_print(store: ForemanStore, sprint_id: str) -> Sprint | None:
    sprint = store.get_sprint(sprint_id)
    if sprint is None:
        print(f"Unknown sprint: {sprint_id}", file=sys.stderr)
        return None
    return sprint


def resolve_task_or_print(
    store: ForemanStore, task_ref: str, *, project_id: str | None = None
) -> Task | None:
    """Find a task by its id or its key (``FOR-56``); print why when none is found.

    An id wins. A key is looked up in ``project_id`` when the command knows the
    project; a key several projects carry is refused, naming them.
    """

    task = store.get_task(task_ref)
    if task is not None:
        return task
    matches = store.find_tasks_by_key(task_ref, project_id=project_id)
    if len(matches) == 1:
        return matches[0]
    if matches:
        listing = ", ".join(f"{match.project_id} ({match.id})" for match in matches)
        print(
            f"The key {task_ref} is in several projects: {listing}. "
            "Give the task's id instead.",
            file=sys.stderr,
        )
        return None
    print(f"Unknown task: {task_ref}", file=sys.stderr)
    return None


def select_task_creation_sprint(store: ForemanStore, project_id: str) -> Sprint | None:
    active_sprint = store.get_active_sprint(project_id)
    if active_sprint is not None:
        return active_sprint
    planned_sprints = [
        sprint for sprint in store.list_sprints(project_id) if sprint.status == "planned"
    ]
    return planned_sprints[0] if planned_sprints else None


def role_outcomes(roles: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """Map loaded roles to the outcomes they declare, for workflow validation."""

    return {role_id: role.completion.outcomes for role_id, role in roles.items()}


def task_workflow_step_ids(store: ForemanStore, task: Task) -> set[str] | None:
    """Return the step ids of a task's workflow: the one it started with (ADR-0053).

    Returns ``None`` (after printing) when workflows cannot be loaded so callers
    can surface the failure as a non-zero exit.
    """

    try:
        workflow = task_workflow(store, task)
    except (RoleLoadError, WorkflowLoadError) as exc:
        print(f"Failed to load workflow definitions: {exc}", file=sys.stderr)
        return None
    if workflow is None:
        print(f"Task {task.task_key or task.id} has no workflow its project defines.", file=sys.stderr)
        return None
    return {step.id for step in workflow.steps}


def cli_mutations(store: ForemanStore) -> Mutations:
    """Return the shared mutation service, stamped as the CLI and the OS user.

    Inside a manager session (ADR-0022) the role is ``manager``, not a
    person's: the command table already refuses what changes state there,
    and a change only a person may make (deciding a finding, ADR-0045) is
    refused by the mutation layer too.
    """

    from .acting import acting_name, acting_person

    role = "manager" if manager_session() is not None else "human"
    return Mutations(
        store, via="cli", actor=acting_name(store), role=role, person=acting_person(store)
    )


def set_handler(
    parser: argparse.ArgumentParser, handler: Handler, command_path: str
) -> argparse.ArgumentParser:
    parser.set_defaults(handler=handler, command_path=command_path)
    return parser


def token_split_parts(usage: dict[str, int] | None) -> list[str]:
    """Return ``key=value`` parts for a token split, or nothing when it is empty."""

    if not usage or not any(usage.values()):
        return []
    return [
        f"in={usage.get('input', 0)}",
        f"out={usage.get('output', 0)}",
        f"cache_read={usage.get('cache_read', 0)}",
        f"cache_write={usage.get('cache_creation', 0)}",
    ]


def read_or_print(
    args: argparse.Namespace,
    read: Callable[[ForemanStore], dict[str, Any]],
    *,
    api_read: Callable[[Any], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Run one service read via the server API (when signed in) or the local store."""

    if api_read is not None:
        client = resolve_api_client(args)
        if client is not None:
            return api_call_or_print(lambda: api_read(client))

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return None
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            # A person is shown by login, as in the dashboard (ADR-0050 section 4).
            return show_actors(store, read(store))
        except (NotFoundError, InvalidRequestError) as exc:
            print(str(exc), file=sys.stderr)
            return None


def add_responsible_options(parser: argparse.ArgumentParser) -> None:
    """``--responsible`` and ``--no-responsible`` of a command that makes a task."""

    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--responsible",
        metavar="LOGIN",
        help="The person responsible for it. Defaults to you, when you are signed in "
        "(`foreman login`).",
    )
    group.add_argument(
        "--no-responsible",
        action="store_true",
        help="Name nobody: it is the project's owners'.",
    )


def responsible_from_args(store: ForemanStore, args: argparse.Namespace) -> object:
    """Who the command names as responsible: a person's id, nobody, or the filer."""

    if getattr(args, "no_responsible", False):
        return None
    login = getattr(args, "responsible", None)
    return person_named(store, login) if login else THE_FILER


def person_named(store: ForemanStore, login: str) -> str:
    """The id of the person with this login (or id); refused when there is none."""

    try:
        return str(named_person(store, login))
    except InvalidRequestError as exc:
        raise MutationError(str(exc)) from exc


def describe_kept_worktree(kept: dict[str, Any]) -> str:
    """Why a finished task's worktree is still there: what it holds that is on no branch."""

    return f"Worktree kept: it holds {kept['holds']}. Save what you want, then run `foreman worktree prune`."

"""Projects: init, list, show, config."""

from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path

from ..definitions.layers import project_definitions, workspace_definitions
from ..definitions.needs import workflow_need_errors
from ..definitions.roles import RoleLoadError
from ..definitions.workflow_choice import label_step_errors, label_steps_nowhere
from ..definitions.workflows import WorkflowLoadError
from ..domain.models import Project
from ..domain.policy import POLICY_DECISIONS, PolicyMatrix
from ..domain.settings import ProjectSettings, SettingsError, settings_of
from ..domain.workflow_rules import shadow_warnings
from ..engine.limits import step_time_limit
from ..mutations import MutationError
from ..mutations.gates import GateWait, gate_waits
from ..mutations.projects import PROJECT_EDIT_FIELDS, SettingError
from ..repo.scaffold import (
    DEFAULT_DEFAULT_BRANCH,
    DEFAULT_WORKFLOW_ID,
    ScaffoldError,
    default_project_settings,
    default_test_command,
    detect_repo_layouts,
    new_project_settings,
    resolve_spec_path,
    scaffold_repository,
    suggested_test_commands,
)
from ..services import Services
from ..services.ci import ci_status
from ..store import ForemanStore, redacted_address
from .ci import ci_lines
from .remote import api_call_or_print, quote_segment, resolve_api_client
from .common import (
    read_or_print,
    DB_OPTION_NOTE,
    CliResolutionError,
    add_db_option,
    add_json_option,
    cli_mutations,
    format_run_totals,
    format_setting_value,
    format_task_counts,
    parse_config_assignment,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)


def handle_init(args: argparse.Namespace) -> int:
    """Handle ``foreman init``."""

    repo_path = Path(args.repo_path).expanduser().resolve()
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    try:
        spec_reference, _ = resolve_spec_path(repo_path, args.spec)
    except ScaffoldError as exc:
        print(f"Failed to initialize project: {exc}", file=sys.stderr)
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        existing = store.find_project_by_repo_path(str(repo_path))
        # The roles and workflows the project will run with (ADR-0024): its
        # own over the workspace's over the shipped ones. A project not yet
        # registered runs with the workspace's.
        try:
            definitions = (
                workspace_definitions(store)
                if existing is None
                else project_definitions(store, existing.id)
            )
        except (RoleLoadError, WorkflowLoadError) as exc:
            print(f"Failed to initialize project: {exc}", file=sys.stderr)
            return 1
        workflows = definitions.workflows
        workflow_id = args.workflow or (
            existing.workflow_id if existing is not None else DEFAULT_WORKFLOW_ID
        )
        workflow = workflows.get(workflow_id)
        if workflow is None:
            print(f"Unknown workflow: {workflow_id}", file=sys.stderr)
            return 1
        # A new project is checked with the labels it will name.
        named = (
            settings_of(existing)
            if existing is not None
            else ProjectSettings.from_raw(new_project_settings())
        )
        unnamed = workflow.route_project_errors(labels=named.labels, path_groups=named.path_groups)
        if existing is not None:
            # A project not yet registered may use no resource yet (ADR-0051 decision 9).
            unnamed += workflow_need_errors(store, existing, workflow, named)
            unnamed += label_step_errors(
                store,
                dataclasses.replace(existing, workflow_id=workflow_id),
                named,
                workflows,
                already=label_steps_nowhere(store, existing, named, workflows),
            )
        elif any(step.needs for step in workflow.steps):
            unnamed.append(
                "its steps need resources, and a project not yet registered may use none; "
                "register it with another workflow, name the resources, then change its workflow."
            )
        unnamed += workflow.merge_requires_errors()
        if unnamed:
            print(f"Workflow {workflow_id} cannot be used by this project: {' '.join(unnamed)}", file=sys.stderr)
            return 1

        default_branch = args.default_branch or (
            existing.default_branch if existing is not None else DEFAULT_DEFAULT_BRANCH
        )
        # Named, kept, or taken from the stacks the repository shows: a
        # repository with none gets no test command rather than Python's
        # (FOR-F1).
        test_command = args.test_command or (
            settings_of(existing).test_command if existing is not None else ""
        )
        if not test_command.strip():
            test_command = default_test_command(repo_path)

        try:
            scaffold_result = scaffold_repository(
                repo_path,
                project_name=args.name,
                spec_path=spec_reference,
                default_branch=default_branch,
                test_command=test_command,
            )
        except ScaffoldError as exc:
            print(f"Failed to initialize project: {exc}", file=sys.stderr)
            return 1

        if existing is None:
            settings = new_project_settings(test_command=test_command)
        else:
            settings = dict(existing.settings)
            for key, value in default_project_settings(test_command=test_command).items():
                settings.setdefault(key, value)
        settings["test_command"] = test_command

        mutations = cli_mutations(store)
        if existing is None:
            project = mutations.register_project(
                name=args.name,
                repo_path=str(repo_path),
                workflow_id=workflow_id,
                settings=settings,
                spec_path=spec_reference,
                methodology=workflow.methodology,
                default_branch=default_branch,
            )
        else:
            project = mutations.reregister_project(
                existing,
                name=args.name,
                spec_path=spec_reference,
                methodology=workflow.methodology,
                workflow_id=workflow_id,
                default_branch=default_branch,
                settings=settings,
            )
        db_path = store.db_path

    lines = [
        "Initialized project" if existing is None else "Updated project",
        f"Database: {redacted_address(str(db_path))}",
        f"Project ID: {project.id}",
        f"Project name: {project.name}",
        f"Repo: {project.repo_path}",
        f"Spec: {project.spec_path}",
        f"Workflow: {project.workflow_id}",
        f"Default branch: {project.default_branch}",
    ]
    if test_command.strip():
        lines.append(f"Test command: {test_command.strip()}")
    else:
        # Said plainly: a task waits at its test step until there is one.
        lines.append(
            "Test command: none. Foreman found no test command it can stand behind; "
            "a task waits at its test step until you set one: "
            f"foreman config {project.id} --set test_command=..."
        )
        for suggestion in suggested_test_commands(detect_repo_layouts(repo_path)):
            lines.append(f"Detected, as a suggestion only: {suggestion}")
    lines.append("Scaffold:")
    for artifact in scaffold_result.artifacts:
        lines.append(f"{artifact.path} | {artifact.action}")
    print_lines(*lines)
    return 0


def handle_projects(args: argparse.Namespace) -> int:
    """Handle ``foreman projects``."""

    listing = read_or_print(
        args,
        lambda store: Services(store).reports.projects(),
        api_read=lambda api: api.get("/reports/projects"),
    )
    if listing is None:
        return 1
    if getattr(args, "as_json", False):
        print_json({**listing, "projects": [
            {key: value for key, value in row.items() if key != "active_sprint_title"}
            for row in listing["projects"]
        ]})
        return 0

    lines = ["Projects", f"Database: {redacted_address(str(listing['database']))}"]
    if not listing["projects"]:
        lines.extend(
            [
                "No projects are tracked yet.",
                "Use `foreman init <repo_path> --name <name> --spec <path>` to register a project, or pass `--db <address>` to inspect another database.",
            ]
        )
    for project in listing["projects"]:
        task_counts = project["task_counts"]
        lines.append(
            f"{project['id']} | {project['name']} | workflow={project['workflow_id']} | "
            f"active_sprint={project['active_sprint_title'] or 'none'}"
        )
        lines.append(
            f"repo={project['repo_path']} | "
            f"triage={task_counts['triage']} "
            f"todo={task_counts['todo']} "
            f"in_progress={task_counts['in_progress']} "
            f"blocked={task_counts['blocked']} "
            f"done={task_counts['done']} "
            f"cancelled={task_counts['cancelled']}"
        )

    print_lines(*lines)
    return 0

def handle_project(args: argparse.Namespace) -> int:
    """Handle ``foreman project``."""

    project = read_or_print(
        args,
        lambda store: Services(store).reports.project(args.project_id),
        api_read=lambda api: api.get(f"/projects/{quote_segment(args.project_id)}/report"),
    )
    if project is None:
        return 1
    if args.as_json:
        print_json(project)
        return 0

    active = project["active_sprint"]
    lines = [
        "Project",
        f"Database: {redacted_address(str(project['database']))}",
        f"Project: {project['id']} | {project['name']}",
        f"Repo: {project['repo_path']}",
        f"Spec: {project['spec_path'] or 'n/a'}",
        (
            f"Workflow: {project['workflow_id']} | methodology={project['methodology']} | "
            f"default_branch={project['default_branch']}"
        ),
        f"Active sprint: {active['id']} | {active['title']}" if active else "Active sprint: none",
        f"Sprints: {project['sprint_count']}",
        format_task_counts(project["task_counts"]),
        format_run_totals(project["totals"]),
        "Settings:",
    ]
    if not project["settings"]:
        lines.append("- none")
    for key in sorted(project["settings"]):
        lines.append(f"- {key}={format_setting_value(project['settings'][key])}")
    print_lines(*lines)
    return 0

def handle_config(args: argparse.Namespace) -> int:
    """Handle ``foreman config``."""

    client = resolve_api_client(args)
    if client is not None:
        return _handle_config_remote(args, client)

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1

        assignment_summary = None
        waiting_before = {wait.task.id: wait for wait in gate_waits(store, project)}
        if args.config_set:
            try:
                key, value = parse_config_assignment(args.config_set)
            except CliResolutionError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            # The project's own fields (its workflow, default branch, spec path
            # and autonomy level) are columns of the project, not settings:
            # stored as a setting, one would be shown and never used.
            change = (
                {"fields": {key: value}}
                if key in PROJECT_EDIT_FIELDS
                else {"settings": {key: value}}
            )
            try:
                project = cli_mutations(store).change_project(project, host_level=True, **change)
            except SettingError as exc:
                print(f"Invalid setting {key}: {exc.detail}", file=sys.stderr)
                return 1
            except MutationError as exc:
                print(f"Invalid setting {key}: {exc}", file=sys.stderr)
                return 1
            assignment_summary = f"{key}={format_setting_value(value)}"
        time_limit_lines = _step_time_limit_lines(store, project)
        waiting = gate_waits(store, project)
        still = {wait.task.id for wait in waiting}
        ci = ci_status(store, project)
        released = [
            wait for task_id, wait in waiting_before.items() if task_id not in still
        ]
        db_path = store.db_path

    lines = [
        "Updated config" if assignment_summary is not None else "Config",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        f"Workflow: {project.workflow_id} | default_branch={project.default_branch}",
    ]
    if assignment_summary is not None:
        lines.append(f"Changed: {assignment_summary}")
    lines.append("Settings:")
    if not project.settings:
        lines.append("- none")
    else:
        for key in sorted(project.settings):
            lines.append(f"- {key}={format_setting_value(project.settings[key])}")
    lines.extend(ci_lines(ci))
    lines.extend(time_limit_lines)
    lines.extend(_policy_matrix_lines(project))
    lines.extend(_workflow_rules_lines(project))
    lines.extend(_gate_wait_lines(released, waiting))
    print_lines(*lines)
    return 0


def _handle_config_remote(args: argparse.Namespace, client) -> int:
    pid = quote_segment(args.project_id)
    assignment_summary = None
    if args.config_set:
        try:
            key, value = parse_config_assignment(args.config_set)
        except CliResolutionError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        body = {key: value} if key in PROJECT_EDIT_FIELDS else {"settings": {key: value}}
        data = api_call_or_print(lambda: client.patch(f"/projects/{pid}/settings", body))
        if data is None:
            return 1
        assignment_summary = f"{key}={format_setting_value(value)}"
    else:
        data = api_call_or_print(lambda: client.get(f"/projects/{pid}/settings"))
        if data is None:
            return 1
    project_info = api_call_or_print(lambda: client.get(f"/projects/{pid}"))
    if project_info is None:
        return 1
    policy_info = api_call_or_print(lambda: client.get(f"/projects/{pid}/policy"))
    if policy_info is None:
        return 1
    settings_dict = data.get("settings") or {}
    lines = [
        "Updated config" if assignment_summary is not None else "Config",
        f"Server: {client.server}",
        f"Project: {project_info['id']} | {project_info['name']}",
        f"Workflow: {data['workflow_id']} | default_branch={data['default_branch']}",
    ]
    if assignment_summary is not None:
        lines.append(f"Changed: {assignment_summary}")
    lines.append("Settings:")
    if not settings_dict:
        lines.append("- none")
    else:
        for key in sorted(settings_dict):
            lines.append(f"- {key}={format_setting_value(settings_dict[key])}")
    # A server of the version before says nothing of CI.
    lines.extend(ci_lines(data["ci"]) if data.get("ci") else [])
    lines.append("Policy matrix:")
    for decision in POLICY_DECISIONS:
        entry = (policy_info.get("defaults") or {}).get(decision, {})
        origin = "set" if entry.get("source") == "project_default" else "default"
        lines.append(f"- {decision}={entry.get('value')} ({origin})")
    rules = policy_info.get("rules") or {}
    if not rules:
        lines.append("Policy rules: none")
    else:
        lines.append("Policy rules:")
        for task_type in sorted(rules):
            rule = rules[task_type]
            joined = " ".join(f"{d}={rule[d]}" for d in POLICY_DECISIONS if d in rule)
            lines.append(f"- {task_type}: {joined}")
    print_lines(*lines)
    return 0


def _step_time_limit_lines(store: ForemanStore, project: Project) -> list[str]:
    """The time limit each agent step of the project's workflow runs with, and its source (FOR-223)."""

    try:
        settings = settings_of(project)
    except SettingsError as exc:
        return [f"Step time limits: unknown, the settings are not valid: {exc}"]
    if settings.time_limit_per_run_off:
        rule = "time_limit_per_run_minutes=off: no step has a time limit"
    elif settings.time_limit_per_run_minutes > 0:
        rule = (
            f"time_limit_per_run_minutes={settings.time_limit_per_run_minutes}: "
            "every step, whatever its role's timeout_minutes"
        )
    else:
        rule = (
            "time_limit_per_run_minutes=0: each role's timeout_minutes "
            "(set a number of minutes for every step, or off for no limit)"
        )
    lines = [f"Step time limits: {rule}"]
    try:
        definitions = project_definitions(store, project.id)
    except (RoleLoadError, WorkflowLoadError) as exc:
        lines.append(f"- the workflow could not be loaded: {exc}")
        return lines
    workflow = definitions.workflows.get(project.workflow_id)
    if workflow is None:
        lines.append(f"- workflow {project.workflow_id} not found")
        return lines
    for step in workflow.steps:
        role = definitions.roles.get(step.role)
        if role is None:
            continue  # a built-in step (_builtin:...) runs no agent
        limit = step_time_limit(project, role_timeout_minutes=role.completion.timeout_minutes)
        lines.append(f"- {step.id} ({role.id}): {limit.describe()}")
    return lines


def _workflow_rules_lines(project: Project) -> list[str]:
    """Which workflow a task gets (ADR-0053 decision 1): its own, the first matching rule's, the project's."""

    try:
        rules = settings_of(project).workflow_rules
    except SettingsError:
        return []  # said with the step time limits above
    if not rules:
        return [f"Workflow rules: none (a task without its own workflow gets {project.workflow_id})"]
    lines = ["Workflow rules (the first that matches a task without its own workflow chooses):"]
    lines.extend(f"{position}. {rule.describe()}" for position, rule in enumerate(rules, start=1))
    lines.append(f"Otherwise: {project.workflow_id}")
    lines.extend(f"Warning: {warning}" for warning in shadow_warnings(rules))
    return lines


def _task_label(wait: GateWait) -> str:
    return wait.task.task_key or wait.task.id


def _gate_wait_lines(released: list[GateWait], waiting: list[GateWait]) -> list[str]:
    """Which tasks a change let go from their gate, and which still wait for a person (FOR-F6)."""

    lines: list[str] = []
    if released:
        lines.append("Released from their gate, for the engine to decide by policy:")
        lines.extend(f"- {_task_label(wait)} at {wait.step}" for wait in released)
    if waiting:
        lines.append("Waiting for a person at a gate:")
        for wait in waiting:
            if wait.decision is None:
                why = "this gate always asks a person"
            else:
                why = f"{wait.policy}={wait.decision.value} ({wait.decision.source.replace('_', ' ')})"
            lines.append(f"- {_task_label(wait)} at {wait.step}: {why}")
    return lines


def _policy_matrix_lines(project: Project) -> list[str]:
    """Render the project's policy matrix: the defaults and the type rules."""

    matrix = PolicyMatrix.for_project(project)
    described = matrix.describe()
    lines = ["Policy matrix:"]
    for decision in POLICY_DECISIONS:
        entry = described["defaults"][decision]
        origin = "set" if entry["source"] == "project_default" else "default"
        lines.append(f"- {decision}={entry['value']} ({origin})")
    rules = described["rules"]
    if not rules:
        lines.append("Policy rules: none")
    else:
        lines.append("Policy rules:")
        for task_type in sorted(rules):
            rule = rules[task_type]
            joined = " ".join(f"{d}={rule[d]}" for d in POLICY_DECISIONS if d in rule)
            lines.append(f"- {task_type}: {joined}")
    return lines


def register_init(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman init` to the parser."""

    init_parser = subparsers.add_parser(
        "init",
        help="Initialize a repository for Foreman.",
    )
    init_parser.add_argument("repo_path", help="Path to the target repository.")
    init_parser.add_argument("--name", required=True, help="Human-readable project name.")
    init_parser.add_argument("--spec", required=True, help="Path to the project spec.")
    add_db_option(
        init_parser,
        help_text="The database to initialize or update: its postgresql:// address. Defaults to the database `foreman db setup` configured.",
    )
    init_parser.add_argument(
        "--workflow",
        default=None,
        help="Workflow identifier to assign to the project. Defaults to `development` for new projects; use `development_secure` to require a security review step before test and merge.",
    )
    init_parser.add_argument(
        "--default-branch",
        default=None,
        help="Default branch for the target repository. Defaults to `main` for new projects.",
    )
    init_parser.add_argument(
        "--test-command",
        default=None,
        help="Override the persisted test command for the initialized project.",
    )
    set_handler(init_parser, handle_init, "init")



def register_projects(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman projects` to the parser."""

    projects_parser = subparsers.add_parser(
        "projects",
        help="List tracked projects.",
    )
    add_db_option(projects_parser)
    add_json_option(projects_parser)
    set_handler(projects_parser, handle_projects, "projects")



def register_project(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman project` to the parser."""

    project_parser = subparsers.add_parser(
        "project",
        help="Inspect one project.",
    )
    project_parser.add_argument("project_id", help="Project identifier.")
    add_db_option(
        project_parser,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    add_json_option(project_parser)
    set_handler(project_parser, handle_project, "project")



def register_config(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman config` to the parser."""

    config_parser = subparsers.add_parser(
        "config",
        help="Inspect or mutate project configuration.",
    )
    config_parser.add_argument("project_id", help="Project identifier.")
    config_parser.add_argument(
        "--set",
        dest="config_set",
        help=(
            "Configuration assignment in key=value form: a setting, or one of the "
            f"project's own fields ({', '.join(PROJECT_EDIT_FIELDS)})."
        ),
    )
    add_db_option(
        config_parser,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(config_parser, handle_config, "config")


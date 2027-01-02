"""Explicit project settings validation for Foreman."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .childenv import (  # noqa: F401 - some re-exported
    DATABASE_ENV,
    DATABASE_URL_ENV,
    keep_from_children,
    refuses_database_variable,
    without_database_env,
)
from .chosen_tests import command_problem
from .labels import LabelError, parse_labels, parse_path_groups
from .models import TASK_TYPES, Project
from .workflow_rules import WorkflowRule, WorkflowRuleError, parse_workflow_rules
from .policy import (
    POLICY_DECISIONS,
    POLICY_DEFAULTS,
    POLICY_VALUES,
    is_valid_value,
)


# Settings that decide where Foreman writes on the host, or where it sends data
# and credentials. They are changed by an operator at a terminal (`foreman
# config <project> --set key=value`), never over the dashboard API (ADR-0017).
# The test command is not one of them since 2026-11-19 (the owner): whoever may
# use the dashboard already starts agents that run commands on this host.
HOST_LEVEL_SETTINGS: frozenset[str] = frozenset(
    {
        "worktree_setup_command",
        "worktree_root",
        "worktree_link_paths",
        "context_dir",
        "merge_push_remote",
        # Which of the server's variables is sent to the forge as a token.
        "ci_token_env",
        "agent_env_passthrough",
        "sandbox_allowed_hosts",
        "sandbox_read_paths",
        "sandbox_allow_unix_sockets",
        "sandbox_database_copy",
        "agent_test_postgres",
        "steps_run_on",
        "sandboxed_steps_run_on",
        "tests_run_on",
        "worker_labels",
        # How many tasks of a project this server runs at once, at most: the
        # machine's capacity and the subscription's (ADR-0051 decision 1).
        "max_parallel_tasks",
    }
)


def changed_host_level_settings(
    current: dict[str, Any], updates: dict[str, Any]
) -> tuple[str, ...]:
    """Return the host-level keys ``updates`` would change, sorted.

    A client that sends back the settings it read is not changing anything, so
    a key counts only when its value differs. An absent key and an empty value
    are the same setting.
    """

    def normalized(value: Any) -> Any:
        if value is None or value == "" or value == [] or value == ():
            return None
        return list(value) if isinstance(value, tuple) else value

    return tuple(
        sorted(
            key
            for key in HOST_LEVEL_SETTINGS
            if key in updates and normalized(updates[key]) != normalized(current.get(key))
        )
    )


class SettingsError(ValueError):
    """Raised when project settings fail validation."""


#: What a step is given when its project asks for a Postgres to test against
#: (``tests/postgres_support.py`` reads them).
TEST_POSTGRES_URL_ENV = "FOREMAN_TEST_POSTGRES_URL"
REQUIRE_POSTGRES_ENV = "FOREMAN_REQUIRE_POSTGRES"

#: Names that may not be linked into a worktree: Foreman's runtime directory
#: (and any legacy database file with that prefix) and the repository itself.
_UNLINKABLE_PREFIXES: tuple[str, ...] = (".foreman", ".git")


def settings_of(project: Project) -> ProjectSettings:
    """Return a project's settings, validated and typed.

    This is the one way engine code reads a setting. The raw ``settings``
    dict on a project is what is stored; reading it directly means repeating
    the default and the type handling at every call site, and they drift.
    Raises ``SettingsError`` when a stored value is invalid.
    """

    settings = ProjectSettings.from_raw(project.settings or {})
    keep_from_children(settings.ci_token_env)
    return settings


@dataclass
class ProjectSettings:
    """Validated project settings.

    All fields are optional and have safe defaults. If raw settings contain
    invalid values, validation raises SettingsError.
    """

    task_selection_mode: str = "directed"
    max_autonomous_tasks: int = 5
    # How many of the project's tasks may be under way at once (ADR-0051
    # decision 1): each holds a place from its start until it is done,
    # cancelled or blocked by a failure; one stopped at a gate keeps it. 1 is
    # one task at a time (ADR-0039). ``places_in_force`` cuts it to the
    # ceiling below.
    parallel_tasks: int = 1
    # The ceiling an operator sets on ``parallel_tasks``, host-level
    # (ADR-0017): a project's value above it is cut to it.
    max_parallel_tasks: int = 3
    max_step_visits: int = 5
    # The most findings and tasks one task's agents may file by signal,
    # over all its runs (ADR-0045 section 4), and, counted apart, the most
    # resources they may report. 0 lets them file none.
    max_filings_per_task: int = 10
    # Notes for whoever works next (ADR-0053 decision 7): off, an agent's
    # ``note`` and ``note_wrong`` signals, and a finding's note, are refused
    # and its prompt says nothing of notes. ``note_acceptance``: which notes
    # a step may be shown, ``reported`` (an agent's at once) or ``kept``
    # (only those a person kept). ``max_notes_per_step``: at most how many
    # notes a step is given, kept ones first, then the newest (0 shows none).
    notes: bool = False
    note_acceptance: str = "reported"
    max_notes_per_step: int = 8
    test_command: str = ""
    # The project's own way to run only some test files, with ``{tests}`` where
    # they go (``domain/chosen_tests.py``): a planner's checks are shown to fail
    # with it before the work starts. Empty: they are not run, and nothing says
    # that they failed. It runs where the tests run, within their time limit.
    chosen_tests_command: str = ""
    # Wall-clock cap for _builtin:run_tests; 0 disables the timeout.
    test_timeout_seconds: int = 1800
    # A step's time limit (FOR-223): above zero, the project's, in minutes,
    # for every step; 0, each role's own ``timeout_minutes``. The setting's
    # value ``"off"`` sets no limit at all: then ``time_limit_per_run_off``
    # is true and the minutes are 0. ``foreman.engine.limits.step_time_limit``
    # applies the rule.
    time_limit_per_run_minutes: int = 0
    time_limit_per_run_off: bool = False
    cost_limit_per_task_usd: float = 0.0
    cost_limit_per_sprint_usd: float = 0.0
    time_limit_per_task_ms: int = 0
    # Retention is opt-in: ``None`` disables that pruning type.  Audit-grade
    # events (decisions, evidence) are not yet separated from telemetry, so
    # the engine must never prune by default.
    event_retention_days: int | None = None
    run_retention_days: int | None = None
    prompt_retention_days: int | None = None
    # Engine resilience knobs read by the orchestrator.
    max_infra_retries: int = 3
    #: How long a worker may be silent before the server takes its step as
    #: lost. A worker renews every 15 seconds; a link that drops for longer
    #: than this loses the step, which is then run again.
    worker_step_lease_seconds: int = 180
    # Where an agent's step runs (ADR-0047 section 4): started by the engine
    # itself, or sent to a worker that has every label in ``worker_labels``.
    steps_run_on: str = "engine"
    # Where a step that must be sandboxed runs when ``steps_run_on`` is
    # ``worker``: on a worker too, or kept on the server (``engine``), for a
    # project whose workers have no sandbox (Windows). ADR-0047 section 5.
    sandboxed_steps_run_on: str = "worker"
    # Where the test step's command runs: on the server, in the task's
    # worktree, or on a worker, in a copy of the task's commit, for a project
    # whose tests need what only the worker's machine has.
    tests_run_on: str = "engine"
    worker_labels: tuple[str, ...] = ()
    active_run_recovery_timeout_minutes: int = 0
    context_dir: str = ""
    # Where the per-task git worktrees live. Empty means the default,
    # ``<repo>/.foreman/worktrees``; an absolute path puts them elsewhere.
    worktree_root: str = ""
    # Repository-relative paths symlinked from the operator's checkout into
    # every new worktree. A worktree is a clean checkout, so ignored local
    # tooling a test command needs (``venv``, ``node_modules``) is not there
    # unless it is named here. Prefer ``worktree_setup_command``: a link
    # shares the operator's environment rather than isolating from it.
    worktree_link_paths: tuple[str, ...] = ()
    # Ceiling on how many task worktrees may exist at once. The engine
    # reclaims clean, idle trees oldest-first to stay under it; 0 disables
    # the cap. See ADR-0012.
    max_live_worktrees: int = 4
    # Shell command run once inside each newly created worktree, before any
    # step runs there, to build that tree's own environment.
    worktree_setup_command: str = ""
    # Wall-clock cap for ``worktree_setup_command``; 0 disables the timeout.
    worktree_setup_timeout_seconds: int = 1800
    completion_guard_enabled: bool = True
    # When a sprint is finished, a note listing its tasks is committed to
    # ``docs/checkpoints/<tag>.md`` before the sprint is tagged (spec 6.4).
    write_checkpoint_notes: bool = False
    # When a sprint is finished, ``CHANGELOG.md`` gets a section built from the
    # ``changes/`` files, which are removed, in the checkpoint's commit
    # (ADR-0040). Off: the file and ``changes/`` are left as they are.
    generate_changelog: bool = False
    # Foreman writes ``docs/STATUS.md`` and ``docs/sprints/current.md`` from its
    # database when a sprint starts and when it finishes (in the checkpoint's
    # commit), the finished sprint's archive copy, and with the finish and
    # ``foreman copies`` ``docs/sprints/backlog.md`` from its backlog (ADR-0040).
    # Off: the files are left to whoever edits them.
    generate_copies: bool = False
    # The repository folder whose ADRs are numbered when a task merges and
    # whose index is generated (ADR-0040). Empty: none. A project without the
    # folder is left alone.
    adr_dir: str = "docs/adr"
    # The git remote the default branch is pushed to after each merge.
    # Empty: merges stay on this machine. Host-level: it makes the engine
    # write to another machine with this host's git credentials.
    merge_push_remote: str = ""
    # Whether what CI said of the default branch's commits is read from the
    # forge the repository's remote is at, and a failure told to a person
    # (ADR ci-on-the-default-branch). On: where the remote can be read.
    read_ci: bool = True
    # The name of the server's environment variable that holds the token to
    # read it with. Empty: without one, which a public repository allows.
    # Host-level: it says which of this machine's secrets is sent out.
    ci_token_env: str = ""
    # Names of host environment variables passed to every agent process on
    # top of the short list all agents get (ADR-0023). Host-level: it hands
    # this machine's secrets to an agent.
    agent_env_passthrough: tuple[str, ...] = ()
    # Hosts a sandboxed step (the code reviewer) may reach over the network,
    # as names or ``*.example.com`` patterns. Empty: none; localhost always
    # works. Host-level: it opens the sandbox to the network (ADR new-claude-code-sandbox).
    sandbox_allowed_hosts: tuple[str, ...] = ()
    # Absolute paths (``~`` allowed) a sandboxed step may read although they
    # lie under the operator's home directory or beside the repository,
    # which are closed to it: a toolchain, a package cache. Host-level.
    sandbox_read_paths: tuple[str, ...] = ()
    # Whether a sandboxed step's commands may create unix sockets. A browser
    # needs them (the screenshots script); the host's own sockets are closed
    # to the step when this is on. Host-level.
    sandbox_allow_unix_sockets: bool = False
    # Whether a sandboxed step is given a copy of this project's records in
    # Foreman's database (``.review/live.url``), for a review script that serves
    # the dashboard from one. Only the project's own rows, without
    # credentials or destinations. Host-level.
    sandbox_database_copy: bool = False
    # Whether the steps of this project's agents are given a Postgres to test
    # against: a container Foreman starts with Docker or Podman, in which each
    # step gets a login of its own, as ``FOREMAN_TEST_POSTGRES_URL`` with
    # ``FOREMAN_REQUIRE_POSTGRES=1`` (the Postgres cases fail rather than skip).
    # The server is reached through a unix socket, so a review sandbox, which has
    # no network of its own, reaches it too. Host-level: it starts a container
    # and lets a sandboxed step create unix sockets. docs/TESTING.md.
    agent_test_postgres: bool = False
    # The labels a task may carry, each with a one-line meaning, and the
    # path groups (names of lists of repository-relative, gitignore-style
    # patterns) a change is sorted into. The facts ``label:``, ``changed:``
    # and ``changed_only:`` of a route read them (ADR-0041).
    labels: dict[str, str] = field(default_factory=dict)
    path_groups: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # What a task's label adds to a workflow step's needs (ADR-0051 decision
    # 9): ``{"<label>": {"<step>": ["<resource>", ...]}}``. A task carrying
    # the label takes those resources too, at that step. The labels, steps
    # and resources are checked against the project where its workflow is.
    label_needs: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    # Which workflow a task gets by its type and labels (ADR-0053 decision
    # 1), in order: the first rule that matches chooses, unless the task
    # names its own; none matches, the project's. The labels and workflows
    # are checked against the project where its definitions are
    # (``definitions/workflow_choice.py``).
    workflow_rules: tuple[WorkflowRule, ...] = ()
    # The policy matrix (see foreman/policy.py). Each decision names a
    # project default; "auto" lets the engine decide on its own and records
    # the decision, "human" routes it to a person. `policy_rules` refines the
    # defaults per task type, and a task override beats both.
    merge_approval: str = "auto"
    plan_approval: str = "human"
    triage: str = "human"
    notification: str = "attention"
    policy_rules: dict[str, dict[str, str]] = field(default_factory=dict)
    # Who finishes a sprint once every task of it is done or cancelled
    # (ADR-0025): "human" leaves it active for a person to finish; "auto" lets
    # the engine finish it and start the next one. A sprint is not a task, so
    # this is the project's alone: no task override or rule applies.
    sprint_completion: str = "human"
    # The workflow a sprint runs through (ADR-0053 decision 1): a sprint's
    # workflow, with a tasks step and a close. A sprint may name another;
    # each pins its own when it is activated.
    sprint_workflow: str = "sprint_default"
    # Per-run cost ceiling that can lower a role's; 0 means the role's applies.
    runner_max_cost_usd: float = 0.0
    runner_permission_mode: str = "auto"
    default_model: str = ""
    # Manager (meta-agent) model — see review Phase 2.
    meta_agent_model: str = ""
    # Reviewer prompt diff payload cap — see review Phase 5.
    review_diff_max_chars: int = 16000

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> ProjectSettings:
        """Parse and validate raw settings dict into a ProjectSettings instance."""
        return cls(
            task_selection_mode=_validate_task_selection_mode(raw.get("task_selection_mode")),
            max_autonomous_tasks=_validate_positive_int(raw.get("max_autonomous_tasks"), default=5),
            parallel_tasks=_validate_positive_int(raw.get("parallel_tasks"), default=1),
            max_parallel_tasks=_validate_positive_int(raw.get("max_parallel_tasks"), default=3),
            max_step_visits=_validate_positive_int(raw.get("max_step_visits"), default=5),
            max_filings_per_task=_validate_filing_limit(raw.get("max_filings_per_task")),
            notes=_validate_bool(raw.get("notes"), key="notes"),
            note_acceptance=_validate_note_acceptance(raw.get("note_acceptance")),
            max_notes_per_step=_validate_note_limit(raw.get("max_notes_per_step")),
            test_command=str(raw.get("test_command", "") or ""),
            chosen_tests_command=_validate_chosen_tests_command(raw.get("chosen_tests_command")),
            test_timeout_seconds=_validate_non_negative_int(
                raw.get("test_timeout_seconds"), default=1800
            ),
            time_limit_per_run_minutes=_validate_run_time_limit(
                raw.get("time_limit_per_run_minutes")
            ),
            time_limit_per_run_off=_run_time_limit_is_off(raw.get("time_limit_per_run_minutes")),
            cost_limit_per_task_usd=_validate_non_negative_float(
                raw.get("cost_limit_per_task_usd"), default=0.0
            ),
            cost_limit_per_sprint_usd=_validate_non_negative_float(
                raw.get("cost_limit_per_sprint_usd"), default=0.0
            ),
            time_limit_per_task_ms=_validate_non_negative_int(
                raw.get("time_limit_per_task_ms"), default=0
            ),
            event_retention_days=_validate_optional_positive_int(raw.get("event_retention_days")),
            run_retention_days=_validate_optional_positive_int(raw.get("run_retention_days")),
            prompt_retention_days=_validate_optional_positive_int(
                raw.get("prompt_retention_days")
            ),
            max_infra_retries=_validate_non_negative_int(raw.get("max_infra_retries"), default=3),
            worker_step_lease_seconds=_validate_worker_step_lease(
                raw.get("worker_step_lease_seconds")
            ),
            steps_run_on=_validate_steps_run_on(raw.get("steps_run_on")),
            sandboxed_steps_run_on=_validate_sandboxed_steps_run_on(
                raw.get("sandboxed_steps_run_on")
            ),
            tests_run_on=_validate_steps_run_on(raw.get("tests_run_on"), "tests_run_on"),
            worker_labels=_validate_worker_labels(raw.get("worker_labels")),
            active_run_recovery_timeout_minutes=_validate_non_negative_int(
                raw.get("active_run_recovery_timeout_minutes"), default=0
            ),
            context_dir=str(raw.get("context_dir") or ""),
            worktree_root=str(raw.get("worktree_root") or ""),
            worktree_link_paths=_validate_worktree_link_paths(
                raw.get("worktree_link_paths")
            ),
            max_live_worktrees=_validate_non_negative_int(
                raw.get("max_live_worktrees"), default=4
            ),
            worktree_setup_command=str(raw.get("worktree_setup_command") or ""),
            worktree_setup_timeout_seconds=_validate_non_negative_int(
                raw.get("worktree_setup_timeout_seconds"), default=1800
            ),
            completion_guard_enabled=bool(raw.get("completion_guard_enabled", True)),
            write_checkpoint_notes=_validate_bool(raw.get("write_checkpoint_notes"), key="write_checkpoint_notes"),
            generate_changelog=_validate_bool(raw.get("generate_changelog"), key="generate_changelog"),
            generate_copies=_validate_bool(raw.get("generate_copies"), key="generate_copies"),
            adr_dir=_validate_adr_dir(raw.get("adr_dir")),
            merge_push_remote=_validate_remote_name(raw.get("merge_push_remote")),
            read_ci=_validate_bool(raw.get("read_ci"), key="read_ci", default=True),
            ci_token_env=_validate_ci_token_env(raw.get("ci_token_env")),
            agent_env_passthrough=_validate_env_names(raw.get("agent_env_passthrough")),
            sandbox_allowed_hosts=_validate_hosts(raw.get("sandbox_allowed_hosts")),
            sandbox_read_paths=_validate_read_paths(raw.get("sandbox_read_paths")),
            sandbox_allow_unix_sockets=_validate_bool(
                raw.get("sandbox_allow_unix_sockets"), key="sandbox_allow_unix_sockets"
            ),
            sandbox_database_copy=_validate_bool(
                raw.get("sandbox_database_copy"), key="sandbox_database_copy"
            ),
            agent_test_postgres=_validate_bool(
                raw.get("agent_test_postgres"), key="agent_test_postgres"
            ),
            labels=_validate_labels(raw.get("labels")),
            path_groups=_validate_path_groups(raw.get("path_groups")),
            label_needs=_validate_label_needs(raw.get("label_needs")),
            workflow_rules=_validate_workflow_rules(raw.get("workflow_rules")),
            merge_approval=_validate_policy_default(raw, "merge_approval"),
            plan_approval=_validate_policy_default(raw, "plan_approval"),
            triage=_validate_policy_default(raw, "triage"),
            notification=_validate_policy_default(raw, "notification"),
            sprint_completion=_validate_sprint_completion(raw.get("sprint_completion")),
            sprint_workflow=_validate_sprint_workflow(raw.get("sprint_workflow")),
            policy_rules=_validate_policy_rules(raw.get("policy_rules")),
            runner_max_cost_usd=_validate_non_negative_float(
                raw.get("runner_max_cost_usd"), default=0.0
            ),
            runner_permission_mode=str(raw.get("runner_permission_mode", "auto") or "auto"),
            default_model=str(raw.get("default_model") or ""),
            meta_agent_model=str(raw.get("meta_agent_model") or ""),
            review_diff_max_chars=_validate_positive_int(
                raw.get("review_diff_max_chars"), default=16000
            ),
        )


def places_in_force(settings: ProjectSettings) -> int:
    """How many tasks of the project the engine runs at once: ``parallel_tasks``, cut to the ceiling."""

    return max(1, min(settings.parallel_tasks, settings.max_parallel_tasks))


def parallel_tasks_error(settings: ProjectSettings) -> str | None:
    """Why these settings may not be saved with several places, or None.

    A ``parallel_tasks`` above 1 must stay below ``max_live_worktrees`` (when
    the cap is on), so that the worktree reclaim always has a tree that is
    not a running task's to take (ADR-0051 decision 1). With one place the
    cap is what it always was.
    """

    cap = settings.max_live_worktrees
    if settings.parallel_tasks > 1 and cap and settings.parallel_tasks >= cap:
        return (
            f"Tasks at once is {settings.parallel_tasks} and Unfinished working copies {cap}: every "
            "running task keeps its working copy, and there must be room for one more. "
            f"Set Tasks at once below {cap}, or raise Unfinished working copies."
        )
    return None


def _validate_labels(value: Any) -> dict[str, str]:
    try:
        return parse_labels(value)
    except LabelError as exc:
        raise SettingsError(f"labels: {exc}") from exc


def _validate_workflow_rules(value: Any) -> tuple[WorkflowRule, ...]:
    try:
        return parse_workflow_rules(value)
    except WorkflowRuleError as exc:
        raise SettingsError(str(exc)) from exc


def _validate_label_needs(value: Any) -> dict[str, dict[str, tuple[str, ...]]]:
    """``label_needs``: for a label, the resources it adds at each step, by name."""

    from .resources import ResourceError, clean_resource_name

    if value is None or value == "" or value == {}:
        return {}
    if not isinstance(value, dict):
        raise SettingsError(
            "label_needs must be an object: a label, then a step, then a list of "
            'resources\' names, such as {"ui": {"test": ["screen"]}}.'
        )
    cleaned: dict[str, dict[str, tuple[str, ...]]] = {}
    for label, steps in value.items():
        if not isinstance(label, str) or not label.strip():
            raise SettingsError(f"label_needs: {label!r} is not a label.")
        if not isinstance(steps, dict):
            raise SettingsError(
                f"label_needs[{label!r}] must be an object mapping a step to a list of resources."
            )
        by_step: dict[str, tuple[str, ...]] = {}
        for step, names in steps.items():
            if not isinstance(step, str) or not step.strip():
                raise SettingsError(f"label_needs[{label!r}]: {step!r} is not a step.")
            if isinstance(names, str):
                names = [names]
            if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
                raise SettingsError(
                    f"label_needs[{label!r}][{step!r}] must be a list of resources' names."
                )
            try:
                clean = tuple(dict.fromkeys(clean_resource_name(name) for name in names))
            except ResourceError as exc:
                raise SettingsError(f"label_needs[{label!r}][{step!r}]: {exc}") from exc
            if clean:
                by_step[step.strip()] = clean
        if by_step:
            cleaned[label.strip()] = by_step
    return cleaned


def _validate_path_groups(value: Any) -> dict[str, tuple[str, ...]]:
    try:
        return parse_path_groups(value)
    except LabelError as exc:
        raise SettingsError(f"path_groups: {exc}") from exc


def _string_list(value: Any, *, key: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        raise SettingsError(f"{key} must be a list of strings, got {value!r}.")
    entries: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise SettingsError(f"{key} entries must be strings, got {entry!r}.")
        text = entry.strip()
        if text and text not in entries:
            entries.append(text)
    return entries


def _validate_hosts(value: Any) -> tuple[str, ...]:
    """Validate the hosts a sandboxed step may reach: names, ``*.`` patterns."""

    hosts = _string_list(value, key="sandbox_allowed_hosts")
    for host in hosts:
        bare = host.removeprefix("*.")
        if not bare or not all(ch.isalnum() or ch in ".-" for ch in bare) or bare.startswith((".", "-")):
            raise SettingsError(
                f"sandbox_allowed_hosts: {host!r} is not a host name "
                "(a name such as pypi.org, or a pattern such as *.example.com)."
            )
    return tuple(hosts)


def _validate_read_paths(value: Any) -> tuple[str, ...]:
    """Validate the absolute paths a sandboxed step may read."""

    paths = _string_list(value, key="sandbox_read_paths")
    for entry in paths:
        if not (entry.startswith("/") or entry == "~" or entry.startswith("~/")):
            raise SettingsError(
                f"sandbox_read_paths: {entry!r} must be an absolute path (or start with ~/)."
            )
        if ".." in Path(entry).parts:
            raise SettingsError(f"sandbox_read_paths: {entry!r} must not contain '..'.")
    return tuple(paths)


def _is_env_name(name: str) -> bool:
    return (name[:1].isalpha() or name[:1] == "_") and all(ch.isalnum() or ch == "_" for ch in name)


def _validate_ci_token_env(value: Any) -> str:
    """The name of a variable of the server's environment, never the token itself. Empty means none."""

    if value is None or value == "":
        return ""
    name = value.strip() if isinstance(value, str) else ""
    # What was given is not repeated: it may be the token.
    if not name.isascii() or not _is_env_name(name) or _reads_as_a_token(name):
        raise SettingsError(
            "ci_token_env must be the name of an environment variable of the server that holds the "
            "token, such as SHOP_FORGE_TOKEN, and never the token itself."
        )
    if refuses_database_variable(name):
        raise SettingsError(f"ci_token_env: {name} holds the database's address, which is never sent to a forge.")
    return name


def _reads_as_a_token(name: str) -> bool:
    """Whether a name looks like one of GitHub's own tokens, pasted where the variable's name goes."""

    return name.startswith(("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_")) or (
        len(name) >= 40 and all(ch in "0123456789abcdef" for ch in name)
    )


def _validate_env_names(value: Any) -> tuple[str, ...]:
    """Validate a list of environment variable names."""

    if value is None or value == "":
        return ()
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        raise SettingsError(
            f"agent_env_passthrough must be a list of variable names, got {value!r}."
        )
    names: list[str] = []
    for entry in value:
        name = str(entry).strip()
        if not name:
            continue
        if not _is_env_name(name):
            raise SettingsError(
                f"agent_env_passthrough: {entry!r} is not an environment variable name."
            )
        if refuses_database_variable(name):
            raise SettingsError(
                f"agent_env_passthrough: {name} is never passed to an agent: "
                "code run in a worktree must not reach the live database."
            )
        if name not in names:
            names.append(name)
    return tuple(names)


def _validate_bool(value: Any, *, key: str, default: bool = False) -> bool:
    """A yes-or-no setting: true or false, or absent for the default."""

    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise SettingsError(f"{key} must be true or false.")


def _validate_chosen_tests_command(value: Any) -> str:
    """A command with ``{tests}`` where the test files go. Empty means none."""

    if value is None:
        return ""
    if not isinstance(value, str):
        raise SettingsError("chosen_tests_command must be a command, or empty for none.")
    command = value.strip()
    problem = command_problem(command) if command else None
    if problem:
        raise SettingsError(f"chosen_tests_command {problem}.")
    return command


def _validate_adr_dir(value: Any) -> str:
    """A folder inside the repository. Absent: ``docs/adr``; empty: none."""

    if value is None:
        return "docs/adr"
    if not isinstance(value, str):
        raise SettingsError("adr_dir must be a folder in the repository, or empty for none.")
    folder = value.strip().strip("/")
    parts = folder.split("/") if folder else []
    if value.strip().startswith("/") or ".." in parts or "." in parts:
        raise SettingsError("adr_dir must be a folder inside the repository, such as docs/adr.")
    return folder


def _validate_remote_name(value: Any) -> str:
    """Validate the name of a git remote. Empty means none."""

    name = str(value or "").strip()
    if not name:
        return ""
    # A name, never a URL or an option: the engine passes it to ``git push``.
    if name.startswith("-") or not all(ch.isalnum() or ch in "._-" for ch in name):
        raise SettingsError(
            f"merge_push_remote must be the name of a git remote (letters, digits, "
            f"'.', '_' or '-'), got {value!r}."
        )
    return name


def _validate_worktree_link_paths(value: Any) -> tuple[str, ...]:
    """Validate the repo-relative paths linked into every task worktree."""

    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise SettingsError(
            f"worktree_link_paths must be a list of relative paths, got "
            f"{type(value).__name__!r}"
        )
    names: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise SettingsError(
                f"worktree_link_paths entries must be strings, got {entry!r}"
            )
        name = entry.strip()
        if not name:
            continue
        candidate = Path(name)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise SettingsError(
                f"worktree_link_paths entry {name!r} must be a relative path inside "
                "the repository."
            )
        if candidate.parts and candidate.parts[0].startswith(_UNLINKABLE_PREFIXES):
            raise SettingsError(
                f"worktree_link_paths entry {name!r} may not be linked: Foreman's "
                "database, its runtime directory and the repository's .git stay out "
                "of a worktree's reach."
            )
        names.append(name)
    return tuple(names)


GATE_POLICY_VALUES: tuple[str, ...] = ("auto", "human")


def _validate_note_acceptance(value: Any) -> str:
    """``note_acceptance``: ``reported`` (the default) or ``kept``."""

    from .notes import ACCEPT_REPORTED, NOTE_ACCEPTANCE_VALUES

    if value is None or value == "":
        return ACCEPT_REPORTED
    if value not in NOTE_ACCEPTANCE_VALUES:
        raise SettingsError(
            f"note_acceptance must be one of {', '.join(NOTE_ACCEPTANCE_VALUES)}, got {value!r}"
        )
    return str(value)


#: Default and ceiling for how many notes one step may be given (ADR-0053 decision 7).
DEFAULT_MAX_NOTES_PER_STEP = 8
MAX_NOTES_PER_STEP_CEILING = 100


def _validate_note_limit(value: Any) -> int:
    """``max_notes_per_step``: a whole number from 0 to 100, 8 when unset."""

    if value is None:
        return DEFAULT_MAX_NOTES_PER_STEP
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(
            f"max_notes_per_step must be a whole number, got {type(value).__name__!r}"
        )
    if isinstance(value, float) and not value.is_integer():
        raise SettingsError(f"max_notes_per_step must be a whole number, got {value!r}")
    number = int(value)
    if not 0 <= number <= MAX_NOTES_PER_STEP_CEILING:
        raise SettingsError(
            f"max_notes_per_step must be from 0 to {MAX_NOTES_PER_STEP_CEILING}, got {number!r}"
        )
    return number


#: Who may finish a sprint: a person, or the engine.
SPRINT_COMPLETION_VALUES: tuple[str, ...] = ("auto", "human")


def _validate_sprint_completion(value: Any) -> str:
    if value is None or value == "":
        return "human"
    if value not in SPRINT_COMPLETION_VALUES:
        raise SettingsError(
            f"sprint_completion must be one of {', '.join(SPRINT_COMPLETION_VALUES)}, got {value!r}"
        )
    return str(value)


#: The workflow a project's sprints run through unless it names another.
DEFAULT_SPRINT_WORKFLOW = "sprint_default"


def _validate_sprint_workflow(value: Any) -> str:
    """A workflow's id; whether it is a sprint's is checked against the project's definitions."""

    if value is None or value == "":
        return DEFAULT_SPRINT_WORKFLOW
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"sprint_workflow must be a workflow's id, got {value!r}")
    return value.strip()


def _validate_policy_default(raw: dict[str, Any], decision: str) -> str:
    """Validate one project-level policy default from the raw settings."""

    value = raw.get(decision)
    if value is None:
        return POLICY_DEFAULTS[decision]
    if not is_valid_value(decision, value):
        raise SettingsError(
            f"Policy {decision!r} must be one of "
            f"{', '.join(POLICY_VALUES[decision])}, got {value!r}"
        )
    return str(value)


def _validate_policy_rules(value: Any) -> dict[str, dict[str, str]]:
    """Validate the per-task-type policy rules object.

    Shape: ``{"<task_type>": {"<decision>": "<value>"}}``. Task types, decision
    names, and values are all checked, so a typo is refused at the point of
    writing rather than silently ignored on the next run.
    """

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SettingsError(
            f"policy_rules must be an object keyed by task type, got "
            f"{type(value).__name__!r}"
        )
    rules: dict[str, dict[str, str]] = {}
    for task_type, rule in value.items():
        if not isinstance(task_type, str) or task_type not in TASK_TYPES:
            raise SettingsError(
                f"policy_rules key {task_type!r} is not a task type; expected one of "
                f"{', '.join(TASK_TYPES)}"
            )
        if not isinstance(rule, dict):
            raise SettingsError(
                f"policy_rules[{task_type!r}] must be an object mapping a policy "
                f"decision to a value, got {type(rule).__name__!r}"
            )
        cleaned: dict[str, str] = {}
        for decision, decision_value in rule.items():
            if not isinstance(decision, str) or decision not in POLICY_VALUES:
                raise SettingsError(
                    f"policy_rules[{task_type!r}] has unknown policy decision "
                    f"{decision!r}; expected one of {', '.join(POLICY_DECISIONS)}"
                )
            if not is_valid_value(decision, decision_value):
                raise SettingsError(
                    f"policy_rules[{task_type!r}][{decision!r}] must be one of "
                    f"{', '.join(POLICY_VALUES[decision])}, got {decision_value!r}"
                )
            cleaned[decision] = str(decision_value)
        rules[task_type] = cleaned
    return rules


STEPS_RUN_ON: tuple[str, ...] = ("engine", "worker")
#: Where a step that must be sandboxed runs. ``worker_unsandboxed`` sends it to
#: a worker and lets it run without the sandbox on a machine that has none
#: (Windows), when that worker's owner has allowed it too.
SANDBOXED_STEPS_RUN_ON: tuple[str, ...] = ("worker", "engine", "worker_unsandboxed")


def _validate_steps_run_on(
    value: Any, name: str = "steps_run_on", *, default: str = "engine"
) -> str:
    if value in (None, ""):
        return default
    if value not in STEPS_RUN_ON:
        raise SettingsError(f"{name} must be 'engine' or 'worker', got {value!r}")
    return str(value)


#: The shortest and longest lease a project may give a worker's step. Shorter
#: than a few renewals loses steps to one slow answer; a day is long enough
#: for any link, and a dead worker is not waited for longer.
WORKER_STEP_LEASE_BOUNDS: tuple[int, int] = (60, 86400)


def _validate_worker_step_lease(value: Any) -> int:
    seconds = _validate_non_negative_int(value, default=180)
    low, high = WORKER_STEP_LEASE_BOUNDS
    if not low <= seconds <= high:
        raise SettingsError(
            f"worker_step_lease_seconds must be between {low} and {high}, got {seconds!r}"
        )
    return seconds


def _validate_sandboxed_steps_run_on(value: Any) -> str:
    if value in (None, ""):
        return "worker"
    if value not in SANDBOXED_STEPS_RUN_ON:
        raise SettingsError(
            "sandboxed_steps_run_on must be 'worker', 'engine' or 'worker_unsandboxed', "
            f"got {value!r}"
        )
    return str(value)


def _validate_worker_labels(value: Any) -> tuple[str, ...]:
    from .workers import WorkerError, clean_worker_labels

    if value in (None, ""):
        return ()
    if isinstance(value, str):
        value = [part for part in (item.strip() for item in value.split(",")) if part]
    try:
        return tuple(clean_worker_labels(value))
    except WorkerError as exc:
        raise SettingsError(f"worker_labels: {exc}") from exc


def _validate_task_selection_mode(value: Any) -> str:
    if value is None:
        return "directed"
    if not isinstance(value, str):
        raise SettingsError(f"task_selection_mode must be a string, got {type(value).__name__!r}")
    if value not in {"directed", "autonomous"}:
        raise SettingsError(
            f"task_selection_mode must be 'directed' or 'autonomous', got {value!r}"
        )
    return value


def _validate_positive_int(value: Any, *, default: int) -> int:
    if value is None:
        return default
    if not isinstance(value, (int, float)):
        raise SettingsError(f"Expected integer for setting, got {type(value).__name__!r}")
    if isinstance(value, float) and not value.is_integer():
        raise SettingsError(f"Expected integer for setting, got {value!r}")
    int_val = int(value)
    if int_val <= 0:
        raise SettingsError(f"Expected positive integer for setting, got {int_val!r}")
    return int_val


def _validate_filing_limit(value: Any) -> int:
    """``max_filings_per_task``: a whole number from 0 to 1000, 10 when unset."""

    if value is None:
        return 10
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(
            f"max_filings_per_task must be a whole number, got {type(value).__name__!r}"
        )
    if isinstance(value, float) and not value.is_integer():
        raise SettingsError(f"max_filings_per_task must be a whole number, got {value!r}")
    number = int(value)
    if not 0 <= number <= 1000:
        raise SettingsError(f"max_filings_per_task must be from 0 to 1000, got {number!r}")
    return number


def _validate_optional_positive_int(value: Any) -> int | None:
    """Return None when unset, otherwise a validated positive integer."""

    if value is None:
        return None
    return _validate_positive_int(value, default=1)


#: The value of ``time_limit_per_run_minutes`` that sets no limit at all.
RUN_TIME_LIMIT_OFF = "off"


def _run_time_limit_is_off(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() == RUN_TIME_LIMIT_OFF


def _validate_run_time_limit(value: Any) -> int:
    """``time_limit_per_run_minutes``: minutes (0 for each role's own), or ``off``.

    Returns the minutes; ``off`` is 0 here and read by ``_run_time_limit_is_off``.
    """

    if _run_time_limit_is_off(value):
        return 0
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (
        isinstance(value, float) and not value.is_integer()
    ) or value < 0:
        raise SettingsError(
            "time_limit_per_run_minutes must be a whole number of minutes, 0 for each "
            f"role's own timeout_minutes, or {RUN_TIME_LIMIT_OFF!r} for no limit at all; "
            f"got {value!r}"
        )
    return int(value)


def _validate_non_negative_int(value: Any, *, default: int) -> int:
    if value is None:
        return default
    if not isinstance(value, (int, float)):
        raise SettingsError(f"Expected integer for setting, got {type(value).__name__!r}")
    if isinstance(value, float) and not value.is_integer():
        raise SettingsError(f"Expected integer for setting, got {value!r}")
    int_val = int(value)
    if int_val < 0:
        raise SettingsError(f"Expected non-negative integer for setting, got {int_val!r}")
    return int_val


def _validate_non_negative_float(value: Any, *, default: float) -> float:
    if value is None:
        return default
    if not isinstance(value, (int, float)):
        raise SettingsError(f"Expected numeric for setting, got {type(value).__name__!r}")
    float_val = float(value)
    if float_val < 0:
        raise SettingsError(f"Expected non-negative numeric for setting, got {float_val!r}")
    return float_val

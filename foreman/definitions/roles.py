"""Role loader support for Foreman."""

from __future__ import annotations

import hashlib
import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..domain.agy import (
    AGY_TOOLS,
    NO_SANDBOX_REASON,
    NO_SEARCH_LIMIT_REASON,
    NO_TOOLS_REASON,
    SEARCH_TOOL_NAME,
)
from ..domain.outcomes import ASK, CANONICAL_OUTCOMES
from ..definitions.question import question_instructions
from ..domain.errors import ForemanError
from ..domain.findings import FIELD_LIMITS
from ..domain.notes import NOTE_TEXT_LIMIT
from ..domain.given import UnaccountedText, placeholders
from ..domain.labels import LabelError, check_pattern, matches_pattern, patterns_may_overlap
from ..domain.sandbox import ACCEPT_OPEN_READS_FLAG
from ..data import ROLES_DIR, definition_files, definition_text
from .records import RecordDeclaration, RecordDeclarationError, parse_record_declaration

#: How each signal is written, as a role's prompt shows it (``{signal_format}``).
SIGNAL_FORMATS: dict[str, str] = {
    "task_created": (
        'FOREMAN_SIGNAL: {"type": "task_created", "title": "...", "task_type": "...", '
        '"description": "...", "criteria": "..."}'
    ),
    "progress": 'FOREMAN_SIGNAL: {"type": "progress", "message": "..."}',
    "blocker": 'FOREMAN_SIGNAL: {"type": "blocker", "message": "..."}',
    "finding": (
        'FOREMAN_SIGNAL: {"type": "finding", "title": "...", "severity": "S1|S2|S3|S4", '
        '"detail": "...", "evidence": "...", "path": "..."}'
    ),
    "resource": (
        'FOREMAN_SIGNAL: {"type": "resource", "name": "...", "where": "...", '
        '"remove_how": "...", "secret_ref": "env:NAME"}'
    ),
    "note": (
        'FOREMAN_SIGNAL: {"type": "note", "text": "When ..., do ...", '
        '"about": "project|worker|backend|resource:<name>", "until": "YYYY-MM-DD"}'
    ),
    "note_wrong": 'FOREMAN_SIGNAL: {"type": "note_wrong", "note": "<its key>", "reason": "..."}',
}

#: Every signal an agent may emit; roles narrow this with ``[signals] allowed``.
ALL_SIGNALS: tuple[str, ...] = tuple(SIGNAL_FORMATS)

#: The signals of notes (ADR-0053 decision 7): a prompt names them only where
#: the project has notes on (``notes``), and the engine refuses them elsewhere.
NOTE_SIGNALS: frozenset[str] = frozenset({"note", "note_wrong"})

#: What the prompt says of ``finding`` (ADR-0045 section 2), wherever a role may send it.
FINDING_SIGNAL_NOTE = (
    "A finding is a defect you found outside this task's own change: one line of\n"
    "title, a severity (S1 broken, unsafe or data-losing; S2 a requirement not met;\n"
    "S3 should be fixed; S4 a nit), what is wrong (detail), what you ran or read\n"
    "and what it showed (evidence), and the file it is in (path, relative to the\n"
    "repository, optional). Report it and carry on: a person decides it, and it is\n"
    "neither fixed in this task nor a reason to send the task back. A defect that\n"
    "stops your work is also a blocker. Limits, in characters: "
    f"title {FIELD_LIMITS['title']}, path {FIELD_LIMITS['path']}, "
    f"detail {FIELD_LIMITS['detail']}, evidence {FIELD_LIMITS['evidence']}."
)


#: What the prompt says of ``resource`` (ADR agents-report-resources), wherever a role may send it.
RESOURCE_SIGNAL_NOTE = (
    "Report with resource each thing you made outside your working copy that is still\n"
    "there when your step ends: a database, a bucket, a service account, a container.\n"
    "Send it as soon as it is made: its name (lower-case letters, digits, `.`, `_`,\n"
    "`-`), where it is, how to remove it, and where its secret is kept if it has one\n"
    "(secret_ref, such as `env:NAME`), never the secret itself. A throwaway thing you\n"
    "remove within the step is not reported. An owner confirms it; carry on meanwhile."
)

#: What the prompt says of notes, to a role that may write one, where the
#: project has notes on (ADR-0053 decision 7): what a note is for, and what is
#: not one.
NOTE_SIGNAL_NOTE = (
    "A note is for whoever works next: one short sentence, \"when ..., do ...\", about\n"
    "the project, the worker (machine) your step runs on, your backend, or a resource\n"
    "by name. Write one only when you judge the next agent would want it; nothing\n"
    "requires one. A finding may carry one (\"note\": \"until this is fixed, ...\"), which\n"
    "ends when the finding is closed; \"until\" ends a note on a date. What is not a\n"
    "note: knowledge about the code goes in the repository, a defect is a finding,\n"
    "and knowledge about the product is not a note. A person decides each note.\n"
    f"Limit: text {NOTE_TEXT_LIMIT} characters."
)

#: What the prompt says of ``note_wrong``, beside the note's own text.
NOTE_WRONG_SIGNAL_NOTE = (
    "A note you were given that is wrong is reported with note_wrong, by its key and\n"
    "why: it is hidden until a person looks at it."
)


def signal_format_doc(
    signals: tuple[str, ...] | list[str] = ALL_SIGNALS, *, notes: bool = False
) -> str:
    """The ``{signal_format}`` text: the signals a role may send, and how to write each.

    The signals of notes, and what a note is for, are in it only with
    ``notes`` (the project's setting): without, the text is what it was
    before notes, character for character.
    """

    allowed = [
        name for name in ALL_SIGNALS if name in signals and (notes or name not in NOTE_SIGNALS)
    ]
    if not allowed:
        return "This role sends no signals."
    lines = ["Available signals:", *(f"- {SIGNAL_FORMATS[name]}" for name in allowed)]
    if "finding" in allowed:
        lines.extend(["", FINDING_SIGNAL_NOTE])
        lines.append(
            "Work that is not a defect is a task (task_created), not a finding."
            if "task_created" in allowed
            else "Work that is not a defect is not a finding: say it in your final message."
        )
    if "resource" in allowed:
        lines.extend(["", RESOURCE_SIGNAL_NOTE])
    if "note" in allowed:
        lines.extend(["", NOTE_SIGNAL_NOTE])
    if "note_wrong" in allowed:
        lines.extend(["", NOTE_WRONG_SIGNAL_NOTE])
    return "\n".join(lines)


#: The documentation of every signal, as it was one constant before roles narrowed it.
SIGNAL_FORMAT_DOC = signal_format_doc(ALL_SIGNALS)


_DECISION_DEFAULT_OUTCOMES: tuple[str, ...] = ("approve", "deny", "steer")
REVIEW_KINDS: tuple[str, ...] = ("code", "security")
_AGENT_DEFAULT_OUTCOMES: tuple[str, ...] = ("done", "blocked", "error")

#: Where a role may run commands (ADR-0041 section 5). ``none``: it runs no
#: command, and is refused a Bash tool. ``sandbox``: it runs in its own clone
#: of the commit under review, removed when the step ends, inside the
#: backend's sandbox: it writes only there, has no network but the hosts the
#: project lists, and cannot read the operator's home directory.
#: ``branch``: it works in the task's own worktree, as the developer does; a
#: role that does not say gets this, which is how every role ran before.
RUN_SCOPES: tuple[str, ...] = ("none", "sandbox", "branch")
DEFAULT_RUN_SCOPE = "branch"

#: What a role may change on the task's branch (ADR-0041 section 5): ``"none"``,
#: ``"all"`` or a tuple of path patterns. A role that does not say has no
#: write scope (``None``) and is not checked, as before.
WriteScope = str | tuple[str, ...]
WRITE_SCOPE_WORDS: tuple[str, ...] = ("none", "all")

#: What an approval needs of each criterion of a verdict (ADR-0041 section 2):
#: ``checked``, a command it ran, a file it read, or its judgement with a
#: reason; ``ran``, a command it ran or its judgement; ``stated``, the
#: reviewer's word.
APPROVE_NEEDS: tuple[str, ...] = ("checked", "ran", "stated")
DEFAULT_APPROVE_NEEDS = "checked"


class RoleLoadError(ForemanError):
    """Raised when a role definition cannot be loaded or validated."""


class PromptRenderError(ForemanError):
    """Raised when a role prompt cannot be rendered."""


#: How many failures on one model before a step moves up, when a role says nothing.
DEFAULT_ESCALATE_AFTER = 2


@dataclass(slots=True)
class AgentToolConfig:
    """Tool allowlist and denylist for one role."""

    allowed: tuple[str, ...] = ()
    disallowed: tuple[str, ...] = ()
    #: The role has no tool at all. An empty ``allowed`` means every tool,
    #: so having none is said outright.
    none: bool = False


@dataclass(slots=True)
class AgentConfig:
    """Agent execution configuration for one role."""

    backend: str
    model: str
    session_persistence: bool
    permission_mode: str
    model_ladder: tuple[str, ...] = ()
    #: Failures of a step's own work on one model before it moves up to the
    #: next of ``model_ladder`` (ADR-0041). At least 1.
    escalate_after: int = DEFAULT_ESCALATE_AFTER
    flags: dict[str, Any] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    tools: AgentToolConfig = field(default_factory=AgentToolConfig)


@dataclass(slots=True)
class CompletionOutputConfig:
    """Post-run extraction settings for one role."""

    extract_summary: bool = False
    extract_branch: bool = False
    extract_decision: bool = False
    extract_json: bool = False
    #: For a role that decides on a change: an approval given on a diff that
    #: was cut, with no file opened, is not accepted. The role is asked once
    #: to read the change; an approval still unread stops the task.
    approve_needs_reading: bool = False
    #: For a role that returns a ``review_verdict``: what an approval needs
    #: of each criterion (``APPROVE_NEEDS``).
    approve_needs: str = DEFAULT_APPROVE_NEEDS
    #: For a role that returns a ``review_verdict`` with a ``tests`` field: an
    #: approval lists at least one test command the review ran, with its
    #: result. A review that built and ran nothing is not accepted.
    approve_needs_tests: bool = False


@dataclass(slots=True)
class CompletionConfig:
    """Completion settings for one role."""

    marker: str
    timeout_minutes: int
    max_cost_usd: float
    output: CompletionOutputConfig = field(default_factory=CompletionOutputConfig)
    #: Outcomes this role may produce. Decision roles default to
    #: approve/deny/steer; other roles to done/blocked/error. Workflow
    #: validation and decision parsing read this instead of role ids.
    outcomes: tuple[str, ...] = ()
    #: For decision roles: which review this verdict counts as in completion
    #: evidence ("code" or "security"). Ignored for non-decision roles.
    review_kind: str = "code"
    #: The record this role's step returns (ADR-0042); None for a role that
    #: produces only its summary.
    record: RecordDeclaration | None = None


@dataclass(slots=True)
class RoleDefinition:
    """One declarative role loaded from TOML."""

    id: str
    name: str
    description: str
    agent: AgentConfig
    prompt_template: str
    completion: CompletionConfig
    source_path: Path
    template_variables: tuple[str, ...]
    #: Signals this role is allowed to emit; anything else is recorded as
    #: ``signal.rejected`` and never applied.
    signals: tuple[str, ...] = ALL_SIGNALS
    #: One of ``RUN_SCOPES``.
    run_scope: str = DEFAULT_RUN_SCOPE
    #: ``"none"``, ``"all"`` or path patterns the role's commits may change;
    #: ``None`` when the role does not declare one (not checked).
    write_scope: WriteScope | None = None
    #: The TOML text the role was loaded from: what its digest is of
    #: (:func:`role_digest`), the version a run records (ADR-0053 decision 1).
    text: str = ""

    def render_prompt(self, context: Mapping[str, Any] | None = None) -> str:
        """Render the role prompt template with the provided context."""

        return render_prompt(self, context or {})


def default_roles_dir() -> Path:
    """Return the shipped roles directory."""

    return ROLES_DIR


#: The tools a Claude Code role may name. The names are the agent program's
#: own; Foreman passes them through. A name that is not here is refused when
#: the role is loaded, because the program ignores a name it does not know and
#: the role would then run with a different tool set than the one written.
CLAUDE_CODE_TOOLS: tuple[str, ...] = (
    "Read",
    "Grep",
    "Glob",
    "Edit",
    "Write",
    "NotebookEdit",
    "Bash",
    "Monitor",
    "PowerShell",
    "WebFetch",
    "WebSearch",
    "Task",
    "Skill",
    "LSP",
    "ToolSearch",
)

#: The Claude Code tools that run a command: Bash, Monitor (a command whose
#: output is watched) and PowerShell (Windows). ``run_scope = "none"`` refuses
#: them all, not only Bash.
COMMAND_TOOLS: tuple[str, ...] = ("Bash", "Monitor", "PowerShell")

KNOWN_TOOLS: dict[str, tuple[str, ...]] = {"claude_code": CLAUDE_CODE_TOOLS, "agy": AGY_TOOLS}

BACKENDS: tuple[str, ...] = ("claude_code", "codex", "agy")
#: Backends whose roles name tools by Claude Code's names, and run commands
#: only through the command tools among them.
CLAUDE_TOOL_NAME_BACKENDS: frozenset[str] = frozenset({"claude_code", "agy"})


def load_role(path: str | Path) -> RoleDefinition:
    """Load one role definition from disk."""

    role_path = Path(path)
    text = definition_text(role_path)
    return parse_role(tomllib.loads(text), role_path, text=text)


def load_role_text(text: str, source: str | Path) -> RoleDefinition:
    """Load one role definition from TOML text; ``source`` names it in errors."""

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise RoleLoadError(f"{source}: not valid TOML: {exc}") from exc
    return parse_role(data, Path(source), text=text)


def role_digest(role: RoleDefinition) -> str:
    """The version of a role's definition: the SHA-256 of the text it was loaded from.

    A run records it (ADR-0053 decision 1): roles are not pinned, so a run
    says which text of its role it ran with. The same text has the same
    digest wherever it is kept (shipped, the workspace's, a project's).
    """

    return hashlib.sha256(role.text.encode("utf-8")).hexdigest()


def parse_role(data: Mapping[str, Any], role_path: Path, *, text: str = "") -> RoleDefinition:
    """Build one role definition from decoded TOML; ``text`` is the TOML it was decoded from."""


    try:
        role_data = _require_mapping(data, "role", role_path)
        agent_data = _require_mapping(data, "agent", role_path)
        prompt_data = _require_mapping(data, "prompt", role_path)
        completion_data = _require_mapping(data, "completion", role_path)
    except KeyError as exc:
        raise RoleLoadError(f"{role_path}: missing required section {exc.args[0]!r}.") from exc

    tools_data = _as_mapping(agent_data.get("tools"), default={})
    misplaced = _misplaced_write_scope(data)
    if misplaced is not None:
        raise RoleLoadError(
            f"{role_path}: write_scope is set in {misplaced}, where it is ignored; "
            "it belongs in [agent]."
        )
    output_data = _as_mapping(completion_data.get("output"), default={})
    signals_data = _as_mapping(data.get("signals"), default={})
    prompt_template = _require_string(prompt_data, "template", role_path)
    try:
        # The check the prompt is composed by (``domain/given.placeholders``):
        # a template it cannot fill is refused here, not when a step runs.
        template_variables = placeholders(prompt_template)
    except UnaccountedText as exc:
        raise RoleLoadError(f"{role_path}: [prompt] template: {exc}") from exc

    extract_decision = _require_bool(output_data, "extract_decision", role_path, default=False)
    outcomes = tuple(_require_string_list(completion_data, "outcomes", role_path, default=()))
    if not outcomes:
        outcomes = _DECISION_DEFAULT_OUTCOMES if extract_decision else _AGENT_DEFAULT_OUTCOMES
    invalid_outcomes = [value for value in outcomes if value not in CANONICAL_OUTCOMES]
    if invalid_outcomes:
        raise RoleLoadError(
            f"{role_path}: completion.outcomes contains unknown outcome(s) "
            f"{', '.join(sorted(invalid_outcomes))}."
        )
    review_kind = str(completion_data.get("review_kind", "code") or "code")
    if review_kind not in REVIEW_KINDS:
        raise RoleLoadError(
            f"{role_path}: completion.review_kind must be one of {', '.join(REVIEW_KINDS)}."
        )
    allowed_signals = tuple(
        _require_string_list(signals_data, "allowed", role_path, default=ALL_SIGNALS)
    )
    invalid_signals = [value for value in allowed_signals if value not in ALL_SIGNALS]
    if invalid_signals:
        raise RoleLoadError(
            f"{role_path}: signals.allowed contains unknown signal(s) "
            f"{', '.join(sorted(invalid_signals))}."
        )

    try:
        record = parse_record_declaration(completion_data.get("record"), role_path)
    except RecordDeclarationError as exc:
        raise RoleLoadError(str(exc)) from exc
    backend = _require_string(agent_data, "backend", role_path)
    if backend not in BACKENDS:
        raise RoleLoadError(
            f"{role_path}: agent.backend must be one of {', '.join(BACKENDS)}; got {backend!r}."
        )
    known_tools = KNOWN_TOOLS.get(backend)
    if known_tools is not None:
        for key in ("allowed", "disallowed"):
            unknown = [
                name
                for name in _require_string_list(tools_data, key, role_path, default=())
                if name not in known_tools
            ]
            if unknown:
                raise RoleLoadError(
                    f"{role_path}: agent.tools.{key} names unknown tool(s) "
                    f"{', '.join(unknown)}. Known tools: {', '.join(known_tools)}."
                )

    no_tools = _require_bool(tools_data, "none", role_path, default=False)
    if no_tools and _require_string_list(tools_data, "allowed", role_path, default=()):
        raise RoleLoadError(
            f"{role_path}: agent.tools says none and also lists allowed tools; keep one."
        )

    run_scope = agent_data.get("run_scope", DEFAULT_RUN_SCOPE)
    if run_scope not in RUN_SCOPES:
        raise RoleLoadError(
            f"{role_path}: agent.run_scope must be one of {', '.join(RUN_SCOPES)}; "
            f"got {run_scope!r}."
        )
    write_scope = _write_scope(agent_data, run_scope, role_path)
    listed_commands = [
        tool
        for tool in _require_string_list(tools_data, "allowed", role_path, default=())
        if tool in COMMAND_TOOLS
    ]
    if run_scope == "none" and listed_commands:
        raise RoleLoadError(
            f"{role_path}: agent.run_scope is none, and agent.tools.allowed lists "
            f"{', '.join(listed_commands)}, which runs commands."
        )

    flags = _as_mapping(agent_data.get("flags"), default={})
    if (
        run_scope == "sandbox"
        and agent_data.get("backend") == "codex"
        and flags.get(ACCEPT_OPEN_READS_FLAG) is not True
    ):
        raise RoleLoadError(
            f"{role_path}: agent.run_scope is sandbox, and Codex cannot enforce it. Its "
            "sandbox keeps a step from writing outside its working copy and from the "
            "network, but not from reading your home directory, your credentials and "
            "other projects. Run this role on claude_code, or accept the open reads "
            f"with {ACCEPT_OPEN_READS_FLAG} = true under [agent.flags]."
        )
    if agent_data.get("backend") == "agy":
        _check_agy_role(
            role_path,
            run_scope=run_scope,
            no_tools=no_tools,
            allowed=_require_string_list(tools_data, "allowed", role_path, default=()),
            disallowed=_require_string_list(tools_data, "disallowed", role_path, default=()),
        )

    role = RoleDefinition(
        id=_require_string(role_data, "id", role_path),
        name=_require_string(role_data, "name", role_path),
        description=_require_string(role_data, "description", role_path),
        agent=AgentConfig(
            backend=_require_string(agent_data, "backend", role_path),
            model=_require_string(agent_data, "model", role_path),
            session_persistence=_require_bool(agent_data, "session_persistence", role_path),
            permission_mode=_require_string(agent_data, "permission_mode", role_path),
            model_ladder=tuple(
                _require_string_list(agent_data, "model_ladder", role_path, default=())
            ),
            escalate_after=_escalate_after(agent_data, role_path),
            flags=flags,
            env=_require_string_mapping(agent_data, "env", role_path, default={}),
            tools=AgentToolConfig(
                allowed=_require_string_list(tools_data, "allowed", role_path, default=()),
                disallowed=_require_string_list(tools_data, "disallowed", role_path, default=()),
                none=no_tools,
            ),
        ),
        prompt_template=prompt_template,
        completion=CompletionConfig(
            marker=_require_string(completion_data, "marker", role_path),
            timeout_minutes=_require_int(completion_data, "timeout_minutes", role_path),
            max_cost_usd=_require_float(completion_data, "max_cost_usd", role_path),
            output=CompletionOutputConfig(
                extract_summary=_require_bool(output_data, "extract_summary", role_path, default=False),
                extract_branch=_require_bool(output_data, "extract_branch", role_path, default=False),
                extract_decision=extract_decision,
                extract_json=_require_bool(output_data, "extract_json", role_path, default=False),
                approve_needs_reading=_require_bool(
                    output_data, "approve_needs_reading", role_path, default=False
                ),
                approve_needs=_approve_needs(output_data, role_path),
                approve_needs_tests=_require_bool(
                    output_data, "approve_needs_tests", role_path, default=False
                ),
            ),
            outcomes=outcomes,
            review_kind=review_kind,
            record=record,
        ),
        source_path=role_path,
        template_variables=template_variables,
        signals=allowed_signals,
        run_scope=run_scope,
        write_scope=write_scope,
        text=text,
    )
    if role.completion.output.approve_needs == "ran" and not _can_run_commands(role):
        raise RoleLoadError(
            f"{role_path}: completion.output.approve_needs is \"ran\", but this role has no "
            "tool that runs a command, so it could never approve. Use \"checked\" or "
            "\"stated\", or give it a tool that runs commands."
        )
    if role.completion.output.approve_needs_tests:
        if not _can_run_commands(role):
            raise RoleLoadError(
                f"{role_path}: completion.output.approve_needs_tests is true, but this role has "
                "no tool that runs a command, so it could never approve. Set it to false, or "
                "give the role a tool that runs commands."
            )
        if not declares_tests(role.completion.record):
            raise RoleLoadError(
                f"{role_path}: completion.output.approve_needs_tests is true, but the role's "
                "record is not a review_verdict with a `tests` field whose entries have a "
                "`command`, a `result` (a choice of passed, failed and could_not_run) and a "
                "`detail`, so a review could never say what it ran and what that showed."
            )
    return role


def declares_tests(declaration: Any) -> bool:
    """Whether a verdict record has a ``tests`` field an approval can be checked against.

    Its entries name a ``command``, its ``result`` (a choice with at least
    ``passed``, ``failed`` and ``could_not_run``) and a ``detail``.
    """

    if getattr(declaration, "kind", None) != "review_verdict":
        return False
    tests = next((f for f in getattr(declaration, "fields", ()) if f.name == "tests"), None)
    if tests is None or tests.type != "records":
        return False
    inner = {field.name: field for field in tests.fields}
    if not {"command", "result", "detail"} <= set(inner):
        return False
    result = inner["result"]
    return result.type == "choice" and {"passed", "failed", "could_not_run"} <= set(result.choices)


def _misplaced_write_scope(data: Mapping[str, Any], path: tuple[str, ...] = ()) -> str | None:
    """The table (as written in TOML) that holds ``write_scope`` anywhere but ``[agent]``, or None."""

    if "write_scope" in data and path != ("agent",):
        return f"[{'.'.join(path)}]" if path else "the top level"
    for key, value in data.items():
        if isinstance(value, Mapping):
            found = _misplaced_write_scope(value, (*path, str(key)))
            if found is not None:
                return found
    return None


def _write_scope(
    agent_data: Mapping[str, Any], run_scope: str, role_path: Path
) -> WriteScope | None:
    """The role's ``agent.write_scope``: ``none``, ``all`` or a list of path patterns."""

    if "write_scope" not in agent_data:
        return None
    value = agent_data["write_scope"]
    if isinstance(value, str):
        if value not in WRITE_SCOPE_WORDS:
            raise RoleLoadError(
                f"{role_path}: agent.write_scope must be \"none\", \"all\" or a list of "
                f"path patterns; got {value!r}."
            )
        scope: WriteScope = value
    elif isinstance(value, (list, tuple)):
        if not value:
            raise RoleLoadError(
                f"{role_path}: agent.write_scope lists no path pattern; write \"none\" "
                "for a role that changes nothing."
            )
        try:
            scope = tuple(check_pattern(item) for item in value)
        except LabelError as exc:
            raise RoleLoadError(f"{role_path}: agent.write_scope: {exc}") from exc
    else:
        raise RoleLoadError(
            f"{role_path}: agent.write_scope must be \"none\", \"all\" or a list of "
            f"path patterns; got {value!r}."
        )
    if run_scope in ("none", "sandbox") and scope != "none":
        raise RoleLoadError(
            f"{role_path}: agent.write_scope is not none, but agent.run_scope is "
            f"{run_scope}: a write scope is about the task's branch, and a role run with "
            f"run_scope {run_scope} never works on it. Use write_scope = \"none\", or "
            "run_scope = \"branch\"."
        )
    return scope


def write_scope_text(scope: WriteScope) -> str:
    """The scope as a person reads it: ``none``, ``all`` or its patterns."""

    return scope if isinstance(scope, str) else ", ".join(scope)


def paths_outside_scope(scope: WriteScope, paths: Iterable[str]) -> list[str]:
    """The paths a role with ``scope`` may not change, in order, each once."""

    if scope == "all":
        return []
    seen: dict[str, None] = {}
    for path in paths:
        if scope == "none" or not any(matches_pattern(path, pattern) for pattern in scope):
            seen.setdefault(path, None)
    return list(seen)


def write_scope_lines(scope: WriteScope | None) -> str:
    """A role's write scope in words, for its prompt; empty when it may change anything."""

    if scope is None or scope == "all":
        return ""
    if scope == "none":
        return "No path: a commit that changes any file is refused."
    return "\n".join(f"- `{pattern}`" for pattern in scope)


def scopes_may_overlap(first: WriteScope | None, second: WriteScope | None) -> bool:
    """Whether a role with one write scope could change what a role with the other may.

    A role that declares no scope is not checked and may change anything, so
    it counts as ``all``. ``none`` changes nothing.
    """

    first = "all" if first is None else first
    second = "all" if second is None else second
    if first == "none" or second == "none":
        return False
    if first == "all" or second == "all":
        return True
    return any(patterns_may_overlap(a, b) for a in first for b in second)


def write_scopes_of(roles: Mapping[str, "RoleDefinition"]) -> dict[str, WriteScope | None]:
    """Each role's declared write scope, for a workflow to check its freezes against."""

    return {role_id: role.write_scope for role_id, role in roles.items()}


def ladder_room_of(roles: Mapping[str, "RoleDefinition"]) -> dict[str, int]:
    """The visits each role's model ladder adds to a capped step, as the engine allows them.

    A step whose role has more than one model may retry a failed model within
    its cap: ``escalate_after`` failures on each model (see the engine's
    ``_ladder_visits``). A role with one model adds none.
    """

    return {
        role_id: max(role.agent.escalate_after, 1) * len(role.agent.model_ladder)
        for role_id, role in roles.items()
        if len(role.agent.model_ladder) > 1
    }


def _check_agy_role(
    role_path: Path,
    *,
    run_scope: str,
    no_tools: bool,
    allowed: Iterable[str],
    disallowed: Iterable[str],
) -> None:
    """Refuse a role on agy that asks for a limit agy cannot keep (docs/adr/new-agy-backend.md)."""

    allowed = list(allowed)
    if run_scope == "sandbox":
        raise RoleLoadError(
            f"{role_path}: agent.run_scope is sandbox, and {NO_SANDBOX_REASON}. "
            "Run this role on claude_code."
        )
    if no_tools:
        raise RoleLoadError(f"{role_path}: agent.tools says none, and {NO_TOOLS_REASON}.")
    if SEARCH_TOOL_NAME in disallowed or (allowed and SEARCH_TOOL_NAME not in allowed):
        raise RoleLoadError(
            f"{role_path}: agent.tools leaves out {SEARCH_TOOL_NAME}, and {NO_SEARCH_LIMIT_REASON}. "
            f"List {SEARCH_TOOL_NAME} among the allowed tools, or run this role on claude_code."
        )


def _can_run_commands(role: RoleDefinition) -> bool:
    """Whether a role's agent can run a command (the command tools by Claude Code's names; Codex always can)."""

    tools = role.agent.tools
    if tools.none:
        return False
    if role.agent.backend not in CLAUDE_TOOL_NAME_BACKENDS:
        return True
    usable = [tool for tool in COMMAND_TOOLS if tool not in tools.disallowed]
    if not usable:
        return False
    return not tools.allowed or any(tool in tools.allowed for tool in usable)


def load_roles(directory: str | Path | None = None) -> dict[str, RoleDefinition]:
    """Load all role definitions from one directory."""

    roles_dir = default_roles_dir() if directory is None else Path(directory)
    if not roles_dir.is_dir():
        raise RoleLoadError(f"{roles_dir}: roles directory does not exist.")

    roles: dict[str, RoleDefinition] = {}
    for path in definition_files(roles_dir):
        role = load_role(path)
        if role.id in roles:
            raise RoleLoadError(
                f"{path}: duplicate role id {role.id!r}; already defined in {roles[role.id].source_path}."
            )
        roles[role.id] = role
    return roles


#: What each value of ``approve_needs`` asks of a reviewer, as its prompt says it.
APPROVE_NEEDS_RULES = {
    "checked": (
        "This role's approvals need, for each criterion: a command you ran, a file you "
        "read, or `judgement` with your reason in `evidence`. A criterion resting only "
        "on `from_report` is not verified."
    ),
    "ran": (
        "This role's approvals need, for each criterion: a command you ran (list it "
        "under `ran`, exactly as you ran it), or `judgement` with your reason in "
        "`evidence`. Reading the code is not enough here, and a criterion resting on "
        "`from_report` is not verified."
    ),
    "stated": "This role's approvals take your word: say what you checked in `evidence`.",
}


def effective_approve_needs(declaration: Any, configured: str) -> str:
    """What an approval needs, given what the role's verdict record can say.

    A reviewer role written before criteria had a basis (its record declares
    no ``ran`` field) cannot name one, so its approvals are taken on its word,
    as they were, instead of being refused forever.
    """

    criteria = next((f for f in getattr(declaration, "fields", ()) if f.name == "criteria"), None)
    names = {inner.name for inner in getattr(criteria, "fields", ())}
    return configured if "ran" in names else "stated"


#: Variables that sit alone on a line; the line goes when the value is empty.
OPTIONAL_LINE_VARIABLES = ("environment_rules", "ask_format", "plan", "frozen_changes")


def render_prompt(role: RoleDefinition, context: Mapping[str, Any]) -> str:
    """Render one role prompt template with stable built-in defaults."""

    return render_prompt_parts(role, context)[0]


def render_prompt_parts(
    role: RoleDefinition, context: Mapping[str, Any]
) -> tuple[str, list[tuple[str, str]]]:
    """The rendered prompt, and the parts it was rendered from, in order.

    The parts are the template as rendered (``template``: the role's own
    words, a placeholder alone on a line it left empty taken out), then each
    placeholder it fills, once, in the order the template first names it,
    with the text the prompt carries for it (ADR-0053 decision 3).
    """

    values = {name: "" for name in role.template_variables}
    values["completion_marker"] = role.completion.marker
    values["signal_format"] = signal_format_doc(role.signals)
    record = role.completion.record
    values["record_format"] = record.instructions(role.completion.marker.strip()) if record else ""
    # A role that may ask is told how, where its template puts it.
    values["write_scope"] = write_scope_lines(role.write_scope)
    values["ask_format"] = question_instructions(role.completion.marker.strip()) if ASK in role.completion.outcomes else ""
    values["approve_needs_rule"] = (
        APPROVE_NEEDS_RULES[effective_approve_needs(record, role.completion.output.approve_needs)]
        if record is not None and record.kind == "review_verdict"
        else ""
    )
    for key, value in context.items():
        values[key] = _stringify_prompt_value(value)

    template = role.prompt_template
    if values["ask_format"] and "{ask_format}" not in template:
        # A project's own template that says nothing of asking still tells
        # the agent how to, once it declares the outcome.
        template = f"{template.rstrip()}\n\n{{ask_format}}\n"
    for name in OPTIONAL_LINE_VARIABLES:
        if not values.get(name):
            # A placeholder alone on its line leaves no empty line when unset.
            template = re.sub(
                rf"^[ \t]*\{{{name}\}}[ \t]*\n", "", template, flags=re.MULTILINE
            )
    # A role loaded before its template was checked (``placeholders``) is
    # refused here with the same words (``UnaccountedText``), before anything renders.
    names = placeholders(template)
    try:
        rendered = template.format_map(values)
    except (KeyError, ValueError) as exc:
        raise PromptRenderError(
            f"Failed to render role {role.id!r} from {role.source_path}: {exc}"
        ) from exc
    parts = [("template", template)]
    for name in names:
        parts.append((name, values.get(name, "")))
    return rendered, parts


def _stringify_prompt_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return "\n".join(f"{key}: {item}" for key, item in value.items())
    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray)):
        return "\n".join(str(item) for item in value)
    return str(value)


def _require_mapping(data: Mapping[str, Any], key: str, path: Path) -> dict[str, Any]:
    value = data[key]
    if not isinstance(value, dict):
        raise RoleLoadError(f"{path}: expected {key!r} to be a table.")
    return value


def _as_mapping(value: Any, *, default: dict[str, Any]) -> dict[str, Any]:
    if value is None:
        return default
    if not isinstance(value, dict):
        raise RoleLoadError("Expected nested TOML table to decode to a dictionary.")
    return value


def _require_string(data: Mapping[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise RoleLoadError(f"{path}: expected {key!r} to be a string.")
    return value


def _require_bool(
    data: Mapping[str, Any],
    key: str,
    path: Path,
    *,
    default: bool | None = None,
) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise RoleLoadError(f"{path}: expected {key!r} to be a boolean.")
    return value


def _require_int(data: Mapping[str, Any], key: str, path: Path) -> int:
    value = data.get(key)
    if not isinstance(value, int):
        raise RoleLoadError(f"{path}: expected {key!r} to be an integer.")
    return value


def _escalate_after(data: Mapping[str, Any], path: Path) -> int:
    """The role's failures-before-moving-up, at least 1 (default 2)."""

    value = data.get("escalate_after", DEFAULT_ESCALATE_AFTER)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RoleLoadError(
            f"{path}: agent.escalate_after must be a whole number, 1 or more "
            f"(failures on one model before the step moves up); got {value!r}."
        )
    return value


def _approve_needs(data: Mapping[str, Any], path: Path) -> str:
    value = data.get("approve_needs", DEFAULT_APPROVE_NEEDS)
    if value not in APPROVE_NEEDS:
        raise RoleLoadError(
            f"{path}: completion.output.approve_needs must be one of "
            f"{', '.join(APPROVE_NEEDS)}; got {value!r}."
        )
    return value


def _require_float(data: Mapping[str, Any], key: str, path: Path) -> float:
    value = data.get(key)
    if not isinstance(value, (int, float)):
        raise RoleLoadError(f"{path}: expected {key!r} to be numeric.")
    return float(value)


def _require_string_list(
    data: Mapping[str, Any],
    key: str,
    path: Path,
    *,
    default: tuple[str, ...],
) -> tuple[str, ...]:
    value = data.get(key, list(default))
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RoleLoadError(f"{path}: expected {key!r} to be a list of strings.")
    return tuple(value)


def _require_string_mapping(
    data: Mapping[str, Any],
    key: str,
    path: Path,
    *,
    default: dict[str, str],
) -> dict[str, str]:
    value = data.get(key, default)
    if not isinstance(value, dict) or any(
        not isinstance(item_key, str) or not isinstance(item_value, str)
        for item_key, item_value in value.items()
    ):
        raise RoleLoadError(f"{path}: expected {key!r} to be a table of strings.")
    return dict(value)


#: The tools a step changes files with: with none of them, a role commits nothing.
_WRITING_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash", "PowerShell"})


def branch_role_ids(roles: Mapping[str, RoleDefinition]) -> frozenset[str]:
    """The roles whose steps commit to the task's branch.

    ``run_scope = "branch"`` and a tool to change a file with. A reviewer
    that runs in the branch with only Read, Grep and Glob (the default scope
    is ``branch``) commits nothing, so a route after it alone has no change to
    read (sprint 69 review). A workflow's routes that read what changed are
    checked against these.
    """

    def writes(role: RoleDefinition) -> bool:
        tools = role.agent.tools
        if tools.none:
            return False
        usable = set(tools.allowed) if tools.allowed else set(_WRITING_TOOLS)
        return bool((usable & _WRITING_TOOLS) - set(tools.disallowed))

    return frozenset(
        role_id
        for role_id, role in roles.items()
        if role.run_scope == "branch" and writes(role)
    )

"""A project's roles and workflows as the dashboard shows and edits them (ADR-0024).

The dashboard edits a form; what is stored is TOML text. This module turns a
definition into the form's fields and the fields back into text, starting
from the text the definition already has so that what the form does not show
(a role's flags, a workflow's cost and time gates) is kept as it was.
"""

from __future__ import annotations

from dataclasses import replace

from pathlib import Path
from typing import Any, Mapping

import tomlkit

from ..data import definition_text
from ..definitions.layers import (
    ROLE,
    WORKFLOW,
    BrokenDefinition,
    DefinitionError,
    ProjectDefinitions,
    readable_definitions,
    remove_definition,
    save_role,
    save_workflow,
)
from ..engine.verdict import REVIEW_VERDICT
from ..runner.model_check import check_model
from ..domain.outcomes import CANONICAL_OUTCOMES
from ..definitions.roles import (
    APPROVE_NEEDS,
    BACKENDS,
    DEFAULT_ESCALATE_AFTER,
    KNOWN_TOOLS,
    WRITE_SCOPE_WORDS,
    RoleDefinition,
    branch_role_ids,
    write_scopes_of, ladder_room_of,
    load_role_text,
    load_roles,
)
from ..domain.settings import settings_of
from ..domain.sandbox import ACCEPT_OPEN_READS_FLAG
from ..definitions.routes import FactError, parse_facts
from ..definitions.workflows import _BUILTIN_OUTCOMES, WorkflowDefinition, WorkflowLoadError, load_workflow_text

DECISIONS: tuple[str, ...] = ("approve", "deny", "steer", "escalate")
DEFAULT_MARKER = "TASK_COMPLETE"

#: The steps the engine does itself, in the order the editor offers them.
ENGINE_STEPS: tuple[tuple[str, str], ...] = (
    ("_builtin:route", "Foreman (router)"),
    ("_builtin:run_tests", "The tests"),
    ("_builtin:command", "A command"),
    ("_builtin:human_gate", "A user"),
    ("_builtin:merge", "The merge"),
    ("_builtin:mark_done", "Mark the task done"),
)
_OUTCOME_ORDER = ("done", "success", "go", "approve", "deny", "steer", "escalate", "failure", "conflict", "updated", "blocked", "error")
_VALID_OUTCOMES = CANONICAL_OUTCOMES | frozenset().union(*_BUILTIN_OUTCOMES.values())
_COMPLETION = "completion:"

#: What a new definition is a copy of when it starts empty.
BLANK = "_blank"

#: Models offered for a backend besides the ones the roles already name.
_KNOWN_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")

_BLANK_ROLE = '''[role]
id = "new_role"
name = "New role"
description = ""

[agent]
backend = "claude_code"
model = ""
session_persistence = true
permission_mode = "bypassPermissions"

[agent.tools]
allowed = []
disallowed = []

[prompt]
template = """
## Task: {task_title}
Branch: {branch_name}

### Description
{task_description}

### Acceptance criteria
{acceptance_criteria}

### What the step before this one said
{previous_feedback}

### Repository instructions
{repo_instructions}

Say here what this role does with the task.

When you are finished, end your message with:
{completion_marker}
"""

[completion]
marker = "TASK_COMPLETE"
timeout_minutes = 30
max_cost_usd = 10.0

[completion.output]
extract_summary = true
'''

_BLANK_WORKFLOW = '''[workflow]
id = "new_workflow"
name = "New workflow"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"

[[steps]]
id = "test"
role = "_builtin:run_tests"

[[steps]]
id = "review"
role = "code_reviewer"

[[steps]]
id = "merge"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "review"

[[transitions]]
from = "test"
trigger = "completion:failure"
to = "develop"
carry_output = true

[[transitions]]
from = "test"
trigger = "completion:conflict"
to = "develop"
carry_output = true

[[transitions]]
from = "review"
trigger = "completion:approve"
to = "merge"

[[transitions]]
from = "review"
trigger = "completion:deny"
to = "develop"
carry_output = true

[[transitions]]
from = "review"
trigger = "completion:steer"
to = "develop"
carry_output = true

[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"

[[transitions]]
from = "merge"
trigger = "completion:failure"
to = "develop"
carry_output = true

[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "develop"
carry_output = true

[[transitions]]
from = "merge"
trigger = "completion:updated"
to = "test"
'''


def _origin(definition_id: str, own: Mapping[str, str], shipped: frozenset[str]) -> str:
    if definition_id not in own:
        return "shipped"
    return "changed" if definition_id in shipped else "own"


def _text(definition_id: str, own: Mapping[str, str], default: Mapping[str, str], source_path: Path) -> str:
    """The text in force: the scope's own, else the workspace's, else the shipped file."""

    for texts in (own, default):
        if definition_id in texts:
            return texts[definition_id]
    return definition_text(Path(source_path))


def _tools(role: RoleDefinition) -> dict[str, Any]:
    known = KNOWN_TOOLS.get(role.agent.backend, role.agent.tools.allowed)
    allowed, disallowed = role.agent.tools.allowed, role.agent.tools.disallowed
    if role.agent.tools.none:
        return {"every": False, "chosen": []}
    return {
        "every": not allowed and not disallowed,
        "chosen": [name for name in known if (not allowed or name in allowed) and name not in disallowed],
    }


def _describe_role(role: RoleDefinition, definitions: ProjectDefinitions) -> dict[str, Any]:
    decides = role.completion.output.extract_decision
    return {
        "id": role.id,
        "name": role.name,
        "description": role.description,
        "backend": role.agent.backend,
        ACCEPT_OPEN_READS_FLAG: role.agent.flags.get(ACCEPT_OPEN_READS_FLAG) is True,
        "model": role.agent.model,
        # Its models, cheapest first; none means the project's default.
        "models": list(role.agent.model_ladder) or ([role.agent.model] if role.agent.model else []),
        "escalate_after": role.agent.escalate_after,
        # What the role may change on the task's branch: "none", "all", its
        # path patterns, or null when it does not say (not checked).
        "write_scope": list(role.write_scope) if isinstance(role.write_scope, tuple) else role.write_scope,
        # Where the role runs: a role run in a sandbox or with no command never
        # works on the branch, so its write scope can only be "none".
        "run_scope": role.run_scope,
        "tools": _tools(role),
        "ends": "decides" if decides else "done",
        "decisions": [word for word in DECISIONS if decides and word in role.completion.outcomes],
        # What an approval needs of each criterion; only a role that returns a
        # review verdict has one.
        "approve_needs": (
            role.completion.output.approve_needs
            if role.completion.record is not None and role.completion.record.kind == REVIEW_VERDICT
            else None
        ),
        "marker": role.completion.marker,
        "timeout_minutes": role.completion.timeout_minutes,
        "max_cost_usd": role.completion.max_cost_usd,
        "prompt": role.prompt_template,
        "origin": _origin(role.id, definitions.own_roles, definitions.shipped_roles),
        "used_by": [
            workflow.name
            for workflow in definitions.workflows.values()
            if any(step.role == role.id for step in workflow.steps)
        ],
        "text": _text(role.id, definitions.own_roles, definitions.default_roles, role.source_path),
    }


def _step_outcomes(role_id: str, roles: Mapping[str, RoleDefinition]) -> list[str]:
    """The ways a step can end that a workflow may route, in a fixed order."""

    if role_id in _BUILTIN_OUTCOMES:
        found = _BUILTIN_OUTCOMES[role_id]
    elif role_id in roles:
        role = roles[role_id]
        # An agent that does not decide ends "done"; its blocker and error
        # stop the task and are not routed.
        found = set(role.completion.outcomes) if role.completion.output.extract_decision else {"done"}
    else:
        found = set()
    return [outcome for outcome in _OUTCOME_ORDER if outcome in found]


def _describe_workflow(
    workflow: WorkflowDefinition, definitions: ProjectDefinitions, used_by: list[str]
) -> dict[str, Any]:
    then: dict[str, dict[str, Any]] = {}
    # Every route of a step, in order, with the facts that choose it: a step
    # may have several routes for one outcome (a routing step always has), so
    # `then`, one per outcome, cannot show them (ADR-0041 section 1).
    routes: dict[str, list[dict[str, Any]]] = {}
    for transition in workflow.transitions:
        if transition.trigger.startswith(_COMPLETION):
            outcome = transition.trigger[len(_COMPLETION):]
            then.setdefault(transition.from_step, {})[outcome] = {
                "to": transition.to_step,
                "carry_output": transition.carry_output,
            }
            routes.setdefault(transition.from_step, []).append(
                {
                    "outcome": outcome,
                    "to": transition.to_step,
                    "when": list(transition.when),
                    "carry_output": transition.carry_output,
                }
            )
    return {
        "id": workflow.id,
        "name": workflow.name,
        "origin": _origin(workflow.id, definitions.own_workflows, definitions.shipped_workflows),
        "used": bool(used_by),
        "used_by": used_by,
        "steps": [
            {
                "id": step.id,
                "role": step.role,
                "policy": step.policy,
                "freeze": step.freeze,
                "max_visits": step.max_visits,
                "command": step.command,
                "timeout_seconds": step.timeout_seconds,
                "requires": [req.as_dict() for req in step.requires] if step.requires is not None else None,
                "then": then.get(step.id, {}),
                "routes": routes.get(step.id, []),
            }
            for step in workflow.steps
        ],
        # The form edits one route per outcome; a workflow with routes chosen
        # by facts is shown, and edited as text.
        "routes_on_facts": any(transition.when for transition in workflow.transitions),
        # What its author should know, and no reason to refuse it.
        "warnings": workflow.warnings(),
        "text": _text(workflow.id, definitions.own_workflows, definitions.default_workflows, workflow.source_path),
    }


def _describe_broken(found: BrokenDefinition, definitions: ProjectDefinitions) -> dict[str, Any]:
    """A definition that does not load: its text to correct, and why it does not."""

    own, below = (
        (definitions.own_roles, definitions.shipped_roles)
        if found.kind == ROLE
        else (definitions.own_workflows, definitions.shipped_workflows)
    )
    return {
        "kind": found.kind,
        "id": found.definition_id,
        "name": found.definition_id,
        "origin": _origin(found.definition_id, own, below),
        "reason": found.reason,
        "text": found.text,
    }


def _describe_blank(definitions: ProjectDefinitions) -> dict[str, Any]:
    """The empty role, and the shortest workflow that can finish a task, to start a new one from."""

    def blank_workflow(roles: Mapping[str, RoleDefinition]) -> WorkflowDefinition:
        return load_workflow_text(
            _BLANK_WORKFLOW,
            "the empty workflow",
            available_role_ids=set(roles),
            role_outcomes={role_id: r.completion.outcomes for role_id, r in roles.items()},
            branch_roles=branch_role_ids(roles),
            write_scopes=write_scopes_of(roles),
            ladder_room=ladder_room_of(roles),
            roles=roles,
        )

    role = load_role_text(_BLANK_ROLE, "the empty role")
    try:
        workflow = blank_workflow(definitions.roles)
    except WorkflowLoadError:
        # The scope's own roles do not fit it: the page still opens, with the shipped ones.
        workflow = blank_workflow(load_roles())
    with_blank = replace(
        definitions,
        own_roles={**definitions.own_roles, role.id: _BLANK_ROLE},
        own_workflows={**definitions.own_workflows, workflow.id: _BLANK_WORKFLOW},
    )
    return {
        "role": {**_describe_role(role, with_blank), "id": BLANK, "name": "", "used_by": []},
        "workflow": {**_describe_workflow(workflow, with_blank, []), "id": BLANK, "name": ""},
    }


def describe_project_definitions(store, project_id: str | None) -> dict[str, Any]:
    """Everything the editor needs: the roles, workflows and the words to choose from.

    For a project, what it runs with; for ``None``, the workspace's defaults,
    each workflow with the projects that use it. A definition that does not
    load is in ``broken``, with its text and why, and not in the other lists.
    """

    definitions = readable_definitions(store, project_id)
    broken = {(found.kind, found.definition_id) for found in definitions.broken}
    if project_id is None:
        default_model = ""
        users = store.list_projects()
        merged_labels: dict[str, str] = {}
        merged_groups: dict[str, tuple[str, ...]] = {}
        for user in users:
            eff = settings_of(user)
            for label_name, desc in eff.labels.items():
                if label_name not in merged_labels or (desc and not merged_labels[label_name]):
                    merged_labels[label_name] = desc
            for group_name, patterns in eff.path_groups.items():
                if group_name not in merged_groups:
                    merged_groups[group_name] = patterns
        project_labels: list[dict[str, str]] = [
            {"name": name, "description": desc} for name, desc in sorted(merged_labels.items())
        ]
        project_path_groups: list[dict[str, Any]] = [
            {"name": name, "patterns": list(patterns)} for name, patterns in sorted(merged_groups.items())
        ]
    else:
        project = store.get_project(project_id)
        effective = settings_of(project)
        default_model = effective.default_model or ""
        project_labels = [
            {"name": name, "description": desc} for name, desc in sorted(effective.labels.items())
        ]
        project_path_groups = [
            {"name": name, "patterns": list(patterns)} for name, patterns in sorted(effective.path_groups.items())
        ]
        users = [project]
    models: list[str] = []
    named = [model for role in definitions.roles.values() for model in (role.agent.model, *role.agent.model_ladder)]
    for model in [default_model, *named]:
        if model and model not in models:
            models.append(model)
    done_by = [
        {"role": role_id, "label": label, "outcomes": _step_outcomes(role_id, definitions.roles)}
        for role_id, label in ENGINE_STEPS
    ] + [
        {"role": role.id, "label": role.name, "outcomes": _step_outcomes(role.id, definitions.roles)}
        for role in definitions.roles.values()
    ]
    for model in _KNOWN_MODELS:
        if model not in models:
            models.append(model)
    return {
        "blank": _describe_blank(definitions),
        "roles": [
            _describe_role(role, definitions)
            for role in definitions.roles.values()
            if (ROLE, role.id) not in broken
        ],
        "workflows": [
            _describe_workflow(
                workflow, definitions, [user.name for user in users if user.workflow_id == workflow.id]
            )
            for workflow in definitions.workflows.values()
            if (WORKFLOW, workflow.id) not in broken
        ],
        "broken": [_describe_broken(found, definitions) for found in definitions.broken],
        "vocabulary": {
            "backends": list(BACKENDS),
            "tools": {backend: list(names) for backend, names in KNOWN_TOOLS.items()},
            "decisions": list(DECISIONS),
            "models": models,
            "default_model": default_model,
            "done_by": done_by,
            "gate_policies": ["merge_approval", "plan_approval"],
            "labels": project_labels,
            "path_groups": project_path_groups,
        },
    }


# ── fields back into text ───────────────────────────────────────────────────


def _table(parent, key: str):
    if key not in parent:
        parent[key] = tomlkit.table()
    return parent[key]


def _string(fields: Mapping[str, Any], key: str) -> str:
    value = fields.get(key, "")
    if not isinstance(value, str):
        raise DefinitionError(f"'{key}' must be text.")
    return value


def _names(value: Any, key: str, allowed: tuple[str, ...]) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise DefinitionError(f"'{key}' must be a list of names.")
    unknown = [item for item in value if item not in allowed]
    if unknown:
        raise DefinitionError(f"'{key}' has unknown name(s): {', '.join(unknown)}.")
    return [item for item in allowed if item in value]


def _role_models(fields: Mapping[str, Any]) -> list[str]:
    """The models the form names, cheapest first (an older form names one ``model``)."""

    if "models" not in fields:
        single = _string(fields, "model").strip()
        return [single] if single else []
    models = fields["models"]
    if not isinstance(models, list) or any(not isinstance(item, str) for item in models):
        raise DefinitionError("'models' must be a list of model ids.")
    cleaned = [item.strip() for item in models if item.strip()]
    if len(set(cleaned)) != len(cleaned):
        raise DefinitionError("A model is listed once; a step moves up to a different model.")
    return cleaned


def _open_reads(agent, consent: object, previous_backend: str) -> None:
    """Keep consent scoped to the sandboxed Codex role that received it."""
    if consent is not None and not isinstance(consent, bool):
        raise DefinitionError("accept_open_reads must be true or false.")
    sandboxed = agent.get("backend") == "codex" and agent.get("run_scope") == "sandbox"
    if consent is True:
        if not sandboxed:
            raise DefinitionError("Only a sandboxed Codex role can accept open reads.")
        _table(agent, "flags")[ACCEPT_OPEN_READS_FLAG] = True
    elif consent is False or previous_backend != agent.get("backend"):
        if "flags" in agent:
            agent["flags"].pop(ACCEPT_OPEN_READS_FLAG, None)


def role_with_backend(
    definitions: ProjectDefinitions, role_id: str, backend: str, model: str, *, accept_open_reads: bool
) -> str:
    """Change only the harness and model, preserving prompts, tools and role policy."""
    if not model.strip():
        raise DefinitionError("Name the model to run on this backend.")
    doc = tomlkit.parse(_base_text(ROLE, definitions, role_id, None))
    agent = doc["agent"]
    previous = agent["backend"]
    agent["backend"] = backend
    agent["model"] = model.strip()
    agent.pop("model_ladder", None)
    agent.pop("escalate_after", None)
    _open_reads(agent, True if accept_open_reads else None, previous)
    return tomlkit.dumps(doc)


def role_text_from_fields(base_text: str, role_id: str, fields: Mapping[str, Any]) -> str:
    """Return ``base_text`` with the form's fields written into it."""

    doc = tomlkit.parse(base_text)
    role, agent, completion = _table(doc, "role"), _table(doc, "agent"), _table(doc, "completion")
    role["id"] = role_id
    role["name"] = _string(fields, "name").strip()
    role["description"] = _string(fields, "description").strip()
    if not role["name"]:
        raise DefinitionError("A role needs a name.")
    previous_backend = str(agent.get("backend", ""))
    if "backend" in fields:
        backend = _string(fields, "backend").strip()
        if backend not in BACKENDS:
            raise DefinitionError(f"'backend' must be one of {', '.join(BACKENDS)}.")
        agent["backend"] = backend
    _open_reads(agent, fields.get(ACCEPT_OPEN_READS_FLAG), previous_backend)
    models = _role_models(fields)
    agent["model"] = models[0] if models else ""
    # One model never moves up, so it is the role's model and no ladder.
    if len(models) > 1:
        agent["model_ladder"] = models
    else:
        agent.pop("model_ladder", None)
    escalate_after = fields.get("escalate_after", DEFAULT_ESCALATE_AFTER)
    if isinstance(escalate_after, bool) or not isinstance(escalate_after, int) or escalate_after < 1:
        raise DefinitionError(
            "The failures before a step moves up to the next model are a whole number, 1 or more."
        )
    if len(models) > 1:
        agent["escalate_after"] = escalate_after

    # Absent in the form: what the role already says stays. Null: it says nothing.
    if "write_scope" in fields:
        scope = fields["write_scope"]
        if scope is None:
            agent.pop("write_scope", None)
        elif scope in WRITE_SCOPE_WORDS or (
            isinstance(scope, list) and scope and all(isinstance(item, str) for item in scope)
        ):
            agent["write_scope"] = scope
        else:
            raise DefinitionError(
                "'write_scope' must be \"none\", \"all\", or a list of path patterns."
            )

    tools = fields.get("tools") or {}
    current_backend = str(agent.get("backend", ""))
    known = KNOWN_TOOLS.get(current_backend, ())
    tools_table = _table(agent, "tools")
    existing_allowed = [str(item) for item in (tools_table.get("allowed") or [])]
    existing_disallowed = (
        []
        if current_backend != previous_backend and not known and not tools.get("chosen")
        else [str(item) for item in (tools_table.get("disallowed") or [])]
    )
    existing_none = bool(tools_table.get("none"))
    if tools.get("every"):
        tools_table["allowed"] = []
        tools_table["disallowed"] = []
        tools_table.pop("none", None)
    elif known:
        chosen = _names(tools.get("chosen", []), "tools", known)
        if not chosen:
            tools_table["allowed"] = []
            tools_table["disallowed"] = [item for item in existing_disallowed if item not in chosen]
            tools_table["none"] = True
        elif (
            not existing_allowed
            and not existing_none
            and existing_disallowed
            and chosen == [name for name in known if name not in existing_disallowed]
        ):
            # Unchanged "every tool except disallowed": keep allowed=[] instead of narrowing to KNOWN_TOOLS.
            tools_table["allowed"] = []
            tools_table["disallowed"] = existing_disallowed
            tools_table.pop("none", None)
        else:
            tools_table["allowed"] = chosen
            # Keep any disallowed tools the user did not explicitly re-enable in `chosen`.
            tools_table["disallowed"] = [item for item in existing_disallowed if item not in chosen]
            tools_table.pop("none", None)
    else:
        # Backends without a known tool list (e.g. Codex): unticking "Every tool" means no tools.
        chosen = [str(item) for item in (tools.get("chosen") or []) if isinstance(item, str) and item.strip()]
        tools_table["allowed"] = chosen
        tools_table["disallowed"] = [item for item in existing_disallowed if item not in chosen]
        if chosen:
            tools_table.pop("none", None)
        else:
            tools_table["none"] = True

    _table(doc, "prompt")["template"] = tomlkit.string(_string(fields, "prompt"), multiline=True)

    output = _table(completion, "output")
    ends = fields.get("ends")
    # May the role ask a person? The form does not edit it, so what the role
    # already says stays.
    asks = "ask" in [str(word) for word in (completion.get("outcomes") or [])]
    if ends == "decides":
        decisions = _names(fields.get("decisions", []), "decisions", DECISIONS)
        if not decisions:
            raise DefinitionError("A role that decides needs at least one decision it may give.")
        completion["marker"] = ""
        completion["outcomes"] = [*decisions, "ask"] if asks else decisions
        output["extract_decision"] = True
        record_kind = (completion.get("record") or {}).get("kind")
        if record_kind == REVIEW_VERDICT and fields.get("approve_needs") is not None:
            needs = fields["approve_needs"]
            if needs not in APPROVE_NEEDS:
                raise DefinitionError(f"'approve_needs' must be one of {', '.join(APPROVE_NEEDS)}.")
            output["approve_needs"] = needs
    elif ends == "done":
        completion["marker"] = str(completion.get("marker") or "") or DEFAULT_MARKER
        if asks:
            completion["outcomes"] = ["done", "blocked", "error", "ask"]
        else:
            completion.pop("outcomes", None)
        output["extract_decision"] = False
        output.pop("approve_needs_reading", None)
        output.pop("approve_needs", None)
        output.pop("approve_needs_tests", None)
    else:
        raise DefinitionError("'ends' must be 'done' or 'decides'.")

    timeout, cost = fields.get("timeout_minutes"), fields.get("max_cost_usd")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise DefinitionError("The time limit must be a whole number of minutes above zero.")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost <= 0:
        raise DefinitionError("The cost limit must be a number above zero.")
    completion["timeout_minutes"] = timeout
    completion["max_cost_usd"] = float(cost)
    return tomlkit.dumps(doc)


def _use_routes(step: Mapping[str, Any]) -> bool:
    routes = step.get("routes")
    if routes is None:
        return False
    if "then" not in step:
        return True
    if not isinstance(routes, list):
        return True
    return any(isinstance(route, Mapping) and route.get("when") for route in routes)


def workflow_text_from_fields(base_text: str, workflow_id: str, fields: Mapping[str, Any]) -> str:
    """Return a workflow's text from the form's steps, keeping the base's gates and fallback."""

    base = tomlkit.parse(base_text)
    name = _string(fields, "name").strip()
    if not name:
        raise DefinitionError("A workflow needs a name.")
    steps = fields.get("steps")
    if not isinstance(steps, list) or not steps:
        raise DefinitionError("A workflow needs at least one step.")
    has_routes = any(_use_routes(step) for step in steps if isinstance(step, Mapping))
    if not has_routes and any("when" in transition for transition in base.get("transitions", ())):
        # An older form sends one next step per outcome; saving it would drop fact routes.
        raise DefinitionError(
            "This workflow has routes chosen by facts (`when`), which the form cannot show. "
            "Edit its text."
        )

    doc = tomlkit.document()
    workflow = tomlkit.table()
    workflow["id"] = workflow_id
    workflow["name"] = name
    workflow["methodology"] = str(base.get("workflow", {}).get("methodology", "development"))
    doc["workflow"] = workflow

    base_steps = {
        str(entry.get("id", "")).strip(): entry
        for entry in base.get("steps", ())
        if isinstance(entry, Mapping) and str(entry.get("id", "")).strip()
    }
    step_tables, transition_tables = tomlkit.aot(), tomlkit.aot()
    for step in steps:
        if not isinstance(step, dict):
            raise DefinitionError("Each step must be an object.")
        step_id = str(step.get("id", "")).strip()
        step_role = str(step.get("role", "")).strip()
        table = tomlkit.table()
        table["id"] = step_id
        table["role"] = step_role
        if step.get("policy"):
            table["policy"] = str(step["policy"])
        # Preserve step attributes the form does not edit (e.g. freeze, max_visits).
        original_id = str(step.get("original_id", "")).strip()
        prior = base_steps.get(original_id) if original_id else None
        if prior is None:
            prior = base_steps.get(step_id)
        if "freeze" in step:
            if step["freeze"]:
                table["freeze"] = True
        elif prior is not None and "freeze" in prior:
            table["freeze"] = prior["freeze"]
        if step_role != "_builtin:human_gate":
            if "max_visits" in step:
                if step["max_visits"] is not None:
                    table["max_visits"] = int(step["max_visits"])
            elif prior is not None and "max_visits" in prior:
                table["max_visits"] = prior["max_visits"]
        if step_role == "_builtin:create_tasks":
            # A creating step's cap and what it creates (ADR-0053 decision 5):
            # from the form when it carries them, else kept as they were.
            for name in ("max_tasks", "from_failure", "tasks"):
                if step.get(name) is not None:
                    table[name] = step[name]
                elif name not in step and prior is not None and name in prior:
                    table[name] = prior[name]
        if step_role == "_builtin:command":
            # What the step runs: from the form when it carries it, else kept
            # as it was, so a form that does not edit it never drops it.
            for name in ("command", "timeout_seconds"):
                if step.get(name) is not None:
                    table[name] = step[name]
                elif name not in step and prior is not None and name in prior:
                    table[name] = prior[name]
        if step_role == "_builtin:merge":
            # Declared merge requirements (ADR-0053 decision 3): from the form
            # when it carries them, else kept as they were (or written out on save).
            if step.get("requires") is not None:
                table["requires"] = step["requires"]
            elif "requires" not in step and prior is not None and "requires" in prior:
                table["requires"] = prior["requires"]
        step_tables.append(table)

        if _use_routes(step):
            routes_list = step.get("routes")
            if not isinstance(routes_list, list):
                raise DefinitionError(f"Step {step_id!r}: 'routes' must be a list.")
            for route in routes_list:
                if not isinstance(route, dict):
                    raise DefinitionError(f"Step {step_id!r}: each route must be an object.")
                outcome = str(route.get("outcome", "")).strip()
                if outcome not in _VALID_OUTCOMES:
                    raise DefinitionError(f"Step {step_id!r}: {outcome!r} is not a way a step can end.")
                to_step = str(route.get("to") or "").strip()
                if not to_step:
                    continue
                transition = tomlkit.table()
                transition["from"] = step_id
                transition["trigger"] = f"{_COMPLETION}{outcome}"
                transition["to"] = to_step
                when_raw = route.get("when") or []
                if not isinstance(when_raw, list):
                    raise DefinitionError(f"Step {step_id!r}: 'when' must be a list of facts.")
                cleaned_when = [str(item).strip() for item in when_raw if str(item).strip()]
                if cleaned_when:
                    try:
                        parse_facts(cleaned_when)
                    except FactError as exc:
                        raise DefinitionError(f"Step {step_id!r}: {exc}") from exc
                    transition["when"] = cleaned_when
                if route.get("carry_output"):
                    transition["carry_output"] = True
                transition_tables.append(transition)
        else:
            for outcome, target in (step.get("then") or {}).items():
                if outcome not in _VALID_OUTCOMES:
                    raise DefinitionError(f"Step {step_id!r}: {outcome!r} is not a way a step can end.")
                if not isinstance(target, dict) or not target.get("to"):
                    continue
                transition = tomlkit.table()
                transition["from"] = step_id
                transition["trigger"] = f"{_COMPLETION}{outcome}"
                transition["to"] = str(target["to"])
                if target.get("carry_output"):
                    transition["carry_output"] = True
                transition_tables.append(transition)
    doc["steps"] = step_tables
    if len(transition_tables):
        doc["transitions"] = transition_tables
    for key in ("gates", "fallback"):
        if key in base:
            doc[key] = base[key]
    return tomlkit.dumps(doc)


def _base_text(kind: str, definitions: ProjectDefinitions, definition_id: str, copy_of: str | None) -> str:
    loaded = definitions.roles if kind == ROLE else definitions.workflows
    own = definitions.own_roles if kind == ROLE else definitions.own_workflows
    if copy_of is not None and (definition_id in loaded or definition_id in own):
        raise DefinitionError(
            f"A {kind} named {definition_id!r} already exists. Choose another name, or edit the existing {kind}."
        )
    if definition_id not in loaded and copy_of == BLANK:
        return _BLANK_ROLE if kind == ROLE else _BLANK_WORKFLOW
    for found in definitions.broken:
        # A copy of nothing is never one, and what cannot be read has no fields.
        if found.kind == kind and found.definition_id in (definition_id, copy_of):
            raise DefinitionError(
                f"{found.reason} Correct its text first: as text in the settings, or with `foreman {kind} set`."
            )
    source = definition_id if definition_id in loaded else copy_of
    if source is None or source not in loaded:
        raise DefinitionError(
            f"There is no {kind} {definition_id!r} yet. A new {kind} starts as a copy: say which one."
        )
    default = definitions.default_roles if kind == ROLE else definitions.default_workflows
    return _text(source, own, default, loaded[source].source_path)


def save_from_dashboard(
    store, project_id: str | None, kind: str, definition_id: str, body: Mapping[str, Any], *, changed_by: str
) -> dict[str, Any]:
    """Save one role or workflow from the editor: its text, or its form fields."""

    if kind not in (ROLE, WORKFLOW):
        raise DefinitionError(f"Unknown kind {kind!r}.")
    if isinstance(body.get("text"), str):
        text = body["text"]
    elif isinstance(body.get("fields"), dict):
        definitions = readable_definitions(store, project_id)
        base = _base_text(kind, definitions, definition_id, body.get("copy_of"))
        build = role_text_from_fields if kind == ROLE else workflow_text_from_fields
        text = build(base, definition_id, body["fields"])
    else:
        raise DefinitionError("Send either 'text' or 'fields'.")

    if kind == ROLE:
        saved = save_role(
            store, project_id, text, changed_by=changed_by, expected_id=definition_id, check_model=check_model
        )
    else:
        saved = save_workflow(store, project_id, text, changed_by=changed_by, expected_id=definition_id)
    return {"id": saved.id}


def reset_from_dashboard(
    store, project_id: str | None, kind: str, definition_id: str, *, changed_by: str
) -> dict[str, Any]:
    left = remove_definition(store, project_id, kind, definition_id, changed_by=changed_by)
    return {"id": definition_id, "shipped": left}

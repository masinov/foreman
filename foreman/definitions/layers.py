"""Roles and workflows in three layers: shipped, the workspace's, a project's.

Foreman ships roles and workflows as TOML files. The workspace may keep its
own text under any id (ADR-0024): that is the default every project starts
from. A project may keep its own over that. One with an id from the layer
below replaces it; one with a new id adds to it. Everything that runs or
shows a project's work reads its definitions through
:func:`project_definitions`; what has no project reads
:func:`workspace_definitions`.

Wherever a function takes ``project_id``, ``None`` means the workspace.

A save is refused when it breaks a definition of a set it reaches, so no
save leaves a project with a workflow that names a missing role or an outcome
its role cannot produce. A stored text can stop loading all the same: a newer
Foreman checks more, or ships another role. The engine then runs nothing for
the project (``usable.py``), and :func:`readable_definitions` still reads the
set, so that a person can open and correct the text.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field

import tomlkit

from ..data import definition_files, definition_text
from ..domain.errors import ForemanError
from ..domain.hand_merge import MERGE_ROLE
from ..domain.models import utc_now_text
from ..domain.settings import ProjectSettings, SettingsError
from ..store import ForemanStore
from .needs import workflow_need_errors
from .workflow_choice import label_step_errors, label_steps_nowhere, workflows_in_use
from .roles import RoleDefinition, RoleLoadError, branch_role_ids, write_scopes_of, ladder_room_of, load_role_text, load_roles
from .workflows import (
    WorkflowDefinition,
    WorkflowLoadError,
    default_workflows_dir,
    load_workflow,
    load_workflow_text,
    load_workflows,
)

ROLE = "role"
WORKFLOW = "workflow"

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class DefinitionError(ForemanError):
    """A role or workflow that cannot be saved or removed, with the reason."""

    def __init__(self, message: str = "", *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


#: A scope's own texts, by id: its roles' and its workflows'.
Texts = tuple[dict[str, str], dict[str, str]]

#: What a project's definitions are laid from over the shipped ones: its own
#: texts, and the workspace's under them.
StoredTexts = tuple[Texts, Texts]


@dataclass(frozen=True, slots=True)
class BrokenDefinition:
    """A role or workflow in force for a scope that does not load, with why."""

    kind: str
    definition_id: str
    #: Whose text it is: a project's id, or None for the workspace's.
    project_id: str | None
    text: str
    error: RoleLoadError | WorkflowLoadError
    #: The file Foreman ships, which does not fit the scope's own roles.
    shipped: bool = False

    @property
    def reason(self) -> str:
        """Why it does not load; it names the definition and whose it is."""

        return str(self.error)

    @property
    def key(self) -> tuple[str, str, str | None, bool]:
        return self.kind, self.definition_id, self.project_id, self.shipped


@dataclass(slots=True)
class ProjectDefinitions:
    """What one project runs with, and which of it is the project's own."""

    roles: dict[str, RoleDefinition]
    workflows: dict[str, WorkflowDefinition]
    #: Ids this scope keeps its own text for, and that text.
    own_roles: dict[str, str] = field(default_factory=dict)
    own_workflows: dict[str, str] = field(default_factory=dict)
    #: Ids the layers below define (whether or not this scope replaced them):
    #: what Foreman ships and, for a project, what the workspace keeps.
    shipped_roles: frozenset[str] = frozenset()
    shipped_workflows: frozenset[str] = frozenset()
    #: The workspace's text under a project's: what "back to the default" restores.
    default_roles: dict[str, str] = field(default_factory=dict)
    default_workflows: dict[str, str] = field(default_factory=dict)

    #: The definitions in force that do not load. Empty except where they were
    #: read to be looked at or corrected (:func:`readable_definitions`): what
    #: runs a project's work never gets a set with one.
    broken: tuple[BrokenDefinition, ...] = ()

    @property
    def texts(self) -> StoredTexts:
        """The stored texts these were loaded from, as :func:`stored_texts` reads them."""

        return (self.own_roles, self.own_workflows), (self.default_roles, self.default_workflows)


def _source(project_id: str | None, kind: str, definition_id: str) -> str:
    if project_id is None:
        return f"{kind} {definition_id!r} of the workspace"
    return f"{kind} {definition_id!r} of project {project_id!r}"


def _role_outcomes(roles: dict[str, RoleDefinition]) -> dict[str, tuple[str, ...]]:
    return {role_id: role.completion.outcomes for role_id, role in roles.items()}


def _assemble(project_id: str | None, own: Texts, default: Texts = ({}, {})) -> ProjectDefinitions:
    """Load the shipped definitions and lay the given texts over them.

    ``default`` is the workspace's texts under a project's ``own``; for the
    workspace itself there is nothing between it and what is shipped. Raises
    the first error of a definition in force that does not load.
    """

    definitions = _lay(project_id, own, default)
    if definitions.broken:
        raise definitions.broken[0].error
    return definitions


def _lay(project_id: str | None, own: Texts, default: Texts = ({}, {})) -> ProjectDefinitions:
    """:func:`_assemble` that goes past a definition that does not load, and names it in ``broken``.

    Under the id of a broken one the layer below stays, where it loads, so
    that the rest is read as well as it can be. Only the text in force is
    held against the scope: a workspace's text a project has its own over is
    not one the project runs with.
    """

    own_roles, own_workflows = own
    default_roles, default_workflows = default
    broken: list[BrokenDefinition] = []

    def in_force(own_texts: dict[str, str], default_texts: dict[str, str]):
        """Each id a layer keeps a text for, with its texts from the one in force down."""

        for definition_id in dict.fromkeys([*default_texts, *own_texts]):
            yield definition_id, [
                (scope, texts[definition_id])
                for scope, texts in ((project_id, own_texts), (None, default_texts))
                if definition_id in texts
            ]

    roles = load_roles()
    shipped_roles = frozenset(roles) | frozenset(default_roles)
    for role_id, texts in in_force(own_roles, default_roles):
        for position, (scope, text) in enumerate(texts):
            source = _source(scope, ROLE, role_id)
            try:
                role = load_role_text(text, source)
                if role.id != role_id:
                    raise RoleLoadError(f"{source}: the file says its id is {role.id!r}.")
            except RoleLoadError as exc:
                if position == 0:
                    broken.append(BrokenDefinition(ROLE, role_id, scope, text, exc))
                continue
            roles[role_id] = role
            break

    checks = {
        "available_role_ids": set(roles),
        "role_outcomes": _role_outcomes(roles),
        "branch_roles": branch_role_ids(roles),
        "write_scopes": write_scopes_of(roles),
        "ladder_room": ladder_room_of(roles),
        "roles": roles,
    }
    workflows: dict[str, WorkflowDefinition] = {}
    replaced = {*default_workflows, *own_workflows}
    try:
        workflows = load_workflows(**checks)
    except WorkflowLoadError:
        # A shipped workflow does not fit the scope's roles: find which.
        for path in definition_files(default_workflows_dir()):
            try:
                workflow = load_workflow(path, **checks)
            except WorkflowLoadError as exc:
                text = definition_text(path)
                workflow_id = _id_in(text, WORKFLOW) or path.name.removesuffix(".toml")
                if workflow_id not in replaced:
                    broken.append(BrokenDefinition(WORKFLOW, workflow_id, None, text, exc, shipped=True))
                continue
            workflows[workflow.id] = workflow
    shipped_workflows = (
        frozenset(workflows)
        | frozenset(default_workflows)
        | frozenset(found.definition_id for found in broken if found.shipped)
    )
    for workflow_id, texts in in_force(own_workflows, default_workflows):
        for position, (scope, text) in enumerate(texts):
            source = _source(scope, WORKFLOW, workflow_id)
            try:
                workflow = load_workflow_text(text, source, kept=True, **checks)
                if workflow.id != workflow_id:
                    raise WorkflowLoadError(f"{source}: the file says its id is {workflow.id!r}.")
            except WorkflowLoadError as exc:
                if position == 0:
                    broken.append(BrokenDefinition(WORKFLOW, workflow_id, scope, text, exc))
                continue
            workflows[workflow_id] = workflow
            break

    return ProjectDefinitions(
        roles=roles,
        workflows=workflows,
        own_roles=dict(own_roles),
        own_workflows=dict(own_workflows),
        shipped_roles=shipped_roles,
        shipped_workflows=shipped_workflows,
        default_roles=dict(default_roles),
        default_workflows=dict(default_workflows),
        broken=tuple(broken),
    )


def _id_in(text: str, kind: str) -> str | None:
    """The id a definition's text says it has, or None when it cannot be read."""

    try:
        section = tomllib.loads(text).get(kind)
    except tomllib.TOMLDecodeError:
        return None
    found = section.get("id") if isinstance(section, dict) else None
    return found if isinstance(found, str) else None


def _own_texts(store: ForemanStore, project_id: str | None) -> Texts:
    own_roles: dict[str, str] = {}
    own_workflows: dict[str, str] = {}
    for stored in store.current_definitions(project_id):
        (own_roles if stored.kind == ROLE else own_workflows)[stored.definition_id] = stored.body
    return own_roles, own_workflows


def _default_texts(store: ForemanStore, project_id: str | None) -> Texts:
    """What lies between the shipped files and this scope: the workspace's, under a project."""

    return ({}, {}) if project_id is None else _own_texts(store, None)


def stored_texts(store: ForemanStore, project_id: str | None) -> StoredTexts:
    """The texts a project's definitions would be loaded from now, without loading them.

    Equal to the ``texts`` of definitions loaded before exactly when nobody
    has changed a role or a workflow of the project or the workspace since:
    a running engine asks this before each step (FOR-F263).
    """

    return _own_texts(store, project_id), _default_texts(store, project_id)


def project_definitions(store: ForemanStore, project_id: str | None) -> ProjectDefinitions:
    """Return the roles and workflows a project runs with (the workspace's for ``None``).

    Raises :class:`RoleLoadError` or :class:`WorkflowLoadError` when a
    definition does not load.
    """

    own, default = stored_texts(store, project_id)
    return _assemble(project_id, own, default)


def readable_definitions(store: ForemanStore, project_id: str | None) -> ProjectDefinitions:
    """:func:`project_definitions` to look at and correct: one that does not load is in ``broken``.

    Never raises for a stored text. Not for running work: under the id of a
    broken definition is the one of the layer below, if there is one.
    """

    own, default = stored_texts(store, project_id)
    return _lay(project_id, own, default)


def workspace_definitions(store: ForemanStore) -> ProjectDefinitions:
    """The defaults: what Foreman ships with the workspace's own over it."""

    return project_definitions(store, None)


def _refuse_new_breaks(
    before: ProjectDefinitions, after: ProjectDefinitions, *, saved: tuple[str, str] | None = None
) -> None:
    """Raise what a change would break: the definition ``saved``, or one that loaded before it.

    One that did not load before the change does not refuse it: otherwise
    two broken definitions could never be corrected, each save being refused
    for the other.
    """

    known = {found.key for found in before.broken}
    for found in after.broken:
        if found.key not in known or (found.kind, found.definition_id) == saved:
            raise found.error


def _checked(
    store: ForemanStore, project_id: str | None, own: Texts, *, saved: tuple[str, str] | None = None
) -> ProjectDefinitions:
    """Load the scope with these texts, and every project a workspace change reaches.

    ``saved`` is the kind and id of the definition the change writes, which
    must load itself.
    """

    definitions = _lay(project_id, own, _default_texts(store, project_id))
    try:
        if definitions.broken:
            _refuse_new_breaks(readable_definitions(store, project_id), definitions, saved=saved)
    except (RoleLoadError, WorkflowLoadError) as exc:
        raise DefinitionError(str(exc)) from exc
    if project_id is None:
        for project in store.list_projects():
            before = readable_definitions(store, project.id)
            theirs = _lay(project.id, _own_texts(store, project.id), own)
            try:
                _refuse_new_breaks(before, theirs)
            except (RoleLoadError, WorkflowLoadError) as exc:
                raise DefinitionError(
                    f"Project {project.id!r} would no longer load with this change: {exc}"
                ) from exc
            for workflow_id, users in _workflows_in_use(store, project).items():
                if workflow_id in before.workflows and workflow_id not in theirs.workflows:
                    raise DefinitionError(
                        f"Project {project.id!r} uses workflow {workflow_id!r} "
                        f"({', '.join(users)}). {_change_first(users)}"
                    )
    return definitions


def _workflows_in_use(store: ForemanStore, project) -> dict[str, list[str]]:
    """The workflows a project's next tasks may run through, with what names each (ADR-0053)."""

    try:
        named = ProjectSettings.from_raw(project.settings or {})
    except SettingsError:
        named = ProjectSettings()  # the project's own settings are refused where they are saved
    return workflows_in_use(store, project, named)


def _change_first(users: list[str]) -> str:
    """What to change before a workflow some of a project's work names can go."""

    asks = []
    if "the project" in users:
        asks.append("the project's workflow")
    if any(user.startswith("workflow rule") for user in users):
        asks.append("its workflow_rules")
    if any(user.startswith("task ") for user in users):
        asks.append("the workflow those tasks name (`foreman task edit --workflow` or `--no-workflow`)")
    if "the project's sprints" in users:
        asks.append("its sprint_workflow setting")
    if any(user.startswith("sprint ") for user in users):
        asks.append("the workflow those sprints name")
    return f"Change {' and '.join(asks)} first."


def _require_project(store: ForemanStore, project_id: str | None):
    if project_id is None:
        return None
    project = store.get_project(project_id)
    if project is None:
        raise DefinitionError(f"Project {project_id!r} was not found.")
    return project


def _check_expected(kind: str, found: str, expected: str | None) -> None:
    if expected is not None and found != expected:
        raise DefinitionError(
            f"The text says its id is {found!r}, and this is {kind} {expected!r}. "
            f"An id is not changed by editing; save it as a new {kind} instead."
        )


def check_role_says_how_to_end(role: RoleDefinition) -> None:
    """Refuse a role whose prompt does not tell the agent how the engine reads its end.

    The engine looks for the completion marker, or for one of the role's
    decisions on a line of its own. Nothing joins that to the prompt but
    this check: an agent that is never told ends every run asked again.
    """

    prompt = role.prompt_template
    if role.completion.output.extract_decision:
        # "ask" is a question in a record, not a decision on a line of its own.
        missing = [
            word.upper()
            for word in role.completion.outcomes
            if word != "ask" and word.upper() not in prompt
        ]
        if missing:
            raise DefinitionError(
                f"Role {role.id!r} may decide {', '.join(missing)} but its prompt never says so. "
                "The prompt must tell the agent to end with each decision in capitals, "
                "for example 'DENY: <reason>'."
            )
    elif role.completion.marker:
        if "{completion_marker}" not in prompt and role.completion.marker not in prompt:
            raise DefinitionError(
                f"Role {role.id!r} ends with the marker {role.completion.marker} but its prompt never "
                "says so. Tell the agent to end with {completion_marker}."
            )


def save_role(
    store: ForemanStore,
    project_id: str | None,
    text: str,
    *,
    changed_by: str,
    expected_id: str | None = None,
    check_model: Callable[[str, str], str | None] | None = None,
) -> RoleDefinition:
    """Save a role for one project or the workspace, under the id the text gives.

    ``check_model(backend, model)`` says why the agent program cannot run a
    model, or ``None``. It is asked when the save names a model the role did
    not have before, and its answer refuses the save.
    """

    _require_project(store, project_id)
    try:
        role = load_role_text(text, "the role")
    except RoleLoadError as exc:
        raise DefinitionError(str(exc)) from exc
    _check_expected(ROLE, role.id, expected_id)
    check_role_says_how_to_end(role)
    if not _ID_RE.match(role.id):
        raise DefinitionError(
            f"A role id is lower-case letters, digits and underscores, starting with a letter; got {role.id!r}."
        )
    own_roles, own_workflows = _own_texts(store, project_id)
    own_roles[role.id] = text
    definitions = _checked(store, project_id, (own_roles, own_workflows), saved=(ROLE, role.id))
    if check_model is not None:
        before = readable_definitions(store, project_id).roles.get(role.id)
        known = set()
        if before is not None and before.agent.backend == role.agent.backend:
            known = {before.agent.model, *before.agent.model_ladder}
        for model in dict.fromkeys((role.agent.model, *role.agent.model_ladder)):
            if model and model not in known:
                problem = check_model(role.agent.backend, model)
                if problem:
                    raise DefinitionError(problem)
    store.add_definition_revision(
        project_id=project_id,
        kind=ROLE,
        definition_id=role.id,
        body=text,
        removed=False,
        changed_by=changed_by,
        changed_at=utc_now_text(),
    )
    return definitions.roles[role.id]


def _check_projects_using(
    store: ForemanStore, project_id: str | None, workflow: WorkflowDefinition
) -> None:
    """Refuse a workflow, saved or gone back to, that does not fit a project using it.

    Its routes name a label or path group the project does not, its steps need
    a resource the project may not use, or it lacks the last step the
    project's ``label_needs`` names.

    Every project that would run it: this project, or for the workspace every
    project on that workflow without its own of the same id. Checked here, when
    it is put in force, because a project's engine refuses to start on such a
    workflow (sprint 69 review: saving one stopped a project's engine).
    """

    if project_id is not None:
        candidates = [p for p in [store.get_project(project_id)] if p is not None]
    else:
        candidates = [
            p
            for p in store.list_projects()
            if workflow.id not in _own_texts(store, p.id)[1]
        ]
    problems: list[str] = []
    for project in candidates:
        if workflow.id not in _workflows_in_use(store, project):
            continue
        try:
            named = ProjectSettings.from_raw(project.settings or {})
        except SettingsError:
            continue  # the project's own settings are refused where they are saved
        for error in workflow.route_project_errors(
            labels=named.labels, path_groups=named.path_groups
        ):
            problems.append(f"Project {project.id}: {error}")
        # Its steps' needs name only resources the project may use (ADR-0051 decision 9).
        for error in workflow_need_errors(store, project, workflow, named):
            problems.append(f"Project {project.id}: {error}")
        # Nor does it drop the only step a label's needs name.
        before = readable_definitions(store, project.id).workflows
        already = label_steps_nowhere(store, project, named, before)
        for error in label_step_errors(
            store, project, named, {**before, workflow.id: workflow}, already=already
        ):
            problems.append(f"Project {project.id}: {error}")
    if problems:
        raise DefinitionError(
            f"Workflow {workflow.id!r} cannot be used: projects use it whose settings "
            f"do not fit its routes and steps, or that may not use what its steps need. "
            f"{' '.join(problems)}"
        )


def _with_declared_requires(text: str, workflow: WorkflowDefinition) -> str:
    """Write resolved ``requires`` into any ``_builtin:merge`` step that omitted it.

    When a stored workflow without a ``requires`` declaration is loaded,
    ``legacy_merge_requirements`` gives its merge step the list the old guard
    rules applied. Saving the workflow writes that list out into the stored
    TOML so the declaration is explicit from then on.
    """

    if not workflow.has_merge_step:
        return text
    doc = tomlkit.parse(text)
    changed = False
    for step_table in doc.get("steps", ()):
        if not isinstance(step_table, dict):
            continue
        if step_table.get("role") != MERGE_ROLE or "requires" in step_table:
            continue
        step = workflow.get_step(str(step_table.get("id", "")))
        if step is not None and step.requires is not None:
            step_table["requires"] = [req.to_toml() for req in step.requires]
            changed = True
    return tomlkit.dumps(doc) if changed else text


def save_workflow(
    store: ForemanStore,
    project_id: str | None,
    text: str,
    *,
    changed_by: str,
    expected_id: str | None = None,
) -> WorkflowDefinition:
    """Save a workflow for one project or the workspace, under the id the text gives."""

    _require_project(store, project_id)
    own_roles, own_workflows = _own_texts(store, project_id)
    current = readable_definitions(store, project_id)
    try:
        workflow = load_workflow_text(
            text,
            "the workflow",
            available_role_ids=set(current.roles),
            role_outcomes=_role_outcomes(current.roles),
            branch_roles=branch_role_ids(current.roles),
            write_scopes=write_scopes_of(current.roles),
            ladder_room=ladder_room_of(current.roles),
            roles=current.roles,
        )
    except WorkflowLoadError as exc:
        raise DefinitionError(str(exc), field=exc.field) from exc
    _check_expected(WORKFLOW, workflow.id, expected_id)
    if not _ID_RE.match(workflow.id):
        raise DefinitionError(
            f"A workflow id is lower-case letters, digits and underscores, starting with a letter; got {workflow.id!r}."
        )
    written = _with_declared_requires(text, workflow)
    own_workflows[workflow.id] = written
    definitions = _checked(store, project_id, (own_roles, own_workflows), saved=(WORKFLOW, workflow.id))
    _check_projects_using(store, project_id, workflow)
    store.add_definition_revision(
        project_id=project_id,
        kind=WORKFLOW,
        definition_id=workflow.id,
        body=written,
        removed=False,
        changed_by=changed_by,
        changed_at=utc_now_text(),
    )
    return definitions.workflows[workflow.id]


def remove_definition(
    store: ForemanStore, project_id: str | None, kind: str, definition_id: str, *, changed_by: str
) -> bool:
    """Drop the scope's own text for one definition.

    An id the layer below defines goes back to that definition, which must fit
    the projects that use it as one that is saved must; any other id is gone.
    Returns whether a definition is left under the id.
    """

    project = _require_project(store, project_id)
    own_roles, own_workflows = _own_texts(store, project_id)
    own = own_roles if kind == ROLE else own_workflows
    if definition_id not in own:
        keeper = "The workspace" if project_id is None else f"Project {project_id!r}"
        raise DefinitionError(f"{keeper} keeps no {kind} of its own called {definition_id!r}.")
    del own[definition_id]
    definitions = _checked(store, project_id, (own_roles, own_workflows))
    left = definition_id in (definitions.roles if kind == ROLE else definitions.workflows)
    if project is not None and kind == WORKFLOW and not left:
        users = _workflows_in_use(store, project).get(definition_id)
        if users:
            raise DefinitionError(
                f"Project {project_id!r} uses workflow {definition_id!r} "
                f"({', '.join(users)}). {_change_first(users)}"
            )
    if kind == WORKFLOW and left:
        _check_projects_using(store, project_id, definitions.workflows[definition_id])
    store.add_definition_revision(
        project_id=project_id,
        kind=kind,
        definition_id=definition_id,
        body="",
        removed=True,
        changed_by=changed_by,
        changed_at=utc_now_text(),
    )
    return left

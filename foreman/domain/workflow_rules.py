"""Which workflow a task gets: its own, a project's rule, or the project's (ADR-0053 decision 1).

A task may name a workflow. A project may say which workflow its tasks get
by their type and labels: ``workflow_rules``, an ordered list of rules. A
rule has ``types`` or ``labels`` or both, and a ``workflow``. It matches a
task whose type is one of its ``types`` (when given) and which carries every
one of its ``labels`` (when given). When a task's instance is created
(``definitions/task_workflow.py``) its workflow is the one it names, else the
first matching rule's, else the project's; the instance records which of
the three chose, and for a rule its position (from 1) and its text as it was.

Choosing by the paths a task changes is not here: the paths are not known
when a task starts. It stays in a workflow's conditional routes (ADR-0041).

This module is the shape of a rule and the choice, and nothing else: whether
a workflow a rule or a task names exists and is one the project can use is
checked against the project's definitions (``definitions/workflow_choice.py``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .labels import LabelError, check_name
from .models import TASK_TYPES

#: How an instance's workflow was chosen.
CHOSEN_BY_TASK = "task"
CHOSEN_BY_RULE = "rule"
CHOSEN_BY_PROJECT = "project"
#: A sprint's workflow the sprint named (ADR-0053 decision 1); a sprint that
#: names none has the project's ``sprint_workflow`` (``project``).
CHOSEN_BY_SPRINT = "sprint"
CHOSEN_BY: tuple[str, ...] = (CHOSEN_BY_TASK, CHOSEN_BY_RULE, CHOSEN_BY_PROJECT, CHOSEN_BY_SPRINT)

_RULE_KEYS = frozenset({"types", "labels", "workflow"})


class WorkflowRuleError(ValueError):
    """A ``workflow_rules`` setting that is not valid."""


@dataclass(frozen=True, slots=True)
class WorkflowRule:
    """One rule of ``workflow_rules``: which tasks it matches and the workflow they get."""

    workflow: str
    types: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()

    def matches(self, task_type: str, labels: Sequence[str]) -> bool:
        """Whether a task of ``task_type`` carrying ``labels`` gets this rule's workflow."""

        if self.types and task_type not in self.types:
            return False
        return all(label in labels for label in self.labels)

    def as_dict(self) -> dict[str, Any]:
        """The rule as the setting writes it: only the keys it has."""

        shown: dict[str, Any] = {}
        if self.types:
            shown["types"] = list(self.types)
        if self.labels:
            shown["labels"] = list(self.labels)
        shown["workflow"] = self.workflow
        return shown

    def text(self) -> str:
        """The rule's text, as an instance records it: compact JSON, keys in a fixed order."""

        return json.dumps(self.as_dict(), separators=(", ", ": "))

    def describe(self) -> str:
        """One line for a person: ``types=bug,fix labels=security -> development_secure``."""

        parts = []
        if self.types:
            parts.append("types=" + ",".join(self.types))
        if self.labels:
            parts.append("labels=" + ",".join(self.labels))
        return f"{' '.join(parts)} -> {self.workflow}"


def _names(value: Any, *, where: str, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise WorkflowRuleError(f"{where}: {key} must be a list of at least one name, got {value!r}.")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise WorkflowRuleError(f"{where}: {key} must be a list of names, got {item!r}.")
        if item not in names:
            names.append(item)
    return tuple(names)


def parse_workflow_rules(value: Any) -> tuple[WorkflowRule, ...]:
    """Validate the ``workflow_rules`` setting's shape: a list of rules, in order.

    A rule is an object with ``types`` or ``labels`` or both (each a list of
    at least one name), and a ``workflow``. A task type must be one Foreman
    has; a label must be a label's name (whether the project names it, and
    whether the workflow exists and is sound, is checked where the project's
    definitions are at hand).
    """

    if value is None or value == []:
        return ()
    if not isinstance(value, list):
        raise WorkflowRuleError(
            "workflow_rules must be a list of rules, each an object with types or labels "
            f"or both, and a workflow; got {type(value).__name__}."
        )
    rules: list[WorkflowRule] = []
    for position, raw in enumerate(value, start=1):
        where = f"workflow_rules rule {position}"
        if not isinstance(raw, dict):
            raise WorkflowRuleError(f"{where} must be an object, got {raw!r}.")
        unknown = sorted(set(raw) - _RULE_KEYS)
        if unknown:
            raise WorkflowRuleError(
                f"{where} has unknown keys {', '.join(map(repr, unknown))}; "
                "a rule has types, labels and workflow."
            )
        if "types" not in raw and "labels" not in raw:
            raise WorkflowRuleError(
                f"{where} has neither types nor labels: it would match every task. "
                "Set the project's workflow for that."
            )
        types = _names(raw["types"], where=where, key="types") if "types" in raw else ()
        for task_type in types:
            if task_type not in TASK_TYPES:
                raise WorkflowRuleError(
                    f"{where}: {task_type!r} is not a task type; expected one of "
                    f"{', '.join(TASK_TYPES)}."
                )
        labels = _names(raw["labels"], where=where, key="labels") if "labels" in raw else ()
        for label in labels:
            try:
                check_name(label, what="Label")
            except LabelError as exc:
                raise WorkflowRuleError(f"{where}: {exc}") from exc
        workflow = raw.get("workflow")
        if not isinstance(workflow, str) or not workflow.strip():
            raise WorkflowRuleError(f"{where} must name a workflow, got {workflow!r}.")
        rules.append(WorkflowRule(workflow=workflow.strip(), types=types, labels=labels))
    return tuple(rules)


def shadowed_rules(rules: Sequence[WorkflowRule]) -> list[tuple[int, int]]:
    """The rules that never choose, each with the earlier rule that matches every task it does.

    Positions from 1, as an instance records them. A rule is shadowed by an
    earlier one that asks for no type it does not ask for, and for no label
    beyond its own.
    """

    found: list[tuple[int, int]] = []
    for position, rule in enumerate(rules, start=1):
        for earlier_position, earlier in enumerate(rules[: position - 1], start=1):
            types = not earlier.types or (bool(rule.types) and set(rule.types) <= set(earlier.types))
            if types and set(earlier.labels) <= set(rule.labels):
                found.append((position, earlier_position))
                break
    return found


def shadow_warnings(rules: Sequence[WorkflowRule]) -> list[str]:
    """:func:`shadowed_rules` in words, one line for each."""

    return [
        f"Rule {position} never chooses: rule {earlier} comes first and matches every task it does. "
        "Put the more specific rule first."
        for position, earlier in shadowed_rules(rules)
    ]


@dataclass(frozen=True, slots=True)
class WorkflowChoice:
    """Which workflow a task gets, and what chose it."""

    workflow_id: str
    #: ``CHOSEN_BY``: the task's own name, a rule, or the project's.
    chosen_by: str
    #: For a rule: its position in ``workflow_rules`` (from 1) and its text.
    rule_position: int | None = None
    rule_text: str | None = None

    def describe(self) -> str:
        """How it was chosen, for a person."""

        if self.chosen_by == CHOSEN_BY_TASK:
            return "named by the task"
        if self.chosen_by == CHOSEN_BY_SPRINT:
            return "named by the sprint"
        if self.chosen_by == CHOSEN_BY_RULE:
            return f"chosen by workflow rule {self.rule_position}: {self.rule_text}"
        return "the project's"


def choose_workflow(
    *,
    named: str | None,
    task_type: str,
    labels: Sequence[str],
    rules: Sequence[WorkflowRule],
    project_workflow_id: str,
) -> WorkflowChoice:
    """The workflow a task gets: the one it names, else the first matching rule's, else the project's."""

    if named:
        return WorkflowChoice(workflow_id=named, chosen_by=CHOSEN_BY_TASK)
    for position, rule in enumerate(rules, start=1):
        if rule.matches(task_type, labels):
            return WorkflowChoice(
                workflow_id=rule.workflow,
                chosen_by=CHOSEN_BY_RULE,
                rule_position=position,
                rule_text=rule.text(),
            )
    return WorkflowChoice(workflow_id=project_workflow_id, chosen_by=CHOSEN_BY_PROJECT)


__all__ = [
    "CHOSEN_BY",
    "CHOSEN_BY_PROJECT",
    "CHOSEN_BY_RULE",
    "CHOSEN_BY_SPRINT",
    "CHOSEN_BY_TASK",
    "WorkflowChoice",
    "WorkflowRule",
    "WorkflowRuleError",
    "choose_workflow",
    "parse_workflow_rules",
    "shadow_warnings",
    "shadowed_rules",
]

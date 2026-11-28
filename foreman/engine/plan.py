"""The plan a planner step writes: criteria, how each is checked, expected files (ADR-0041 section 2).

The planner role declares a record of kind ``plan`` (``foreman/data/roles/planner.toml``).
Foreman checks its shape like any record (``definitions.records``); this module adds
what a shape cannot say, writes the words later prompts and the task page show, and
applies a finished plan to the task:

- A task with no acceptance criteria gets the plan's, so ``no_criteria`` stops holding.
- A task that had criteria keeps them as written. The plan adds a criterion only
  when it marks it ``added``, which the planner does when the filer's list left
  something the task needs unchecked.
- The expected files stay with the plan's run: the plan is read back from it, the
  planner's reasoning never is.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ..domain.models import Event, Run, Task
from ..repo.git import GitError, own_commit_changes
from .verdict import _ITEM_START, criteria_items, normal_text

#: The kind of record the planner role declares.
PLAN_KIND = "plan"
#: The event a finished plan is recorded with.
PLAN_EVENT = "engine.plan_recorded"
#: How a criterion is checked: a test, a command, or the reviewer's judgement.
CHECK_KINDS = ("test", "command", "judgement")
#: A check that is a thing to run; the others are a reviewer's reading.
_RUNNABLE = ("test", "command")


#: Bounds on a plan: it is read by prompts and the task page, so it stays a plan.
MAX_CRITERIA = 40
MAX_EXPECTED_FILES = 60
MAX_FIELD_CHARS = 600
MAX_PLAN_TEXT_CHARS = 16000


def _norm(text: str) -> str:
    """A criterion's text for telling whether two are the same: case, spacing, punctuation and a bullet ignored."""

    return normal_text(_ITEM_START.sub("", text))


def named_test_file(how: str) -> str:
    """The file a ``test`` check's ``how`` names: its first word, before ``::``."""

    words = how.strip().split()
    return words[0].split("::")[0] if words else ""


def check_plan(
    fields: Mapping[str, Any],
    *,
    filed: Sequence[str] | None = None,
    new_files: Collection[str] | None = None,
) -> list[str]:
    """What a well-formed record's shape cannot say, in words: empty when the plan is usable.

    ``filed`` is the task's own criteria, when it has any: a criterion the plan
    does not mark ``added`` must be one of them, as written. ``new_files`` is
    what the planner's commits added (and what earlier plans froze): a ``test``
    check must name one of them, so the developer is never handed a check in a
    file that already existed. Both are checked only when given.
    """

    criteria = fields.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        return ["`criteria` lists no criterion: a plan states at least one"]
    problems: list[str] = []
    entries = [e for e in criteria if isinstance(e, Mapping)]
    if len(entries) > MAX_CRITERIA:
        problems.append(f"`criteria` lists {len(entries)} criteria: a plan has at most {MAX_CRITERIA}")
    files = [e for e in fields.get("expected_files") or [] if isinstance(e, Mapping)]
    if len(files) > MAX_EXPECTED_FILES:
        problems.append(f"`expected_files` lists {len(files)} files: a plan has at most {MAX_EXPECTED_FILES}")
    filed_norm = {_norm(item) for item in filed or ()}
    for entry in entries:
        text = str(entry.get("criterion") or "").strip()
        if "\n" in text or "\r" in text:
            problems.append(f"criterion {text.splitlines()[0][:60]!r} has a line break: a criterion is one line")
        for name in ("criterion", "how"):
            if len(str(entry.get(name) or "")) > MAX_FIELD_CHARS:
                problems.append(f"a criterion's `{name}` is over {MAX_FIELD_CHARS} characters: {text[:40]!r}")
        if filed and entry.get("added") is not True and _norm(text) not in filed_norm:
            problems.append(
                f"criterion {text[:80]!r} is marked not added but is not one the task lists: "
                "keep a filed criterion exactly as written, or mark a new one `added`"
            )
        if new_files is not None and entry.get("check") == "test":
            named = named_test_file(str(entry.get("how") or ""))
            if named not in new_files:
                problems.append(
                    f"the check for {text[:60]!r} names {named!r}, which your commits did not add: "
                    "write each check in a new test file of your own"
                )
    seen: set[str] = set()
    for entry in files:
        path = str(entry.get("path") or "").strip()
        if path.startswith(("/", "~")) or ".." in path.replace("\\", "/").split("/"):
            problems.append(f"`expected_files` path {path!r} must be relative to the repository")
        elif "\\" in path:
            problems.append(f"`expected_files` path {path!r} must use `/`, not a backslash")
        if path in seen:
            problems.append(f"`expected_files` names {path!r} twice")
        seen.add(path)
    return problems


def plan_problems(
    repo_path: str,
    task: Task,
    fields: Mapping[str, Any],
    *,
    before: str | None,
    after: str | None,
    default_branch: str,
) -> list[str]:
    """What is wrong with a finished plan, given the task and what the planner committed.

    The checks :func:`check_plan` makes with the task's own criteria and the
    files the step's commits added (or an earlier plan froze). When git cannot
    say what was added, only the criteria are checked.
    """

    new_files: set[str] | None = None
    if after is not None:
        try:
            changes = own_commit_changes(
                repo_path, before=before, after=after, default_branch=default_branch
            ) if after != before else []
            new_files = {c.path for c in changes if c.status == "added"} | set(task.frozen.files)
        except GitError:
            new_files = None
    return check_plan(fields, filed=criteria_items(task.acceptance_criteria), new_files=new_files)


@dataclass(frozen=True, slots=True)
class PlanSummary:
    """What a plan holds, counted, and what it did to the task's criteria."""

    criteria: int
    checks: int
    expected_files: int
    #: The criteria the plan appended to a task that had its own.
    added: tuple[str, ...] = ()
    #: Whether the task had no criteria before and took the plan's.
    set_criteria: bool = False

    @property
    def line(self) -> str:
        """The Activity's words: "Planned: 4 criteria, 3 checks, 5 expected files"."""

        return (
            f"Planned: {_count(self.criteria, 'criterion', 'criteria')}, "
            f"{_count(self.checks, 'check')}, {_count(self.expected_files, 'expected file')}"
        )

    def payload(self, *, step: str) -> dict[str, Any]:
        return {
            "step": step,
            "criteria": self.criteria,
            "checks": self.checks,
            "expected_files": self.expected_files,
            "set_criteria": self.set_criteria,
            "added": list(self.added),
        }


def _count(number: int, singular: str, plural: str | None = None) -> str:
    return f"{number} {singular if number == 1 else plural or singular + 's'}"


def summarize(fields: Mapping[str, Any]) -> PlanSummary:
    criteria = [e for e in fields.get("criteria") or [] if isinstance(e, Mapping)]
    return PlanSummary(
        criteria=len(criteria),
        checks=sum(1 for entry in criteria if entry.get("check") in _RUNNABLE),
        expected_files=len(fields.get("expected_files") or []),
    )


def apply_plan(task: Task, fields: Mapping[str, Any]) -> PlanSummary:
    """Set the task's acceptance criteria from a plan; ``task`` is changed in place."""

    summary = summarize(fields)
    planned = [str(e.get("criterion") or "").strip() for e in fields.get("criteria") or []]
    own = criteria_items(task.acceptance_criteria)
    if not own:
        task.acceptance_criteria = "\n".join(f"- {text}" for text in planned if text)
        return replace(summary, set_criteria=True)
    filed = {_norm(item) for item in own}
    added: list[str] = []
    for entry in fields.get("criteria") or []:
        text = str(entry.get("criterion") or "").strip()
        if entry.get("added") is True and text and _norm(text) not in filed:
            added.append(text)
            filed.add(_norm(text))
    if added:
        # In the style the criteria were filed in: a person's lines without
        # bullets stay one criterion each, and a bulleted list gets bullets.
        kept = (task.acceptance_criteria or "").rstrip()
        bulleted = any(_ITEM_START.match(line) for line in kept.splitlines() if line.strip())
        task.acceptance_criteria = kept + "".join(
            f"\n{'- ' if bulleted else ''}{text}" for text in added
        )
    return replace(summary, added=tuple(added))


def plan_fields(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The fields of a stored plan record, or None when it is not one."""

    if not record or record.get("kind") != PLAN_KIND or not isinstance(record.get("fields"), dict):
        return None
    return record["fields"]


def applied_plan_run_ids(events: Sequence[Event]) -> set[str]:
    """The runs whose plan was applied to the task: a refused plan has no such event."""

    return {
        str(event.payload["plan_run_id"])
        for event in events
        if event.event_type == PLAN_EVENT and event.payload.get("plan_run_id")
    }


def plan_decision(fields: Mapping[str, Any] | None) -> str:
    """What the planner decided about a change to a frozen file, for the developer; empty when nothing."""

    text = _clip((fields or {}).get("decision"), 4000) if fields else ""
    return f"The planner judged your change to its frozen checks:\n\n{text}" if text else ""


def latest_plan(runs: Sequence[Run], events: Sequence[Event]) -> tuple[Run, dict[str, Any]] | None:
    """The newest applied plan among ``runs`` (oldest first): a plan Foreman refused is not the plan."""

    applied = applied_plan_run_ids(events)
    for run in reversed(runs):
        fields = plan_fields(run.record) if run.status == "completed" and run.id in applied else None
        if fields is not None:
            return run, fields
    return None


_CHECK_WORDS = {"test": "test", "command": "command", "judgement": "the reviewer's judgement"}


def _clip(text: Any, limit: int = MAX_FIELD_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def plan_text(fields: Mapping[str, Any] | None, frozen_files: Sequence[str] = ()) -> str:
    """The plan as the developer and the reviewer are given it: checks and expected files.

    The planner's own summary and reasoning are left out: another mind's
    reasoning is never an input (ADR-0040 principle 3). ``frozen_files`` are
    the checks the plan froze: the developer makes them pass and does not edit
    them. The text is bounded, whatever the plan holds.
    """

    if not fields:
        return ""
    parts = ["### The plan (written by the planner before the developer started)"]
    parts.append("#### Criteria and how each is checked")
    for number, entry in enumerate(fields.get("criteria") or [], start=1):
        if number > MAX_CRITERIA:
            parts.append(f"... and {len(fields['criteria']) - MAX_CRITERIA} more (cut)")
            break
        if not isinstance(entry, Mapping):
            continue
        kind = _CHECK_WORDS.get(str(entry.get("check")), str(entry.get("check") or ""))
        parts.append(
            f"{number}. {_clip(entry.get('criterion'))}\n   - Checked by: {kind}: {_clip(entry.get('how'))}"
        )
    parts.append("#### Expected files, and why each will change")
    files = [e for e in fields.get("expected_files") or [] if isinstance(e, Mapping)][:MAX_EXPECTED_FILES]
    parts.append(
        "\n".join(f"- `{_clip(e.get('path'), 300)}`: {_clip(e.get('why'))}" for e in files)
        if files
        else "None named."
    )
    if frozen_files:
        parts.append(
            "#### Frozen files\n"
            "The planner's checks are frozen. Do not edit these files: make them pass by changing the "
            "code. If a check is wrong, say so in your report or ask a person; the planner then judges "
            "it, and a change to a frozen file is refused at the merge until it does.\n"
            + "\n".join(f"- `{path}`" for path in frozen_files)
        )
    text = "\n\n".join(parts)
    return text if len(text) <= MAX_PLAN_TEXT_CHARS else text[:MAX_PLAN_TEXT_CHARS] + "\n... (cut)"


def plan_payload(runs: Sequence[Run], events: Sequence[Event]) -> dict[str, Any] | None:
    """The applied plan for the task page: criteria with their checks, and expected files.

    Each criterion says who wrote it: ``filed`` (the task listed it) or
    ``planner`` (the task had none and took the plan's, or the plan added it).
    """

    found = latest_plan(runs, events)
    if found is None:
        return None
    run, fields = found
    wrote_all = any(
        event.event_type == PLAN_EVENT
        and event.payload.get("plan_run_id") == run.id
        and event.payload.get("set_criteria") is True
        for event in events
    )
    return {
        "run_id": run.id,
        "step": run.workflow_step,
        "completed_at": run.completed_at,
        "summary": _clip(fields.get("summary"), 2000),
        "criteria": [
            {
                "criterion": _clip(e.get("criterion")),
                "check": e.get("check"),
                "how": _clip(e.get("how")),
                "added": e.get("added") is True,
                "origin": "planner" if wrote_all or e.get("added") is True else "filed",
            }
            for e in (fields.get("criteria") or [])[:MAX_CRITERIA]
            if isinstance(e, Mapping)
        ],
        "expected_files": [
            {"path": _clip(e.get("path"), 300), "why": _clip(e.get("why"))}
            for e in (fields.get("expected_files") or [])[:MAX_EXPECTED_FILES]
            if isinstance(e, Mapping)
        ],
    }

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

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ..domain.frozen import normal_path
from ..domain.models import Event, Run, Task
from ..history.plans import PLAN_EVENT, PLAN_KIND, applied_plan_run_ids
from ..repo.frozen import default_changed_since_pin, judge_files, judge_touched
from ..repo.git import GitError, merge_bases, own_commit_changes, tree_entry_at
from .verdict import bullet_free, criteria_items, has_item_start, normal_text

#: How a criterion is checked: a test, a command, or the reviewer's judgement.
CHECK_KINDS = ("test", "command", "judgement")
#: A check that is a thing to run; the others are a reviewer's reading.
_RUNNABLE = ("test", "command")


#: The one limit on a plan's length (:func:`plan_size`), against runaway output
#: and nothing else (owner, 2026-12-22: "It is just a runaway protection, not
#: something that should block perfectly feasible tasks"). No field and no count
#: has a limit of its own. The number is an estimate, not a measurement: a plan
#: of 40 criteria and 60 files (the most Foreman took before), with 300
#: characters in every field, is about 65,000, and this is half as much again.
#: It is about 25,000 tokens, which a later prompt still has room for.
MAX_PLAN_CHARS = 100_000
#: What the refusal of a longer plan starts with: the corrective retry knows it by this.
PLAN_TOO_LONG = "the plan is too long"
#: Past this, :func:`plan_text` shortens the explanations (``why``), never anything else.
MAX_PLAN_TEXT_CHARS = 16000
#: What a shortened explanation keeps at least: a sentence or two, as the planner is asked for.
MIN_WHY_CHARS = 200
_SHORTENED = "… (shortened)"


def plan_size(fields: Mapping[str, Any]) -> int:
    """How long a plan is, in characters: all of it, as compact JSON, so its layout does not count."""

    return len(json.dumps(fields, ensure_ascii=False, separators=(",", ":")))


def _norm(text: str) -> str:
    """A criterion's text for telling whether two are the same: case, spacing, punctuation and a bullet ignored."""

    return normal_text(bullet_free(text))


_QUOTES = re.compile(r"[`'\"]")


def named_test_file(how: str) -> str:
    """The file a ``test`` check's ``how`` names: its first word, before ``::``.

    Written as a model writes it: in backticks or quotes, with a ``./``, or
    followed by a colon (``tests/test_a.py: test_x``); all name the same file.
    """

    words = how.strip().split()
    if not words:
        return ""
    word = _QUOTES.sub("", words[0]).split("::")[0].rstrip(":,;")
    return normal_path(word)


def check_plan(
    fields: Mapping[str, Any],
    *,
    filed: Sequence[str] | None = None,
    new_files: Collection[str] | None = None,
    touched: Collection[str] | None = None,
) -> list[str]:
    """What a well-formed record's shape cannot say, in words: empty when the plan is usable.

    ``filed`` is the task's own criteria, when it has any: a criterion the plan
    does not mark ``added`` must be one of them, as written. ``new_files`` is
    the planner's own check files (see :func:`plan_problems`): a ``test``
    check must name one of them, so the developer is never handed a check in a
    file that already existed. ``touched`` are the frozen files a developer
    changed: each path in ``accept`` must be one. All are checked only when given.

    A plan's length is refused only past ``MAX_PLAN_CHARS``, and then alone:
    what else is wrong with runaway output could be as long as the output.
    """

    size = plan_size(fields)
    if size > MAX_PLAN_CHARS:
        return [f"{PLAN_TOO_LONG}: it has {size} characters, and at most {MAX_PLAN_CHARS} are allowed"]
    criteria = fields.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        return ["`criteria` lists no criterion: a plan states at least one"]
    problems: list[str] = []
    entries = [e for e in criteria if isinstance(e, Mapping)]
    files = [e for e in fields.get("expected_files") or [] if isinstance(e, Mapping)]
    filed_norm = {_norm(item) for item in filed or ()}
    own = {normal_path(path) for path in new_files} if new_files is not None else None
    accepted = fields.get("accept")
    if isinstance(accepted, list) and touched is not None:
        changed = {normal_path(path) for path in touched}
        for path in accepted:
            if normal_path(str(path)) not in changed:
                problems.append(
                    f"`accept` names {str(path)[:80]!r}, which is not a frozen file the developer changed "
                    f"({', '.join(sorted(changed)) or 'none'})"
                )
    for entry in entries:
        text = str(entry.get("criterion") or "").strip()
        if "\n" in text or "\r" in text:
            problems.append(f"criterion {text.splitlines()[0][:60]!r} has a line break: a criterion is one line")
        if filed and entry.get("added") is not True and _norm(text) not in filed_norm:
            problems.append(
                f"criterion {text[:80]!r} is marked not added but is not one the task lists: "
                "keep a filed criterion exactly as written, or mark a new one `added`"
            )
        if own is not None and entry.get("check") == "test":
            named = named_test_file(str(entry.get("how") or ""))
            if named not in own:
                problems.append(
                    f"the check for {text[:60]!r} names {named!r}, which your commits did not add: "
                    "write each check in a new test file of your own, or name one your earlier commits wrote"
                )
    seen: set[str] = set()
    for entry in files:
        path = str(entry.get("path") or "").strip()
        if path.startswith(("/", "~")) or ".." in path.replace("\\", "/").split("/"):
            problems.append(f"`expected_files` path {path!r} must be relative to the repository")
        elif "\\" in path:
            problems.append(f"`expected_files` path {path!r} must use `/`, not a backslash")
        if normal_path(path) in seen:
            problems.append(f"`expected_files` names {path!r} twice")
        seen.add(normal_path(path))
    return problems


def _planner_ranges(runs: Sequence[Run], run: Run | None) -> list[tuple[str | None, str]]:
    """The commits each earlier planner step left: the branch head before it, and when it ended.

    The head before a step is where the step ran before it ended (any role's),
    so a developer's commits between two planner steps are not a planner's.
    """

    if run is None:
        return []
    ranges: list[tuple[str | None, str]] = []
    previous: str | None = None
    for other in runs:
        if other.id == run.id or not other.commit_sha:
            continue
        if other.role_id == run.role_id:
            ranges.append((previous, other.commit_sha))
        previous = other.commit_sha
    return ranges


def work_beside_planners(
    repo_path: str, runs: Sequence[Run], run: Run, *, head: str, default_branch: str
) -> bool:
    """Whether the branch holds a change at ``head`` that no planner's step made: somebody's work.

    ``run`` is the planner's step and ``head`` where it began. What the
    branch took from the default branch is not the task's. True when git
    cannot say: nothing is then shown of a branch before the work.
    """

    def changed(before: str | None, after: str) -> set[str]:
        changes = own_commit_changes(repo_path, before=before, after=after, default_branch=default_branch)
        return {path for change in changes for path in (change.old_path, change.path) if path}

    try:
        others = changed(None, head)
        for before, after in _planner_ranges(runs, run) if others else []:
            others -= changed(before, after) if before != after else set()
    except GitError:
        return True
    return bool(others)


#: The words a refusal for undecided frozen files starts with, for the person reading the block.
UNDECIDED_WORDS = "your step neither restored, rewrote nor accepted"


def undecided_touches(
    repo_path: str,
    task: Task,
    fields: Mapping[str, Any],
    changes: Sequence[Any],
    default_branch: str,
) -> list[str]:
    """The touched frozen files a planner judging them left undecided, sorted.

    A planner sent a change to its frozen files decides each: it restores
    the file (it is as frozen again), rewrites it (its own commits in this
    step change it, and freeze the new version) or accepts it (``accept``,
    ``./a`` naming ``a``). A file it does none of would only send the task
    round again (sprint 70 final review). Raises ``GitError`` when git cannot
    say.
    """

    before_step = {normal_path(touch.path): touch.path for touch in task.frozen.touched}
    if not before_step:
        return []
    accepted = {normal_path(str(path)) for path in fields.get("accept") or [] if isinstance(path, str)}
    rewritten = {
        normal_path(path)
        for change in changes
        for path in (change.old_path, change.path)
        if path
    }
    still = {normal_path(path) for path in judge_touched(repo_path, task, default_branch)}
    return sorted(
        path
        for key, path in before_step.items()
        if key in still and key not in accepted and key not in rewritten
    )


def undecided_words(paths: Sequence[str]) -> str:
    """The refusal for undecided frozen files: which, and what the planner, or a person, can do."""

    many = len(paths) != 1
    return (
        f"the developer changed the frozen file{'s' if many else ''} "
        f"{', '.join(repr(path) for path in paths)}, and {UNDECIDED_WORDS} "
        f"{'them' if many else 'it'}: restore each to its frozen version, rewrite it in a commit "
        "of your own, or name it in `accept`. A person can accept the change "
        "(`foreman task accept-frozen`) or restore the file on the branch, then unblock: "
        "the workflow then starts over at its first step"
    )


def _default_refs(repo_path: str, default_branch: str, *heads: str | None) -> list[str]:
    """What the branch had taken from the default branch at each of ``heads``: their merge bases with it.

    Never the default branch's own head: a file it gained that the branch has
    not taken is not shared with the task (FOR-128 S4-4). All the merge bases
    of each head, for a criss-cross history has several.
    """

    refs: dict[str, None] = {}
    for head in heads:
        if head:
            refs.update(dict.fromkeys(merge_bases(repo_path, f"refs/heads/{default_branch}", head)))
    return list(refs)


def _on_default(repo_path: str, refs: Sequence[str], path: str) -> bool:
    return any(tree_entry_at(repo_path, ref, path) is not None for ref in refs)


def plan_problems(
    repo_path: str,
    task: Task,
    fields: Mapping[str, Any],
    *,
    before: str | None,
    after: str | None,
    default_branch: str,
    runs: Sequence[Run] = (),
    run: Run | None = None,
) -> list[str]:
    """What is wrong with a finished plan, given the task and what the planner committed.

    The checks :func:`check_plan` makes with the task's own criteria and the
    planner's own check files: a file the commits of this task's planner steps
    wrote (``run`` is the step, ``runs`` the task's earlier ones, oldest first;
    in however many commits, refused plans included) that the default branch
    did not have, wherever the branch took it in, or one an earlier plan of
    this task froze. What the branch had taken from the default branch is read
    at the head before the step and at its end (every merge base of each with
    the default branch, never the default branch's current head): a file any
    of them has is shared, whether it was there before the task or the step
    merged it in, and a step whose commits modified it is refused, for it is
    not the planner's to change and freezing it would trap the developer.

    A file this task froze is the planner's to rewrite only while the default
    branch has neither added nor changed it since the base its pin was taken
    against. Otherwise the step may leave it as the clean three-way merge of
    the two (as the freeze's rule judges it), accept it, or ask; any other
    content is refused, naming the file, for it would drop the default
    branch's version. When git cannot say what was committed, nothing was
    checked and the plan is refused, with git's error.
    """

    new_files: set[str] | None = None
    problems: list[str] = []
    if after is not None:
        try:
            changes = own_commit_changes(
                repo_path, before=before, after=after, default_branch=default_branch
            ) if after != before else []
            frozen = {normal_path(path): path for path in task.frozen.files}
            default_refs = _default_refs(repo_path, default_branch, before, after)
            new_files = set(task.frozen.files)
            undecided = undecided_touches(repo_path, task, fields, changes, default_branch)
            if undecided:
                problems.append(undecided_words(undecided))
            accepted = {normal_path(str(path)) for path in fields.get("accept") or [] if isinstance(path, str)}
            after_refs = _default_refs(repo_path, default_branch, after)
            verdicts: dict[str, bool] | None = None
            shared: dict[str, None] = {}
            overwritten: dict[str, None] = {}
            for change in changes:
                for path in dict.fromkeys(p for p in (change.old_path, change.path) if p):
                    key = normal_path(path)
                    if key in frozen:
                        if key in accepted or not default_changed_since_pin(
                            repo_path, task, frozen[key], default_branch, after_refs
                        ):
                            continue
                        if verdicts is None:
                            verdicts = {
                                normal_path(v.path): v.committed_ok
                                for v in judge_files(repo_path, task, default_branch, commit=after)
                            }
                        if not verdicts.get(key, False):
                            overwritten[frozen[key]] = None
                    elif _on_default(repo_path, default_refs, path):
                        shared[path] = None
            # What the planner's earlier steps wrote counts as its own: a re-plan
            # after a refusal names the check it already committed.
            for step_before, step_after in _planner_ranges(runs, run):
                step_refs = _default_refs(repo_path, default_branch, step_before, step_after)
                for change in own_commit_changes(
                    repo_path, before=step_before, after=step_after, default_branch=default_branch
                ) if step_after != step_before else []:
                    if change.status != "deleted" and change.path and not _on_default(
                        repo_path, step_refs, change.path
                    ):
                        new_files.add(change.path)
            for change in changes:
                if change.status != "deleted" and change.path and not _on_default(
                    repo_path, default_refs, change.path
                ):
                    new_files.add(change.path)
            for path in shared:
                problems.append(
                    f"your commits modified {path!r}, a file that existed before this task on the default "
                    "branch, or that the branch took from it: a shared file is not yours to change; "
                    "write each check in a new test file of your own"
                )
            for path in overwritten:
                problems.append(
                    f"your commits changed the frozen file {path!r}, which the default branch has added "
                    "or changed since it was frozen: leave it as the clean merge of your version and the "
                    "default branch's, name it in `accept`, or ask; any other content would drop the "
                    "default branch's version"
                )
        except GitError as exc:
            # An error means nothing was checked: the plan is refused (nothing
            # applied or frozen, the task blocked with this), and the check
            # runs again before a plan can be used.
            new_files = None
            problems.append(f"git could not check the files your commits changed ({exc}); the plan is not used until it can")
    return [
        *problems,
        *check_plan(
            fields,
            filed=criteria_items(task.acceptance_criteria),
            new_files=new_files,
            touched=[touch.path for touch in task.frozen.touched],
        ),
    ]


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
        bulleted = any(has_item_start(line) for line in kept.splitlines() if line.strip())
        task.acceptance_criteria = kept + "".join(
            f"\n{'- ' if bulleted else ''}{text}" for text in added
        )
    return replace(summary, added=tuple(added))


def plan_fields(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The fields of a stored plan record, or None when it is not one."""

    if not record or record.get("kind") != PLAN_KIND or not isinstance(record.get("fields"), dict):
        return None
    return record["fields"]


def plan_decision(fields: Mapping[str, Any] | None) -> str:
    """What the planner decided about a change to a frozen file, for the developer; empty when nothing."""

    text = _whole((fields or {}).get("decision"))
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


def _whole(text: Any) -> str:
    """A field's text as the planner wrote it, without the space around it."""

    return str(text or "").strip()


def _in_item(text: Any, indent: str) -> str:
    """:func:`_whole` inside a list item: the lines after the first are indented, so they stay in it."""

    return _whole(text).replace("\n", f"\n{indent}")


def _shortened_whys(whys: Sequence[str], room: int) -> list[str]:
    """The explanations made to share ``room`` characters: the longest are shortened, and each says so.

    Each keeps ``MIN_WHY_CHARS`` whatever the room.
    """

    limit: int | None = None
    left = room
    for place, length in enumerate(sorted(len(why) for why in whys)):
        share = left // (len(whys) - place)
        if length > share:
            limit = max(share, MIN_WHY_CHARS)
            break
        left -= length
    if limit is None:
        return list(whys)
    return [
        why if len(why) <= limit else why[: limit - len(_SHORTENED)].rstrip() + _SHORTENED for why in whys
    ]


def plan_text(
    fields: Mapping[str, Any] | None, frozen_files: Sequence[str] = (), *, reader: str = "developer"
) -> str:
    """The plan as the developer and the reviewer are given it: checks and expected files.

    The planner's own summary and reasoning are left out: another mind's
    reasoning is never an input (ADR-0040 principle 3). ``frozen_files`` are
    the checks the plan froze, and come first. Every criterion, how it is
    checked, every frozen file and every expected path is there and whole,
    however long the plan: over ``MAX_PLAN_TEXT_CHARS`` only the explanations
    (``why``) are shortened, and a shortened one says so. The developer
    (``reader``) is told to make the checks pass and not to edit them, and that
    a wrong check is a question for a person; the reviewer is told only which
    files are frozen.
    """

    if not fields:
        return ""
    head = ["### The plan (written by the planner before the developer started)"]
    if frozen_files:
        if reader == "developer":
            head.append(
                "#### Frozen files\n"
                "The planner's checks are frozen. Do not edit these files: make them pass by changing "
                "the code. If a check is wrong, ask a person (finish with the `ask` outcome): a change "
                "to a frozen file goes back to the planner, and the merge refuses it until the planner "
                "or a person accepts it.\n"
                + "\n".join(f"- `{path}`" for path in frozen_files)
            )
        else:
            head.append(
                "#### Frozen files\nThe planner's checks, frozen when the plan was made:\n"
                + "\n".join(f"- `{path}`" for path in frozen_files)
            )
    parts = ["#### Criteria and how each is checked"]
    for number, entry in enumerate(fields.get("criteria") or [], start=1):
        if not isinstance(entry, Mapping):
            continue
        kind = _CHECK_WORDS.get(str(entry.get("check")), str(entry.get("check") or ""))
        parts.append(
            f"{number}. {_in_item(entry.get('criterion'), '   ')}\n"
            f"   - Checked by: {kind}: {_in_item(entry.get('how'), '     ')}"
        )
    parts.append("#### Expected files, and why each will change")
    files = [e for e in fields.get("expected_files") or [] if isinstance(e, Mapping)]

    def text(whys: Sequence[str]) -> str:
        listed = "\n".join(f"- `{_whole(e.get('path'))}`: {why}" for e, why in zip(files, whys))
        return "\n\n".join([*head, *parts, listed or "None named."])

    # An explanation is prose: on one line, whatever its layout.
    whys = [" ".join(str(e.get("why") or "").split()) for e in files]
    without = len(text([""] * len(files)))
    return text(_shortened_whys(whys, MAX_PLAN_TEXT_CHARS - without))


def _planner_written(runs: Sequence[Run], events: Sequence[Event]) -> set[str]:
    """The criteria (as normalised text) the planner wrote, whichever plan is the latest.

    The criteria the first applied plan set when the task had none, and every
    criterion any applied plan added: a later plan that merely keeps them does
    not make them the filer's.
    """

    applied = [e for e in events if e.event_type == PLAN_EVENT and e.payload.get("plan_run_id")]
    by_run = {run.id: run for run in runs}
    written: set[str] = set()
    for event in applied:
        written.update(_norm(str(text)) for text in event.payload.get("added") or [])
    for event in applied:
        if event.payload.get("set_criteria") is True:
            fields = plan_fields(by_run[event.payload["plan_run_id"]].record) if event.payload["plan_run_id"] in by_run else None
            written.update(_norm(str(e.get("criterion") or "")) for e in (fields or {}).get("criteria") or [] if isinstance(e, Mapping))
            break
    return written


def plan_payload(runs: Sequence[Run], events: Sequence[Event]) -> dict[str, Any] | None:
    """The applied plan for the task page: criteria with their checks, and expected files.

    Each criterion says who wrote it: ``filed`` (the task listed it) or
    ``planner`` (the task had none and took the plan's, or the plan added it).
    """

    found = latest_plan(runs, events)
    if found is None:
        return None
    run, fields = found
    written = _planner_written(runs, events)
    return {
        "run_id": run.id,
        "step": run.workflow_step,
        "completed_at": run.completed_at,
        "summary": _whole(fields.get("summary")),
        "criteria": [
            {
                "criterion": _whole(e.get("criterion")),
                "check": e.get("check"),
                "how": _whole(e.get("how")),
                "added": e.get("added") is True,
                "origin": "planner" if e.get("added") is True or _norm(str(e.get("criterion") or "")) in written else "filed",
            }
            for e in fields.get("criteria") or []
            if isinstance(e, Mapping)
        ],
        "expected_files": [
            {"path": _whole(e.get("path")), "why": _whole(e.get("why"))}
            for e in fields.get("expected_files") or []
            if isinstance(e, Mapping)
        ],
    }


def expected_paths(fields: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The paths a plan expects to change, each as :func:`normal_path` gives it, in its order."""

    paths: dict[str, None] = {}
    for entry in (fields or {}).get("expected_files") or []:
        if isinstance(entry, Mapping):
            path = normal_path(str(entry.get("path") or ""))
            if path:
                paths[path] = None
    return tuple(paths)


def _covers(prefix: str, path: str) -> bool:
    """Whether ``prefix`` is ``path`` or a directory above it (``.`` is the whole repository)."""

    return prefix == path or prefix == "." or path.startswith(prefix.rstrip("/") + "/")


def shared_paths(first: Sequence[str], second: Sequence[str]) -> tuple[str, ...]:
    """Where two plans' expected files meet (ADR-0051, proposal section 2), sorted.

    Two lists meet on a path both name, or on a path in one that is a
    directory prefix of a path in the other (``docs/guide`` and
    ``docs/guide/a.md``); the shorter of the two is named. Empty when they
    do not meet, or when either is empty.
    """

    met: set[str] = set()
    one = [normal_path(path) for path in first if normal_path(path)]
    other = [normal_path(path) for path in second if normal_path(path)]
    for a in one:
        for b in other:
            if _covers(a, b):
                met.add(a)
            elif _covers(b, a):
                met.add(b)
    return tuple(sorted(met))

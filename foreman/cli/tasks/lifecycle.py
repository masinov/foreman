"""``foreman task accept``, ``block``, ``unblock``, ``done``, ``reopen`` and ``cancel``.
"""

from __future__ import annotations

import argparse
import sys

from ...definitions.question import answer_words
from ...domain.models import Task
from ...mutations import MutationError
from ...mutations.authority import NotAllowed
from ...services.errors import InvalidRequestError, NotFoundError
from ...services.notes import resolve_about
from ...repo.frozen import branch_head, judge_touched
from ...repo.git import GitError
from ...store import ForemanStore, redacted_address
from ..common import (
    format_step_visits,
    cli_mutations,
    person_named,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    resolve_task_or_print,
)
from ..remote import api_call_or_print, quote_segment, resolve_api_client


def handle_task_block(args: argparse.Namespace) -> int:
    """Handle ``foreman task block``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/block", {"reason": args.reason}
            )
        )
        if task is None:
            return 1
        print_lines(
            "Blocked task",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            f"Status: {task['status']}",
            f"Reason: {task.get('blocked_reason')}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            cli_mutations(store).block_task(task, args.reason)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Blocked task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Status: {task.status}",
        f"Reason: {task.blocked_reason}",
    )
    return 0


def handle_task_scope(args: argparse.Namespace) -> int:
    """Handle ``foreman task scope``."""

    client = resolve_api_client(args)
    if client is not None:
        changed = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/block-scope", {"scope": args.scope}
            )
        )
        if changed is None:
            return 1
        block = changed.get("block") or {}
        print_lines(
            "Block scope changed",
            f"Server: {client.server}",
            f"Task: {changed['id']} | {changed['title']}",
            f"Block: {block.get('kind') or 'unrecorded'}",
            f"Scope: {args.scope} (set by {block.get('scope_set_by') or '?'} at "
            f"{block.get('scope_set_at') or '?'})",
            (
                "Nothing new starts in the project until this block ends."
                if args.scope == "project"
                else "Only the tasks that depend on it or conflict with it wait for it."
            ),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            changed = cli_mutations(store).set_block_scope(task, args.scope)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    block = changed.block
    print_lines(
        "Block scope changed",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {changed.id} | {changed.title}",
        f"Block: {block.kind if block else 'unrecorded'}",
        f"Scope: {args.scope} (set by {block.scope_set_by if block else '?'} at "
        f"{block.scope_set_at if block else '?'})",
        (
            "Nothing new starts in the project until this block ends."
            if args.scope == "project"
            else "Only the tasks that depend on it or conflict with it wait for it."
        ),
    )
    return 0


def handle_task_unblock(args: argparse.Namespace) -> int:
    """Handle ``foreman task unblock``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/unblock",
                {"reset_visits": bool(getattr(args, "reset_visits", False))},
            )
        )
        if task is None:
            return 1
        visits = task.get("step_visit_counts") or {}
        print_lines(
            "Unblocked task",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            f"Status: {task['status']}",
            f"Resumes at: {task.get('workflow_current_step') or 'the first step of the workflow'}",
            (
                "Step visits reset: yes"
                if not visits
                else f"Step visits kept: {format_step_visits(visits)}"
            ),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            cli_mutations(store).unblock_task(
                task, reset_visits=getattr(args, "reset_visits", False)
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Unblocked task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Status: {task.status}",
        # Where the workflow carries on: the step the task was blocked at, or
        # its first step when the block started it over.
        f"Resumes at: {task.workflow_current_step or 'the first step of the workflow'}",
        (
            "Step visits reset: yes"
            if not task.step_visit_counts
            else f"Step visits kept: {format_step_visits(task.step_visit_counts)}"
        ),
    )
    return 0


def handle_task_accept_frozen(args: argparse.Namespace) -> int:
    """Handle ``foreman task accept-frozen``: accept a change to frozen files."""

    client = resolve_api_client(args)
    if client is not None:
        tid = quote_segment(args.task_id)
        if not args.head:
            info = api_call_or_print(lambda: client.get(f"/tasks/{tid}/frozen"))
            if info is None:
                return 1
            touched = info.get("touched") or []
            if not touched:
                print(f"Task {info['task_id']} has no touched frozen files to accept.", file=sys.stderr)
                return 1
            head = info.get("head") or ""
            frozen_commit = str(info.get("frozen_commit") or "")[:7]
            print_lines(
                f"Touched frozen files of {info['task_id']} | {info['title']}",
                f"Branch: {info.get('branch_name')} at {head}",
                *(f"  {path}" for path in touched),
                f"Look at the changes (git diff {frozen_commit} {head[:7]} -- <file>), "
                "then accept exactly this with: "
                f"foreman task accept-frozen {info.get('task_key') or info['task_id']} --head {head}",
            )
            return 1
        accepted = api_call_or_print(
            lambda: client.post(
                f"/tasks/{tid}/accept-frozen",
                {"paths": list(args.path or ()), "expected_head": args.head},
            )
        )
        if accepted is None:
            return 1
        frozen = accepted.get("frozen") or {}
        still = [t.get("path") for t in frozen.get("touched") or [] if isinstance(t, dict)]
        print_lines(
            "Accepted the change to frozen files",
            f"Server: {client.server}",
            f"Task: {accepted['id']} | {accepted['title']}",
            f"Frozen at: {str(frozen.get('commit') or '')[:7]}",
            "Still touched: " + ", ".join(still) if still else "Still touched: none",
            f"Status: {accepted['status']} (unblock a blocked task to run it again)",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        if not args.head:
            return _show_touched_frozen(store, task)
        try:
            accepted = cli_mutations(store).accept_frozen(
                task, paths=args.path or None, expected_head=args.head
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Accepted the change to frozen files",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {accepted.id} | {accepted.title}",
        f"Frozen at: {accepted.frozen.commit[:7]}",
        (
            "Still touched: " + ", ".join(touch.path for touch in accepted.frozen.touched)
            if accepted.frozen.touched
            else "Still touched: none"
        ),
        f"Status: {accepted.status} (unblock a blocked task to run it again)",
    )
    return 0


def _show_touched_frozen(store: ForemanStore, task: Task) -> int:
    """Show what accepting would accept, and the head to name: a person accepts what they have seen."""

    fresh = store.get_task(task.id) or task
    project = store.get_project(fresh.project_id)
    head = ""
    touched: list[str] = []
    if fresh.frozen and project is not None and fresh.branch_name:
        try:
            head = branch_head(project.repo_path, fresh.branch_name) or ""
            touched = judge_touched(project.repo_path, fresh, project.default_branch)
        except GitError as exc:
            print(f"Git could not say what is touched: {exc}", file=sys.stderr)
            return 1
    if not touched:
        print(f"Task {fresh.id} has no touched frozen files to accept.", file=sys.stderr)
        return 1
    print_lines(
        f"Touched frozen files of {fresh.id} | {fresh.title}",
        f"Branch: {fresh.branch_name} at {head}",
        *(f"  {path}" for path in touched),
        f"Look at the changes (git diff {fresh.frozen.commit[:7]} {head[:7]} -- <file>), "
        "then accept exactly this with: "
        f"foreman task accept-frozen {fresh.task_key or fresh.id} --head {head}",
    )
    return 1


def handle_task_answer(args: argparse.Namespace) -> int:
    """Handle ``foreman task answer``: answer the question an agent asked."""

    note_for = [
        piece
        for value in (getattr(args, "note_for", None) or [])
        for piece in (p.strip() for p in value.split(","))
        if piece
    ]
    keep_note = getattr(args, "keep_note", None)
    note_text = getattr(args, "note_text", None)
    note_until = getattr(args, "until", None)
    note_for_all = bool(getattr(args, "note_for_all", False))
    if keep_note is None and (note_text is not None or note_until is not None or note_for or note_for_all):
        print(
            "Options --note-text, --until, --for and --all require --keep-note <about>.",
            file=sys.stderr,
        )
        return 1

    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/answer",
                {
                    "option": args.option,
                    "text": args.text,
                    "keep_note": keep_note,
                    "note_text": note_text,
                    "note_until": note_until,
                    "note_for": note_for,
                    "note_for_all": note_for_all,
                },
            )
        )
        if result is None:
            return 1
        answer = result.get("answer") or {}
        extra = []
        note = result.get("note")
        if isinstance(note, dict):
            extra.append(f"Kept as note: {note.get('note_key')} | {note.get('text')}")
        print_lines(
            "Answered task",
            f"Server: {client.server}",
            f"Task: {result['task_id']} | {result.get('task_title') or ''}",
            f"Answer: {answer_words(answer)}",
            f"Answered by: {answer.get('answered_by')} at {answer.get('answered_at')}",
            *extra,
            f"Step: {result.get('step')} runs again with the answer"
            + ("" if result.get("engine_resident") else " when a worker runs (`foreman serve`)"),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            keep_note_about: tuple[str, str | None] | None = None
            if keep_note is not None:
                project = resolve_project_or_print(store, task.project_id)
                if project is None:
                    return 1
                keep_note_about = resolve_about(store, project, keep_note)
            result = cli_mutations(store).answer_question(
                task,
                option=args.option,
                text=args.text,
                keep_note_about=keep_note_about,
                note_text=note_text,
                note_until=note_until,
                note_for=note_for,
                note_for_all=note_for_all,
            )
        except (InvalidRequestError, NotFoundError, MutationError, NotAllowed) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        engine_resident = store.get_engine_lock(result.task.project_id) is not None
        db_path = store.db_path

    extra = []
    if result.note is not None:
        extra.append(f"Kept as note: {result.note.note_key} | {result.note.text}")
    print_lines(
        "Answered task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Answer: {answer_words(result.answer)}",
        f"Answered by: {result.answer['answered_by']} at {result.answer['answered_at']}",
        *extra,
        f"Step: {result.step} runs again with the answer"
        + ("" if engine_resident else " when a worker runs (`foreman serve`)"),
    )
    return 0


def handle_task_accept(args: argparse.Namespace) -> int:
    """Handle ``foreman task accept``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(f"/tasks/{quote_segment(args.task_id)}/accept", {})
        )
        if task is None:
            return 1
        print_lines(
            "Accepted task",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            f"Status: {task['status']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            cli_mutations(store).accept_task(task)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Accepted task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Status: {task.status}",
    )
    return 0


def handle_task_done(args: argparse.Namespace) -> int:
    """Handle ``foreman task done``."""

    reason = (args.reason or "").strip()
    if not reason:
        print("Say why the task is done with --reason.", file=sys.stderr)
        return 1

    client = resolve_api_client(args)
    if client is not None:
        merged = (getattr(args, "merged", None) or "").strip() or None
        body: dict[str, object] = {"reason": reason}
        if merged:
            body["merged"] = merged
        task = api_call_or_print(
            lambda: client.post(f"/tasks/{quote_segment(args.task_id)}/complete", body)
        )
        if task is None:
            return 1
        merge = task.get("merge")
        print_lines(
            "Recorded the merge of a task done by hand" if task.get("was_done") else "Marked task done",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            f"Status: {task['status']}",
            *(
                [
                    f"Merged by hand: {merge.get('sha')} into {merge.get('target')} "
                    f"by {merge.get('by')}"
                ]
                if isinstance(merge, dict)
                else []
            ),
            f"Reason: {reason}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        merged = (getattr(args, "merged", None) or "").strip() or None
        was_done = task.status == "done"
        try:
            task = cli_mutations(store).complete_task(task, reason, merged=merged)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        merge = store.latest_task_event(task.id, "engine.merge") if merged else None
        db_path = store.db_path

    print_lines(
        "Recorded the merge of a task done by hand" if was_done else "Marked task done",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Status: {task.status}",
        *(
            [
                f"Merged by hand: {merge.payload.get('sha')} into {merge.payload.get('target')} "
                f"by {merge.payload.get('by')}"
            ]
            if merge is not None
            else []
        ),
        f"Reason: {reason}",
    )
    return 0


def handle_task_correct_merge(args: argparse.Namespace) -> int:
    """Handle ``foreman task correct-merge``."""

    reason, merged = (args.reason or "").strip(), (args.merged or "").strip()
    if not reason:
        print("Say why the recorded merge is corrected with --reason.", file=sys.stderr)
        return 1
    if not merged:
        print("Name the commit the task was merged as with --merged.", file=sys.stderr)
        return 1

    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/correct-merge",
                {"merged": merged, "reason": reason},
            )
        )
        if result is None:
            return 1
        where = f"Server: {client.server}"
        label, title, status = result.get("task_key") or result["id"], result["title"], result["status"]
        correction = result["correction"]
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            task = resolve_task_or_print(store, args.task_id)
            if task is None:
                return 1
            try:
                correction = cli_mutations(store).correct_merge(task, merged, reason).payload
            except MutationError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            where = f"Database: {redacted_address(str(store.db_path))}"
            label, title, status = task.task_key or task.id, task.title, task.status

    print_lines(
        "Corrected the task's recorded merge",
        where,
        f"Task: {label} | {title}",
        f"Status: {status}",
        f"Merge: {correction['sha']} into {correction['target']}",
        f"Earlier record, kept: {correction['earlier'].get('sha') or '(no commit)'}",
        f"By: {correction.get('by') or correction.get('via')}",
        f"Reason: {correction['reason']}",
    )
    return 0


def handle_task_reopen(args: argparse.Namespace) -> int:
    """Handle ``foreman task reopen``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(f"/tasks/{quote_segment(args.task_id)}/reopen", {})
        )
        if task is None:
            return 1
        print_lines(
            "Reopened task",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            f"Status: {task['status']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            cli_mutations(store).reopen_task(task)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Reopened task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Status: {task.status}",
    )
    return 0


def handle_task_responsible(args: argparse.Namespace) -> int:
    """Handle ``foreman task responsible``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.put(
                f"/tasks/{quote_segment(args.task_id)}/responsible",
                {"responsible": None if args.nobody else args.login},
            )
        )
        if task is None:
            return 1
        person = task.get("responsible")
        print_lines(
            "Responsible person set",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            f"Responsible: {person['login'] if isinstance(person, dict) else 'nobody (the owners)'}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        named = None if args.nobody else person_named(store, args.login)
        try:
            changed = cli_mutations(store).set_responsible(task, named)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        person = store.get_person(changed.responsible_id) if changed.responsible_id else None
        db_path = store.db_path

    print_lines(
        "Responsible person set",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Responsible: {person.login if person is not None else 'nobody (the owners)'}",
    )
    return 0


def handle_task_cancel(args: argparse.Namespace) -> int:
    """Handle ``foreman task cancel``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(f"/tasks/{quote_segment(args.task_id)}/cancel", {})
        )
        if task is None:
            return 1
        tid = task.get("id") or task.get("task_id") or args.task_id
        title = task.get("title")
        removed_worktree = task.get("removed_worktree")
        print_lines(
            "Cancelled task",
            f"Server: {client.server}",
            f"Task: {tid}" + (f" | {title}" if title else ""),
            f"Status: {task['status']}",
            *([f"Completed at: {task['completed_at']}"] if task.get("completed_at") else []),
            *([f"Removed worktree: {removed_worktree}"] if removed_worktree else []),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            removal = cli_mutations(store).cancel_task(task)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        removed_worktree = removal.removed_worktree
        if removal.warning is not None:
            print(removal.warning, file=sys.stderr)
        db_path = store.db_path

    print_lines(
        "Cancelled task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"Status: {task.status}",
        f"Completed at: {task.completed_at}",
        *([f"Removed worktree: {removed_worktree}"] if removed_worktree else []),
    )
    return 0


def handle_task_move(args: argparse.Namespace) -> int:
    """Handle ``foreman task move``: a person's move of a task to a step of its workflow."""

    from ...engine.builtins.completion import merge_refusals

    reason = (args.reason or "").strip()
    if not reason:
        print("Say why the task is moved with --reason.", file=sys.stderr)
        return 1

    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/move",
                {
                    "to_step": args.to_step,
                    "reason": reason,
                    "pass_over": list(args.pass_over or ()),
                },
            )
        )
        if result is None:
            return 1
        move = result.get("transition") or {}
        led = move.get("led_to") or {}
        passed = [entry.get("check") for entry in move.get("passed_over") or ()]
        closed = result.get("status") == "done"
        print_lines(
            "Closed the task by hand" if closed else f"Moved the task to {args.to_step}",
            f"Server: {client.server}",
            f"Task: {result.get('task_key') or result['id']} | {result['title']}",
            f"Status: {result['status']}",
            f"From step: {move.get('from_step') or '(none)'}",
            f"Its last outcome had led to: {led.get('step') or '(no step)'}"
            + (f" ({led['outcome']})" if led.get("outcome") else ""),
            f"Passed over: {', '.join(str(name) for name in passed) if passed else '(nothing)'}",
            f"By: {move.get('actor')}",
            f"Reason: {move.get('reason')}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            moved = cli_mutations(store).move_task_to_step(
                task,
                args.to_step,
                reason=reason,
                pass_over=args.pass_over or (),
                merge_refusals=lambda project, judged: merge_refusals(store, project, judged),
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    move = moved.transition
    led = move.led_to or {}
    passed = [entry.get("check") for entry in move.passed_over or ()]
    print_lines(
        "Closed the task by hand" if moved.closed else f"Moved the task to {args.to_step}",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {moved.task.task_key or moved.task.id} | {moved.task.title}",
        f"Status: {moved.task.status}",
        f"From step: {move.from_step or '(none)'}",
        f"Its last outcome had led to: {led.get('step') or '(no step)'}"
        + (f" ({led['outcome']})" if led.get("outcome") else ""),
        f"Passed over: {', '.join(str(name) for name in passed) if passed else '(nothing)'}",
        f"By: {move.actor}",
        f"Reason: {move.reason}",
    )
    return 0

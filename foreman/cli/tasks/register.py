"""``foreman task``: the subcommands and their arguments.
"""

from __future__ import annotations

import argparse

from ...domain.merge_checks import MERGE_CHECKS, check_names_text
from ...domain.models import TASK_TYPES
from ..common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    add_responsible_options,
    set_handler,
)
from .changes import handle_task_add, handle_task_edit, handle_task_override
from .lifecycle import (
    handle_task_accept,
    handle_task_accept_frozen,
    handle_task_answer,
    handle_task_block,
    handle_task_cancel,
    handle_task_correct_merge,
    handle_task_done,
    handle_task_move,
    handle_task_reopen,
    handle_task_responsible,
    handle_task_scope,
    handle_task_unblock,
)
from .reads import handle_task_list, handle_task_show
from .timeline import handle_task_timeline


def register_task(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman task` to the parser."""

    task_parser = subparsers.add_parser(
        "task",
        help="Manage tasks.",
    )
    task_commands = task_parser.add_subparsers(
        dest="task_command",
        metavar="task_command",
        required=True,
    )
    _register_add(task_commands)
    _register_override(task_commands)
    _register_list(task_commands)
    _register_show(task_commands)
    _register_timeline(task_commands)
    _register_block(task_commands)
    _register_unblock(task_commands)
    _register_scope(task_commands)
    _register_accept_frozen(task_commands)
    _register_answer(task_commands)
    _register_accept(task_commands)
    _register_done(task_commands)
    _register_correct_merge(task_commands)
    _register_move(task_commands)
    _register_reopen(task_commands)
    _register_responsible(task_commands)
    _register_edit(task_commands)
    _register_cancel(task_commands)


def _register_add(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task add`."""

    task_add = task_commands.add_parser("add", help="Create a task.")
    task_add.add_argument("project_id", help="Project identifier.")
    task_add.add_argument("--title", required=True, help="Task title.")
    task_add.add_argument("--type", dest="task_type", default="feature", help="Task type.")
    task_add.add_argument("--criteria", required=True, help="Acceptance criteria.")
    task_add.add_argument("--description", help="Task description.")
    task_add.add_argument(
        "--rests-on",
        action="append",
        metavar="PATH[#HEADING]",
        help="A document of the repository the task rests on, optionally with a "
        "heading: `docs/specs/engine-design-v3.md#6.3`. It must exist on the default "
        "branch; Foreman records that branch's commit with it. Repeat for several.",
    )
    task_add.add_argument(
        "--label",
        action="append",
        metavar="NAME",
        help="A label the project names (its `labels` setting) for the task to carry. "
        "Repeat for several.",
    )
    task_add.add_argument(
        "--sprint",
        dest="sprint_id",
        metavar="SPRINT_ID",
        help="Target sprint id. Defaults to the active sprint, else the first planned sprint.",
    )
    task_add.add_argument(
        "--depends-on",
        dest="depends_on",
        metavar="TASK_IDS",
        help="Comma-separated ids or keys (FOR-56) of the tasks this one waits for, of the same project.",
    )
    add_responsible_options(task_add)
    add_db_option(
        task_add,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(task_add, handle_task_add, "task add")


def _register_override(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task override`."""

    task_override = task_commands.add_parser(
        "override",
        help="Set per-task executor model overrides for workflow steps.",
    )
    task_override.add_argument("task_id", help="Task id or key (FOR-56).")
    task_override.add_argument(
        "--step",
        dest="step_models",
        action="append",
        metavar="STEP=MODEL",
        default=[],
        help="Pin a model for one workflow step (repeatable), e.g. --step develop=MiniMax-M2.",
    )
    task_override.add_argument(
        "--ladder-start",
        dest="ladder_start",
        metavar="MODEL",
        help=(
            "Start each step on this one of its role's models (cheapest first); a "
            "role that does not list it starts on its first."
        ),
    )
    task_override.add_argument(
        "--gate",
        dest="gate_policies",
        action="append",
        metavar="POLICY=auto|human",
        default=[],
        help=(
            "Override a gate policy for this task (repeatable), e.g. "
            "--gate merge_approval=human. An empty value removes the override."
        ),
    )
    task_override.add_argument(
        "--triage",
        metavar="auto|human",
        help=(
            "Override the triage policy for this task. An empty value removes "
            "the override."
        ),
    )
    task_override.add_argument(
        "--notification",
        metavar="none|attention|all",
        help=(
            "Override the notification policy for this task. An empty value "
            "removes the override."
        ),
    )
    task_override.add_argument(
        "--clear",
        action="store_true",
        help="Reset all executor overrides for this task to empty.",
    )
    add_db_option(
        task_override,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_override, handle_task_override, "task override")


def _register_list(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task list`."""

    task_list = task_commands.add_parser("list", help="List project tasks.")
    task_list.add_argument("project_id", help="Project identifier.")
    task_list.add_argument("--sprint", metavar="SPRINT_ID", help="Filter to a specific sprint.")
    task_list.add_argument(
        "--rests-on",
        metavar="PATH",
        help="Only the tasks that rest on this document (`path` or `path#heading`), finished ones included.",
    )
    add_db_option(
        task_list,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    add_json_option(task_list)
    set_handler(task_list, handle_task_list, "task list")


def _register_show(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task show`."""

    task_show = task_commands.add_parser("show", help="Show one task with recent runs and events.")
    task_show.add_argument("task_id", help="Task id or key (FOR-56).")
    task_show.add_argument(
        "--runs",
        type=int,
        default=3,
        help="Number of recent runs to include.",
    )
    task_show.add_argument(
        "--events",
        type=int,
        default=8,
        help="Number of recent events to include.",
    )
    add_db_option(
        task_show,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    add_json_option(task_show)
    set_handler(task_show, handle_task_show, "task show")


def _register_timeline(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task timeline`."""

    timeline = task_commands.add_parser(
        "timeline",
        help=(
            "Show a task's visits of its steps, in order: what each was given, what the engine "
            "established beside what was said, and each move with who made it (ADR-0053)."
        ),
    )
    timeline.add_argument("task_id", help="Task id or key (FOR-56).")
    add_db_option(
        timeline,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    add_json_option(timeline)
    set_handler(timeline, handle_task_timeline, "task timeline")


def _register_block(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task block`."""

    task_block = task_commands.add_parser("block", help="Block a task.")
    task_block.add_argument("task_id", help="Task id or key (FOR-56).")
    task_block.add_argument("--reason", required=True, help="Blocking reason.")
    add_db_option(
        task_block,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_block, handle_task_block, "task block")


def _register_unblock(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task unblock`."""

    task_unblock = task_commands.add_parser("unblock", help="Unblock a task.")
    task_unblock.add_argument("task_id", help="Task id or key (FOR-56).")
    task_unblock.add_argument(
        "--reset-visits",
        action="store_true",
        help=(
            "For a task blocked by a step's max_visits cap: start every step's visit "
            "count over. Without it the counts are kept and the capped step runs once "
            "more. Any other block resets the counts either way."
        ),
    )
    add_db_option(
        task_unblock,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_unblock, handle_task_unblock, "task unblock")


def _register_scope(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task scope`."""

    task_scope = task_commands.add_parser(
        "scope",
        help="Set what a blocked task's block holds: the task, or the project's queue.",
        description=(
            "A block of the task's scope (the default) holds the task, the tasks that "
            "depend on it and those whose expected files overlap it; every other task "
            "goes on. A block of the project's scope holds the project's queue: nothing "
            "new starts until it ends. Who changed it, and when, is recorded."
        ),
    )
    task_scope.add_argument("task_id", help="Task id or key (FOR-56).")
    task_scope.add_argument("scope", choices=("task", "project"), help="The block's scope.")
    add_db_option(
        task_scope,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_scope, handle_task_scope, "task scope")


def _register_accept_frozen(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task accept-frozen`."""

    accept = task_commands.add_parser(
        "accept-frozen",
        help="Accept a change to frozen files: their content now is what is frozen.",
        description=(
            "A step froze files (ADR-0041 section 3) and a later step changed them, so the merge "
            "refuses the branch. When the change is right, this makes the files' current content "
            "the frozen one, recorded with who and when. Unblock the task afterwards."
        ),
    )
    accept.add_argument("task_id", help="Task id or key (FOR-56).")
    accept.add_argument(
        "--path",
        action="append",
        help="A touched frozen file to accept (repeat it). Without it, every touched file.",
    )
    accept.add_argument(
        "--head",
        help=(
            "The branch head you looked at (the command prints it with the touched files when "
            "it is not given, and accepts nothing). A branch that moved since is refused."
        ),
    )
    add_db_option(
        accept,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(accept, handle_task_accept_frozen, "task accept-frozen")


def _register_answer(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task answer`."""

    task_answer = task_commands.add_parser(
        "answer",
        help="Answer the question an agent asked, with an option or your own words.",
        description=(
            "Answer the question a task waits on (`foreman task show` prints it, with its "
            "options and the recommendation). The step that asked runs again with the answer."
        ),
    )
    task_answer.add_argument("task_id", help="Task id or key (FOR-56).")
    task_answer.add_argument(
        "--option",
        type=int,
        help="The number, from 1, of the option you choose.",
    )
    task_answer.add_argument(
        "--text",
        help="Your answer in your own words (alone, or with an option).",
    )
    task_answer.add_argument(
        "--keep-note",
        metavar="ABOUT",
        help="Also keep the answer as a note, written by you and kept: "
        "project, worker:<name>, resource:<name> or backend:<name>.",
    )
    task_answer.add_argument(
        "--note-text",
        help="Text for the kept note (requires --keep-note; defaults to the answer).",
    )
    task_answer.add_argument(
        "--until",
        help="Date (2026-12-31) or time the kept note ends (requires --keep-note).",
    )
    task_answer.add_argument(
        "--for",
        dest="note_for",
        action="append",
        default=[],
        metavar="PROJECT",
        help="Another project a shared kept note is kept for, or `all` (requires --keep-note).",
    )
    task_answer.add_argument(
        "--all",
        dest="note_for_all",
        action="store_true",
        help="Keep a shared note for every project (administrator; requires --keep-note).",
    )
    add_db_option(
        task_answer,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_answer, handle_task_answer, "task answer")


def _register_accept(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task accept`."""

    task_accept = task_commands.add_parser(
        "accept",
        help="Accept a filed task. In the backlog it then waits to be planned into a sprint.",
    )
    task_accept.add_argument("task_id", help="Task id or key (FOR-56).")
    add_db_option(
        task_accept,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_accept, handle_task_accept, "task accept")


def _register_done(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task done`."""

    task_done = task_commands.add_parser(
        "done",
        help=(
            "Mark a task done by hand, for work finished outside the engine; with --merged, "
            "record the merge you made by hand as the task's merge."
        ),
    )
    task_done.add_argument("task_id", help="Task id or key (FOR-56).")
    task_done.add_argument("--reason", required=True, help="Why it is done; recorded on the task.")
    task_done.add_argument(
        "--merged",
        metavar="COMMIT",
        help=(
            "The commit you merged the task as, on the default branch. Foreman checks it holds "
            "the task branch's head and records it as the task's merge, by you, with your "
            "approval at the merge gate. Also for a task already marked done by hand."
        ),
    )
    add_db_option(
        task_done,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_done, handle_task_done, "task done")


def _register_correct_merge(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task correct-merge`."""

    correct = task_commands.add_parser(
        "correct-merge",
        help=(
            "Correct which commit is recorded as a merged task's merge, with a reason; the "
            "earlier record is kept and the task is not reopened."
        ),
    )
    correct.add_argument("task_id", help="Task id or key (FOR-56).")
    correct.add_argument(
        "--merged",
        required=True,
        metavar="COMMIT",
        help=(
            "The commit the task was merged as, on the default branch. Foreman checks it as "
            "`foreman task done --merged` does: it holds the task branch's head and is the "
            "commit that brought it in."
        ),
    )
    correct.add_argument(
        "--reason", required=True, help="Why the recorded commit is wrong; recorded with the correction."
    )
    add_db_option(
        correct,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(correct, handle_task_correct_merge, "task correct-merge")


def _register_move(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task move`."""

    task_move = task_commands.add_parser(
        "move",
        help=(
            "Move a task with no step running to a step of its own workflow, with a reason: "
            "a person's override, on record."
        ),
        description=(
            "Move a task with no step running to a step of its own workflow. The move is "
            "recorded as yours (an override, ADR-0053): the reason, where the task's last "
            "outcome had led, and each check of the merge you passed over. Only the task's "
            "responsible person or an owner of the project may move it. A move to the merge "
            "step still meets the merge's checks: each that refuses must be passed over by its "
            "name with --pass-over, at the branch's current commit; a check passed over lets "
            "through what it names below, and nothing more. A move that leaves out the merge "
            "(the merge lies between where the task is and the step you name, read from the "
            "workflow's graph) is recorded as passing over the merge, and the task is not "
            "merged: to the step that ends the workflow it is closed by hand, as `foreman task "
            "done` does; to a step after the merge it runs on and ends saying it was not merged."
        ),
        epilog="The merge's checks, by name, and what passing each over lets through:\n"
        + check_names_text(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    task_move.add_argument("task_id", help="Task id or key (FOR-56).")
    task_move.add_argument(
        "--to", dest="to_step", required=True, metavar="STEP", help="A step of the task's workflow."
    )
    task_move.add_argument(
        "--reason", required=True, help="Why you move it; recorded with the move."
    )
    task_move.add_argument(
        "--pass-over",
        dest="pass_over",
        action="append",
        choices=list(MERGE_CHECKS),
        metavar="CHECK",
        help=(
            "A check of the merge to pass over, by name (repeat for several); only on a move "
            f"to the merge step. One of: {', '.join(MERGE_CHECKS)}."
        ),
    )
    add_db_option(
        task_move,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_move, handle_task_move, "task move")


def _register_reopen(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task reopen`."""

    task_reopen = task_commands.add_parser(
        "reopen",
        help="Return a done or cancelled task to the queue; its workflow starts over.",
    )
    task_reopen.add_argument("task_id", help="Task id or key (FOR-56).")
    add_db_option(
        task_reopen,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_reopen, handle_task_reopen, "task reopen")


def _register_responsible(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task responsible`."""

    responsible = task_commands.add_parser(
        "responsible",
        help="Name the person responsible for a task, or nobody (the project's owners).",
    )
    responsible.add_argument("task_id", help="Task id or key (FOR-56).")
    who = responsible.add_mutually_exclusive_group(required=True)
    who.add_argument("login", nargs="?", help="The person's login.")
    who.add_argument(
        "--nobody", action="store_true", help="Name nobody: it is the project's owners'."
    )
    add_db_option(
        responsible,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(responsible, handle_task_responsible, "task responsible")


def _register_edit(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task edit`."""

    task_edit = task_commands.add_parser(
        "edit",
        help="Change a task's title, type, texts, priority or what it waits for.",
    )
    task_edit.add_argument("task_id", help="Task id or key (FOR-56).")
    task_edit.add_argument("--title", help="New title.")
    task_edit.add_argument(
        "--type", dest="task_type", choices=list(TASK_TYPES), help="New task type."
    )
    task_edit.add_argument(
        "--description", help="New description; an empty text clears it."
    )
    task_edit.add_argument(
        "--description-file",
        metavar="PATH",
        help="Read the new description from a file; `-` reads standard input.",
    )
    task_edit.add_argument(
        "--criteria", help="New acceptance criteria; an empty text clears them."
    )
    task_edit.add_argument(
        "--criteria-file",
        metavar="PATH",
        help="Read the new acceptance criteria from a file; `-` reads standard input.",
    )
    task_edit.add_argument(
        "--rests-on",
        action="append",
        metavar="PATH[#HEADING]",
        help="A document of the repository the task rests on, optionally with a "
        "heading: `docs/specs/engine-design-v3.md#6.3`. It must exist on the default "
        "branch; Foreman records that branch's commit with it. Repeat for several; the list replaces"
        " the task's documents (those already named keep their commit).",
    )
    task_edit.add_argument(
        "--no-rests-on",
        action="store_true",
        help="Name no documents: clear the task's list.",
    )
    task_edit.add_argument(
        "--label",
        action="append",
        metavar="NAME",
        help="Give the task a label the project names (its `labels` setting). Repeat for several; "
        "the task keeps the labels it has.",
    )
    task_edit.add_argument(
        "--remove-label",
        action="append",
        metavar="NAME",
        help="Take a label off the task, whether or not the project still names it. Repeat for several.",
    )
    task_edit.add_argument(
        "--workflow",
        metavar="WORKFLOW",
        help="Name the workflow the task is to run through: one the project can use. Only "
        "before its first step starts: then its workflow is chosen, and it keeps it.",
    )
    task_edit.add_argument(
        "--no-workflow",
        action="store_true",
        help="Name no workflow: the project's `workflow_rules`, else its workflow, choose "
        "when the task's first step starts.",
    )
    task_edit.add_argument(
        "--restamp",
        action="append",
        metavar="PATH[#HEADING]",
        help="Mark a document the task rests on as read at the default branch's commit now: "
        "its entry is stamped with that commit, which ends a \"changed since it was named\" "
        "notice. Repeat for several. A heading changed with --rests-on keeps the commit.",
    )
    task_edit.add_argument(
        "--edit",
        choices=["description", "criteria"],
        help="Edit one text in $VISUAL, else $EDITOR, else nano or vi. Needs a "
        "terminal. Closing without a change, or with the text emptied, changes nothing.",
    )
    task_edit.add_argument(
        "--priority",
        type=int,
        help="A higher number goes first, in a sprint and in the backlog; 0 is the default.",
    )
    task_edit.add_argument(
        "--depends-on",
        action="append",
        metavar="TASK",
        help="A task this one waits for, by id or key (FOR-56). Repeat for several; the list replaces "
        "what it waited for. Only before the task starts.",
    )
    task_edit.add_argument(
        "--no-dependencies",
        action="store_true",
        help="Make the task wait for nothing.",
    )
    add_db_option(
        task_edit,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_edit, handle_task_edit, "task edit")


def _register_cancel(task_commands: argparse._SubParsersAction) -> None:
    """`foreman task cancel`."""

    task_cancel = task_commands.add_parser("cancel", help="Cancel a task.")
    task_cancel.add_argument("task_id", help="Task id or key (FOR-56).")
    add_db_option(
        task_cancel,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(task_cancel, handle_task_cancel, "task cancel")

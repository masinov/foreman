"""`foreman note`: a person writes a note, and lists and shows a project's notes (ADR-0053 decision 7)."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..domain.notes import ABOUT_KINDS, NOTE_STATES
from ..mutations import MutationError
from ..mutations.authority import NotAllowed
from ..services.errors import InvalidRequestError, NotFoundError
from ..services.notes import read_note, read_notes, resolve_about, resolve_note
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    cli_mutations,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)


def _split(values: list[str]) -> list[str]:
    return [piece for value in values for piece in (p.strip() for p in value.split(",")) if piece]


def _about_words(note: dict[str, Any]) -> str:
    about = note["about"]
    if about["kind"] == "project":
        return "the project"
    return f"{about['kind']} {about['name'] or about['id']}"


def _summary(note: dict[str, Any]) -> str:
    return (
        f"{note['note_key']} | {note['state_words']} | about {_about_words(note)} | "
        f"{note['written_by']['words']} | {note['text']}"
    )


def _detail_lines(note: dict[str, Any]) -> list[str]:
    lines = [
        f"Note: {note['note_key']} ({note['id']}) | project {note['project_id']}",
        note["text"],
        f"About: {_about_words(note)}",
        f"Written by: {note['written_by']['words']}"
        + (f", task {note['written_by']['task_key']}" if note["written_by"]["task_key"] else ""),
        f"Written at: {note['created_at']}",
        f"State: {note['state_words']}"
        + (" (waiting for a person)" if note["waiting_for_a_person"] else ""),
    ]
    if note["finding"] is not None:
        lines.append(
            f"Until this is fixed: {note['finding']['finding_key']} | {note['finding']['title']}"
        )
    if note["ends_at"]:
        lines.append(f"Ends: {note['ends_at']}")
    if note["kept_by"]:
        lines.append(f"Kept by: {note['kept_by']} at {note['kept_at']}")
    if note["kept_for"]:
        lines.append(f"Kept for: {', '.join(note['kept_for'])}")
    wrong = note["reported_wrong"]
    if wrong is not None:
        lines.append(f"Reported wrong by agent:{wrong['role_id']} (run {wrong['run_id']}) at {wrong['at']}")
        lines.append(f"Why: {wrong['reason']}")
    given = note.get("given_to") or {"count": 0, "last": None}
    count = int(given.get("count") or 0)
    last = given.get("last")
    if count and isinstance(last, dict):
        who = str(last.get("task_key") or last.get("owner_id") or "")
        if last.get("project_id") and last.get("project_id") != note["project_id"]:
            who = f"{who} (project {last['project_id']})" if who else f"project {last['project_id']}"
        bits = [
            bit
            for bit in (
                who,
                f"step {last['step']}" if last.get("step") else "",
                f"visit {last['visit']}" if last.get("visit") is not None else "",
                f"run {last['run_id']}" if last.get("run_id") else "",
                f"at {last['at']}" if last.get("at") else "",
            )
            if bit
        ]
        lines.append(f"Given to: {count} step{'s' if count != 1 else ''} (last: {', '.join(bits)})")
    else:
        lines.append("Given to: 0 steps")
    return lines


def handle_note_add(args: argparse.Namespace) -> int:
    """Handle ``foreman note add``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        try:
            kind, subject = resolve_about(store, project, args.about)
            note = cli_mutations(store).add_note(
                project,
                text=args.text,
                about_kind=kind,
                about_id=subject,
                until=args.until,
                kept_for=_split(args.kept_for),
            )
        except (InvalidRequestError, NotFoundError, MutationError, NotAllowed) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payload = read_note(store, note)
    if args.as_json:
        print_json({"note": payload})
        return 0
    print_lines(f"Wrote {payload['note_key']}, kept from the start.", *_detail_lines(payload))
    return 0


def handle_note_list(args: argparse.Namespace) -> int:
    """Handle ``foreman note list``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        try:
            page = read_notes(store, project, states=_split(args.state), about=_split(args.about))
        except InvalidRequestError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.as_json:
        print_json(page)
        return 0
    lines = [f"Notes: {project.id} | {project.name}"]
    if page["waiting_for_a_person"]:
        lines.append(
            f"Waiting for a person: {page['waiting_for_a_person']} (reported wrong, then reported)."
        )
    if not page["notes"]:
        lines.append("No notes.")
    lines.extend(f"  {_summary(note)}" for note in page["notes"])
    print_lines(*lines)
    return 0


def handle_note_show(args: argparse.Namespace) -> int:
    """Handle ``foreman note show``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            note = resolve_note(store, args.note, project_id=args.project)
        except (NotFoundError, InvalidRequestError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payload = read_note(store, note)
    if args.as_json:
        print_json(payload)
        return 0
    print_lines(*_detail_lines(payload))
    return 0


def register_note(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman note` to the parser."""

    note_parser = subparsers.add_parser(
        "note",
        help="Notes for whoever works next: short \"when ..., do ...\" texts (ADR-0053 decision 7).",
    )
    commands = note_parser.add_subparsers(dest="note_command", metavar="note_command", required=True)
    project_db_help = f"The database containing the project. {DB_OPTION_NOTE}"

    add = commands.add_parser("add", help="Write a note. A person's note is kept from the start.")
    add.add_argument("project_id", help="Project identifier.")
    add.add_argument("--text", required=True, help='The note, short: "When ..., do ...".')
    add.add_argument(
        "--about",
        default="project",
        help="What it is about: project (the default), worker:<name>, resource:<name> or "
        "backend:<name>.",
    )
    add.add_argument("--until", help="The date (2026-12-31) or time it ends.")
    add.add_argument(
        "--for",
        dest="kept_for",
        action="append",
        default=[],
        metavar="PROJECT",
        help="Another project a note about a worker, a resource or a backend is kept for; "
        "repeatable or comma-separated.",
    )
    add_json_option(add)
    add_db_option(add, help_text=project_db_help)
    set_handler(add, handle_note_add, "note add")

    listing = commands.add_parser(
        "list", help="List a project's notes: those waiting for a person first, then the newest."
    )
    listing.add_argument("project_id", help="Project identifier.")
    listing.add_argument(
        "--state",
        action="append",
        default=[],
        metavar="STATE",
        help=f"Only these states ({', '.join(NOTE_STATES)}); repeatable or comma-separated.",
    )
    listing.add_argument(
        "--about",
        action="append",
        default=[],
        metavar="KIND",
        help=f"Only notes about these ({', '.join(ABOUT_KINDS)}); repeatable or comma-separated.",
    )
    add_json_option(listing)
    add_db_option(listing, help_text=project_db_help)
    set_handler(listing, handle_note_list, "note list")

    show = commands.add_parser("show", help="Show a note: what it says, who wrote it, its state.")
    show.add_argument("note", help="Note id or key (FOR-N3).")
    show.add_argument("--project", help="The project a key belongs to, when several projects have it.")
    add_json_option(show)
    add_db_option(show, help_text=f"The database containing the note. {DB_OPTION_NOTE}")
    set_handler(show, handle_note_show, "note show")

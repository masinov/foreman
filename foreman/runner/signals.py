"""Signal parsing helpers for Foreman runners."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..domain.findings import FIELD_LIMITS, SEVERITIES, has_visible, too_long
from ..domain.text import clean_incoming, without_lone_surrogates
from .base import AgentEvent

SIGNAL_PREFIX = "FOREMAN_SIGNAL:"
_SIGNAL_TYPES = {
    "task_created": "signal.task_created",
    "progress": "signal.progress",
    "blocker": "signal.blocker",
    "finding": "signal.finding",
}

# Canonical signal type names.
SIGNAL_TASK_CREATED = "signal.task_created"
SIGNAL_PROGRESS = "signal.progress"
SIGNAL_BLOCKER = "signal.blocker"
SIGNAL_FINDING = "signal.finding"
SIGNAL_INVALID = "signal.invalid"
SIGNAL_UNKNOWN = "signal.unknown"


def extract_signal_events(
    text: str,
    *,
    timestamp: str | None = None,
) -> tuple[str, tuple[AgentEvent, ...]]:
    """Split structured signal lines from plain assistant text.

    Invalid JSON or unknown signal types are emitted as ``signal.invalid``
    or ``signal.unknown`` so they are never silently dropped. Nothing a
    signal holds makes this raise: a signal that cannot be read or checked
    is ``signal.invalid``, with a reason and what is kept of it both cut to a
    limit, and only a signal's own fields are kept.
    """

    if not text:
        return "", ()

    cleaned_lines: list[str] = []
    events: list[AgentEvent] = []
    lines = text.splitlines()
    in_fence = False
    index = 0

    while index < len(lines):
        raw_line = lines[index]
        stripped = raw_line.strip()
        if stripped.startswith(("```", "~~~")):
            # Signals quoted inside a code fence are documentation, not intent.
            in_fence = not in_fence
            cleaned_lines.append(raw_line)
            index += 1
            continue
        if in_fence or stripped.startswith(">") or not stripped.startswith(SIGNAL_PREFIX):
            cleaned_lines.append(raw_line)
            index += 1
            continue

        payload_text = stripped[len(SIGNAL_PREFIX):].strip()
        consumed = 1
        # Pretty-printed JSON: keep consuming lines while braces are open.
        while _brace_depth(payload_text) > 0 and consumed < _MAX_SIGNAL_LINES:
            next_index = index + consumed
            if next_index >= len(lines):
                break
            payload_text += "\n" + lines[next_index].strip()
            consumed += 1

        events.append(_parse_signal_payload(payload_text, timestamp=timestamp))
        index += consumed

    cleaned_text = "\n".join(cleaned_lines).strip()
    return cleaned_text, tuple(events)


_MAX_SIGNAL_LINES = 40


def _brace_depth(text: str) -> int:
    """Return the net depth of unclosed braces, ignoring quoted strings."""

    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
    return depth


#: The longest a finding's text fields may be together, each at its limit.
_FINDING_TEXT_CHARACTERS = sum(
    FIELD_LIMITS[name] for name in ("title", "path", "detail", "evidence")
) + 100
#: The longest a signal's raw line may be, in characters: a loose bound of six
#: times what a finding's fields may hold, since JSON may write one character
#: as six (``\\u4e2d``). It only keeps a huge number or very deep nesting from
#: being read at all; the size of each field is checked after it is decoded.
MAX_SIGNAL_CHARACTERS = 6 * _FINDING_TEXT_CHARACTERS
#: The longest a recorded reason, and what is kept of a signal that could not
#: be read, may be (ADR-0045 section 2, rule 2 of FOR-143).
MAX_REASON_CHARACTERS = 500
MAX_KEPT_CHARACTERS = 1_000

#: The task types ``task_created`` may name.
_TASK_TYPES = ("feature", "fix", "refactor", "docs", "spike", "chore")


@dataclass(frozen=True, slots=True)
class _Field:
    """One field of a signal: whether it is required, and its longest text."""

    required: bool
    limit: int
    #: True: a text past ``limit`` makes the signal invalid (a finding's
    #: fields). False: it is cut, with a note, and the signal is read.
    hard: bool = False
    #: True: a list of texts is accepted and joined into lines.
    lines: bool = False


#: Each signal's fields; nothing else of a signal is stored. Every field is
#: text. Only a finding's fields have hard limits: a long ``message``,
#: ``description`` or ``criteria`` is cut with a note, so a signal that worked
#: before still works.
SIGNAL_FIELDS: dict[str, dict[str, _Field]] = {
    SIGNAL_TASK_CREATED: {
        "title": _Field(True, FIELD_LIMITS["title"]),
        "task_type": _Field(False, 50),
        "description": _Field(True, FIELD_LIMITS["detail"]),
        "criteria": _Field(True, FIELD_LIMITS["detail"], lines=True),
    },
    SIGNAL_PROGRESS: {"message": _Field(True, FIELD_LIMITS["detail"])},
    SIGNAL_BLOCKER: {"message": _Field(True, FIELD_LIMITS["detail"])},
    SIGNAL_FINDING: {
        "title": _Field(True, FIELD_LIMITS["title"], hard=True),
        "severity": _Field(True, 50, hard=True),
        "detail": _Field(True, FIELD_LIMITS["detail"], hard=True),
        "evidence": _Field(True, FIELD_LIMITS["evidence"], hard=True),
        "path": _Field(False, FIELD_LIMITS["path"], hard=True),
    },
}


def _cut(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, ending with ``…`` when it was cut."""

    return text if len(text) <= limit else text[: limit - 1] + "…"


def _cut_with_note(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, ending with a note that it was cut."""

    if len(text) <= limit:
        return text
    note = f" [cut at {limit} characters]"
    return text[: limit - len(note)].rstrip() + note


def _parse_signal_payload(
    payload_text: str,
    *,
    timestamp: str | None,
) -> AgentEvent:
    """One signal's event: the signal, or ``signal.invalid`` / ``signal.unknown``.

    Never raises: any error in reading or checking a signal (a number with
    too many digits, very deep nesting, a field of an unexpected type) makes
    it ``signal.invalid``, and the step carries on.
    """

    try:
        return _read_signal(payload_text, timestamp=timestamp)
    except Exception as exc:  # noqa: BLE001 - a bad signal never fails a step
        return _invalid_event(
            payload_text, timestamp, f"could not be read ({type(exc).__name__})"
        )


def _read_signal(payload_text: str, *, timestamp: str | None) -> AgentEvent:
    if len(payload_text) > MAX_SIGNAL_CHARACTERS:
        return _invalid_event(
            payload_text,
            timestamp,
            f"the signal is {len(payload_text)} characters long; the limit is "
            f"{MAX_SIGNAL_CHARACTERS}",
        )
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return _invalid_event(payload_text, timestamp, "invalid JSON")
    except (ValueError, RecursionError) as exc:
        # A number with too many digits, or nesting too deep to read.
        return _invalid_event(
            payload_text, timestamp, f"could not be read ({type(exc).__name__})"
        )
    if not isinstance(payload, dict):
        return _invalid_event(payload_text, timestamp, "a signal is a JSON object")
    raw_type = payload.get("type")
    if not isinstance(raw_type, str):
        return _invalid_event(payload_text, timestamp, "a signal's 'type' must be text")
    # Half of a surrogate pair cannot be stored; it is replaced as it comes in.
    signal_name = without_lone_surrogates(raw_type)
    signal_type = _SIGNAL_TYPES.get(signal_name)
    if signal_type is None:
        return _event(
            SIGNAL_UNKNOWN,
            {"type": _cut(signal_name, 100), "reason": "unknown signal type"},
            timestamp,
        )
    fields = SIGNAL_FIELDS[signal_type]
    kept: dict[str, Any] = {}
    for name, field in fields.items():
        value = payload.get(name)
        if value is None:
            continue
        if field.lines and isinstance(value, list) and all(isinstance(item, str) for item in value):
            value = "\n".join(value)
        if not isinstance(value, str):
            return _rejected(signal_type, f"{signal_name}'s {name!r} must be text", timestamp)
        if len(value) > field.limit:
            if field.hard:
                return _rejected(
                    signal_type,
                    f"{signal_name}'s {name!r} is {len(value)} characters long; "
                    f"the limit is {field.limit}",
                    timestamp,
                )
            value = _cut_with_note(value, field.limit)
        kept[name] = clean_incoming(value)
    error = _VALIDATORS[signal_type](kept)
    if error:
        return _rejected(signal_type, error, timestamp)
    return _event(signal_type, kept, timestamp)


def _event(event_type: str, payload: dict[str, Any], timestamp: str | None) -> AgentEvent:
    if timestamp is None:
        return AgentEvent(event_type, payload=payload)
    return AgentEvent(event_type, payload=payload, timestamp=timestamp)


def _invalid_event(raw: str, timestamp: str | None, reason: str) -> AgentEvent:
    payload = {
        "raw": _cut(without_lone_surrogates(raw), MAX_KEPT_CHARACTERS),
        "reason": _cut(reason, MAX_REASON_CHARACTERS),
    }
    return _event(SIGNAL_INVALID, payload, timestamp)


def _rejected(signal_type: str, reason: str, timestamp: str | None) -> AgentEvent:
    """``signal.invalid`` for a signal whose fields are wrong, naming what is wrong."""

    invalid = {
        "signal": signal_type.removeprefix("signal."),
        "reason": _cut(reason, MAX_REASON_CHARACTERS),
    }
    return _event(SIGNAL_INVALID, invalid, timestamp)


# Each validator is given only the signal's own fields, each already text
# within its limit (``SIGNAL_FIELDS``), and returns why the signal is
# invalid, or None.


def validate_task_created_payload(payload: dict[str, Any]) -> str | None:
    """Required: title, description, criteria. Optional: task_type, one of ``_TASK_TYPES``."""

    for name in ("title", "description", "criteria"):
        if not (payload.get(name) or "").strip():
            return f"task_created missing required {name!r}"
    task_type = payload.get("task_type")
    if task_type is not None and task_type not in _TASK_TYPES:
        return f"task_created has invalid task_type {_cut(task_type, 50)!r}"
    return None


def validate_progress_payload(payload: dict[str, Any]) -> str | None:
    """Required: message."""

    if not (payload.get("message") or "").strip():
        return "progress missing required 'message'"
    return None


def validate_blocker_payload(payload: dict[str, Any]) -> str | None:
    """Required: message."""

    if not (payload.get("message") or "").strip():
        return "blocker missing required 'message'"
    return None


def validate_finding_payload(payload: dict[str, Any]) -> str | None:
    """Validate signal.finding payload (ADR-0045 section 2).

    Required: title (with something visible in it), severity (S1 to S4),
    detail and evidence. Optional: path. Every text field is text, and no
    longer than its limit (``FIELD_LIMITS``): past one, the signal is invalid,
    naming the field and the limit.
    """

    for name in ("title", "detail", "evidence"):
        if name not in payload:
            return f"finding missing required {name!r}"
    for name in ("title", "detail", "evidence", "path"):
        reason = too_long(name, payload.get(name))
        if reason:
            return reason
    if not has_visible(payload.get("title")):
        return "finding's 'title' has nothing visible in it"
    for name in ("detail", "evidence"):
        if not str(payload.get(name) or "").strip():
            return f"finding missing required {name!r}"
    severity = str(payload.get("severity") or "").strip().upper()
    if severity not in SEVERITIES:
        return (
            f"finding has invalid severity {_cut(str(payload.get('severity')), 50)!r} "
            f"(expected one of: {', '.join(SEVERITIES)})"
        )
    return None


_VALIDATORS: dict[str, Any] = {
    SIGNAL_TASK_CREATED: validate_task_created_payload,
    SIGNAL_PROGRESS: validate_progress_payload,
    SIGNAL_BLOCKER: validate_blocker_payload,
    SIGNAL_FINDING: validate_finding_payload,
}

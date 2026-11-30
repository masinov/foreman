"""Text that comes in from an agent, made safe to keep.

JSON may escape half of a surrogate pair (``"\\ud83d"``, an emoji cut in
two), and ``json.loads`` gives it back as a lone surrogate. Python keeps it,
but it cannot be encoded as UTF-8: SQLite refuses the row, a log line or a
page cannot print it. Text an agent sends (a verdict's record, a signal) is
cleaned as it comes in, so one odd character never loses the rest
(ADR-0045 section 2, rule 2).

Nothing here reads the database.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: What a lone surrogate becomes: the replacement character.
REPLACEMENT = "\ufffd"


def without_lone_surrogates(text: str) -> str:
    """``text`` with each lone surrogate replaced by U+FFFD.

    Two surrogates that make a pair become the character they encode, so a
    pair escaped as two (``"\\ud83d\\ude00"``) is the emoji again.
    """

    if not any("\ud800" <= char <= "\udfff" for char in text):
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def clean_incoming(value: Any) -> Any:
    """``value`` (parsed JSON) with lone surrogates replaced in every string, keys too."""

    if isinstance(value, str):
        return without_lone_surrogates(value)
    if isinstance(value, Mapping):
        return {clean_incoming(key): clean_incoming(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean_incoming(item) for item in value]
    return value

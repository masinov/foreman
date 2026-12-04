"""Text that comes in from an agent, made safe to keep.

JSON may escape half of a surrogate pair (``"\\ud83d"``, an emoji cut in
two), and ``json.loads`` gives it back as a lone surrogate. Python keeps it,
but it cannot be encoded as UTF-8: the database refuses the row, a log line or a
page cannot print it. Text an agent sends (a verdict's record, a signal) is
cleaned as it comes in, so one odd character never loses the rest
(ADR-0045 section 2, rule 2).

Nothing here reads the database.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

#: What a lone surrogate becomes: the replacement character.
REPLACEMENT = "\ufffd"


_SURROGATE = re.compile("[\ud800-\udfff]")


def without_lone_surrogates(text: str) -> str:
    """``text`` with each lone surrogate replaced by U+FFFD.

    Two surrogates that make a pair become the character they encode, so a
    pair escaped as two (``"\\ud83d\\ude00"``) is the emoji again.
    """

    if _SURROGATE.search(text) is None:
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def clean_incoming(value: Any) -> Any:
    """``value`` (parsed JSON) with lone surrogates replaced in every string, keys too.

    Never recursive, so nesting too deep for the interpreter's stack is still
    cleaned, and never raises for it: a mapping or a list is copied with an
    explicit stack of the containers still to fill.
    """

    if isinstance(value, str):
        return without_lone_surrogates(value)
    if not isinstance(value, (Mapping, list)):
        return value
    root: Any = {} if isinstance(value, Mapping) else []
    pending: list[tuple[Any, Any]] = [(value, root)]
    while pending:
        source, target = pending.pop()
        items = source.items() if isinstance(source, Mapping) else enumerate(source)
        for key, item in items:
            if isinstance(item, Mapping):
                child: Any = {}
                pending.append((item, child))
            elif isinstance(item, list):
                child = []
                pending.append((item, child))
            else:
                child = clean_incoming(item)
            if isinstance(source, Mapping):
                target[clean_incoming(key)] = child
            else:
                target.append(child)
    return root

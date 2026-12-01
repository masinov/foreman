"""Locate Markdown sections referenced by ``rests_on`` headings and slice large documents around them."""

from __future__ import annotations

import re
from dataclasses import dataclass

_OPEN_FENCE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_ATX_HEADING = re.compile(r"^[ ]{0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_SETEXT_UNDERLINE = re.compile(r"^[ ]{0,3}(=+|-+)[ \t]*$")
_NON_SETEXT_LINE = re.compile(r"^[ ]{0,3}(?:>|[-*+][ \t]|\d+[.)][ \t])")
_CLOSING_HASHES = re.compile(r"[ \t]+#+[ \t]*$")
_LEADING_HASHES = re.compile(r"^#+[ \t]*")
_WHITESPACE = re.compile(r"\s+")
_FLANKING_UNDERSCORES = re.compile(r"(^|[^\w])_+|_+(?=$|[^\w])")
_NON_SLUG_CHARS = re.compile(r"[^\w\s-]")
_HYPHENS = re.compile(r"-+")
_LEADING_NUMBER = re.compile(r"^\d+(?:\.\d+)*\.?\s+")
_SECTION_WORD = re.compile(r"^(?:section|sec\.?|§)\s*", re.IGNORECASE)
_PURE_NUMBER = re.compile(r"^\d+(?:\.\d+)*$")


@dataclass(slots=True, frozen=True)
class DocumentSlice:
    """A full or windowed slice of a document the task rests on."""

    text: str
    window_start: int
    truncated: bool


@dataclass(slots=True, frozen=True)
class _Heading:
    level: int
    title: str
    line_index: int


def _strip_cr(line: str) -> str:
    return line[:-1] if line.endswith("\r") else line


def _normalize(value: object) -> str:
    text = str(value or "")
    text = _LEADING_HASHES.sub("", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = _WHITESPACE.sub(" ", text.lower()).strip()
    return text


def _plain_text(value: object) -> str:
    text = _normalize(value).replace("`", "").replace("*", "")
    text = _FLANKING_UNDERSCORES.sub(r"\1", text)
    return _WHITESPACE.sub(" ", text).strip()


def _slugify(value: object) -> str:
    text = _plain_text(value)
    text = _NON_SLUG_CHARS.sub("", text)
    text = _WHITESPACE.sub("-", text)
    text = _HYPHENS.sub("-", text).strip("-")
    return text


def _parse_markdown(lines: list[str]) -> tuple[list[_Heading], set[int]]:
    headings: list[_Heading] = []
    fenced_lines: set[int] = set()
    atx_lines: set[int] = set()
    fence_char = ""
    fence_len = 0

    for i, raw_line in enumerate(lines):
        line = _strip_cr(raw_line)

        if fence_char:
            fenced_lines.add(i)
            trimmed = line.lstrip(" ")
            leading_spaces = len(line) - len(trimmed)
            if leading_spaces <= 3 and trimmed.startswith(fence_char):
                count = 0
                while count < len(trimmed) and trimmed[count] == fence_char:
                    count += 1
                if count >= fence_len and trimmed[count:].strip(" \t") == "":
                    fence_char = ""
                    fence_len = 0
            continue

        fence_match = _OPEN_FENCE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            # CommonMark: backtick fence info strings may not contain backticks.
            if not (marker[0] == "`" and "`" in info):
                fence_char = marker[0]
                fence_len = len(marker)
                fenced_lines.add(i)
                continue

        atx_match = _ATX_HEADING.match(line)
        if atx_match:
            raw_title = _CLOSING_HASHES.sub("", atx_match.group(2) or "").strip()
            if raw_title:
                headings.append(_Heading(level=len(atx_match.group(1)), title=raw_title, line_index=i))
                atx_lines.add(i)
            continue

        if i > 0 and (i - 1) not in fenced_lines and (i - 1) not in atx_lines:
            prev_line = _strip_cr(lines[i - 1])
            if prev_line.strip() and not _NON_SETEXT_LINE.match(prev_line):
                setext_match = _SETEXT_UNDERLINE.match(line)
                if setext_match:
                    headings.append(
                        _Heading(
                            level=1 if setext_match.group(1)[0] == "=" else 2,
                            title=prev_line.strip(),
                            line_index=i - 1,
                        )
                    )

    return headings, fenced_lines


def _match_heading_index(headings: list[_Heading], query: str) -> int:
    norm_query = _normalize(query)
    plain_query = _plain_text(query)
    slug_query = _slugify(query)

    # 1. Exact title match (normalized or with inline markup stripped).
    for idx, heading in enumerate(headings):
        if _normalize(heading.title) == norm_query or _plain_text(heading.title) == plain_query:
            return idx

    # 2. Exact GitHub-style slug match.
    if slug_query:
        for idx, heading in enumerate(headings):
            if _slugify(heading.title) == slug_query:
                return idx

    # 3. Numbered section prefix (e.g. "6", "6.3", "Section 3").
    num = _SECTION_WORD.sub("", norm_query).rstrip(".")
    if _PURE_NUMBER.match(num):
        number_pattern = re.compile(rf"^{re.escape(num)}(?:\.(?!\d)|[:)\s—–-]|$)")
        for idx, heading in enumerate(headings):
            if number_pattern.match(_normalize(heading.title)):
                return idx

    # 4. Unnumbered heading match.
    for idx, heading in enumerate(headings):
        unnumbered = _LEADING_NUMBER.sub("", heading.title)
        if _normalize(unnumbered) == norm_query or _plain_text(unnumbered) == plain_query:
            return idx
        if slug_query and _slugify(unnumbered) == slug_query:
            return idx

    # 5. Prefix, then substring match on headings for descriptive queries.
    if len(plain_query) >= 3:
        for idx, heading in enumerate(headings):
            if _plain_text(heading.title).startswith(plain_query):
                return idx
        for idx, heading in enumerate(headings):
            if plain_query in _plain_text(heading.title):
                return idx

    return -1


def _section_line_range(
    lines: list[str],
    headings: list[_Heading],
    fenced_lines: set[int],
    heading: str,
) -> tuple[int, int] | None:
    if not lines or not heading or not heading.strip():
        return None

    matched_idx = _match_heading_index(headings, heading)
    start_line = -1
    raw_end = len(lines)

    if matched_idx >= 0:
        matched = headings[matched_idx]
        start_line = matched.line_index
        for candidate in headings[matched_idx + 1 :]:
            if candidate.level <= matched.level:
                raw_end = candidate.line_index
                break
    else:
        plain_query = _plain_text(heading)
        if len(plain_query) >= 3:
            for i, raw_line in enumerate(lines):
                if i in fenced_lines:
                    continue
                candidate = _strip_cr(raw_line).strip()
                if candidate and _plain_text(candidate) == plain_query:
                    start_line = i
                    raw_end = i + 1
                    break

    if start_line < 0:
        return None

    end_line = raw_end
    while end_line > start_line + 1 and _strip_cr(lines[end_line - 1]).strip() == "":
        end_line -= 1
    return start_line, end_line


def _line_offsets(lines: list[str]) -> tuple[list[int], list[int]]:
    starts: list[int] = []
    ends: list[int] = []
    pos = 0
    for line in lines:
        starts.append(pos)
        end = pos + len(line)
        ends.append(end)
        pos = end + 1
    return starts, ends


def find_section_span(text: str, heading: str) -> tuple[int, int] | None:
    """Return ``(start_char, end_char)`` for the Markdown section matching ``heading``, or ``None``."""

    if not text or not heading or not heading.strip():
        return None
    lines = text.split("\n")
    headings, fenced_lines = _parse_markdown(lines)
    found = _section_line_range(lines, headings, fenced_lines, heading)
    if found is None:
        return None
    starts, ends = _line_offsets(lines)
    start_line, end_line = found
    return starts[start_line], ends[end_line - 1]


def slice_document(text: str, heading: str, cap_chars: int) -> DocumentSlice:
    """Slice ``text`` to at most ``cap_chars`` characters, centered on ``heading`` if cut off.

    When ``text`` fits in ``cap_chars`` or its matched section already sits within
    ``text[:cap_chars]``, returns the head prefix starting at offset 0. When a
    matched section starts or extends past ``cap_chars``, centers a window around
    the section (or anchors at its heading if the section itself exceeds ``cap_chars``)
    and aligns ``window_start`` to a non-fenced line boundary so the frontend section
    matcher still parses headings cleanly.
    """

    total = len(text)
    if cap_chars <= 0:
        return DocumentSlice(text="", window_start=0, truncated=total > 0)
    if total <= cap_chars:
        return DocumentSlice(text=text, window_start=0, truncated=False)
    if not heading or not heading.strip():
        return DocumentSlice(text=text[:cap_chars], window_start=0, truncated=True)

    lines = text.split("\n")
    headings, fenced_lines = _parse_markdown(lines)
    found = _section_line_range(lines, headings, fenced_lines, heading)
    if found is None:
        return DocumentSlice(text=text[:cap_chars], window_start=0, truncated=True)

    starts, ends = _line_offsets(lines)
    sec_start_line, sec_end_line = found
    sec_start = starts[sec_start_line]
    sec_end = ends[sec_end_line - 1]

    if sec_end <= cap_chars:
        return DocumentSlice(text=text[:cap_chars], window_start=0, truncated=True)

    sec_len = sec_end - sec_start
    if sec_len <= cap_chars:
        slack = cap_chars - sec_len
        raw_start = max(0, min(sec_start - slack // 2, total - cap_chars))
    else:
        raw_start = sec_start

    win_start = 0
    if raw_start > 0:
        for i in range(sec_start_line + 1):
            if starts[i] >= raw_start and i not in fenced_lines:
                win_start = starts[i]
                break
        else:
            win_start = sec_start

    win_end = min(total, win_start + cap_chars)
    if win_end < total and win_end > sec_start and text[win_end] != "\n":
        prev_nl = text.rfind("\n", win_start, win_end)
        keep_floor = sec_end if sec_len <= cap_chars else ends[sec_start_line] + 1
        if prev_nl >= keep_floor:
            win_end = prev_nl

    return DocumentSlice(
        text=text[win_start:win_end],
        window_start=win_start,
        truncated=True,
    )

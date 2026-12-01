from __future__ import annotations

import unittest

from foreman.domain.document_section import DocumentSlice, find_section_span, slice_document

_SAMPLE_ADR = "\n".join(
    [
        "# ADR-0045: Findings",
        "",
        "## Context",
        "",
        "Foreman collects defects.",
        "",
        "## Decision",
        "",
        "### 3. A finding’s state is worked out, never stored twice",
        "",
        "State comes from events.",
        "",
        "### 4. Repeats and limits",
        "",
        "Duplicates match without line numbers.",
        "",
        "## Consequences",
        "",
        "Keep checks small.",
    ]
)


class FindSectionSpanTests(unittest.TestCase):
    def test_finds_exact_curly_quote_slug_and_inline_markup_headings(self) -> None:
        span = find_section_span(_SAMPLE_ADR, "3. A finding's state is worked out, never stored twice")
        self.assertIsNotNone(span)
        start, end = span  # type: ignore[misc]
        self.assertEqual(
            _SAMPLE_ADR[start:end],
            "### 3. A finding’s state is worked out, never stored twice\n\nState comes from events.",
        )

        slug_span = find_section_span(_SAMPLE_ADR, "4-repeats-and-limits")
        self.assertIsNotNone(slug_span)
        self.assertEqual(
            _SAMPLE_ADR[slug_span[0] : slug_span[1]],  # type: ignore[index]
            "### 4. Repeats and limits\n\nDuplicates match without line numbers.",
        )

        formatted = "## Decisions\n\n### 2. Every `role_name` uses **plain** _rules_ ###\nKept in TOML.\n\n### 3. Next\nDone."
        fmt_span = find_section_span(formatted, "2. Every role_name uses plain rules")
        self.assertIsNotNone(fmt_span)
        self.assertEqual(
            formatted[fmt_span[0] : fmt_span[1]],  # type: ignore[index]
            "### 2. Every `role_name` uses **plain** _rules_ ###\nKept in TOML.",
        )

    def test_ignores_fenced_blocks_and_matches_numbered_prefixes_and_setext(self) -> None:
        doc = "\n".join(
            [
                "# Spec",
                "",
                "```toml",
                "### 6. Fake Heading Inside Backticks",
                "```",
                "",
                "~~~markdown",
                "### 6. Fake Heading Inside Tildes",
                "~~~",
                "",
                "### 60. Later Rule",
                "No.",
                "",
                "### 6.1 Sub-rule",
                "Also no.",
                "",
                "### 6. What each step is given",
                "Pointers, not contents.",
                "",
                "Section Seven Title",
                "-------------------",
                "Body of section seven.",
                "",
                "### 7. Seventh",
                "Tail.",
            ]
        )
        s6 = find_section_span(doc, "6")
        self.assertIsNotNone(s6)
        self.assertEqual(doc[s6[0] : s6[1]], "### 6. What each step is given\nPointers, not contents.")  # type: ignore[index]

        setext = find_section_span(doc, "Section Seven Title")
        self.assertIsNotNone(setext)
        self.assertTrue(doc[setext[0] : setext[1]].startswith("Section Seven Title\n-------------------"))  # type: ignore[index]

        sec7 = find_section_span(doc, "Section 7")
        self.assertIsNotNone(sec7)
        self.assertEqual(doc[sec7[0] : sec7[1]], "### 7. Seventh\nTail.")  # type: ignore[index]

        self.assertIsNone(find_section_span(_SAMPLE_ADR, "Nonexistent Section"))
        self.assertIsNone(find_section_span(_SAMPLE_ADR, ""))


class SliceDocumentTests(unittest.TestCase):
    def test_returns_full_document_when_within_cap(self) -> None:
        sliced = slice_document(_SAMPLE_ADR, "4. Repeats and limits", 10_000)
        self.assertEqual(sliced, DocumentSlice(text=_SAMPLE_ADR, window_start=0, truncated=False))

    def test_returns_head_slice_when_unmatched_or_already_within_cap(self) -> None:
        doc = "# Doc\n\n### 1. First\n" + ("alpha " * 30) + "\n\n### 2. Late\n" + ("omega " * 40)
        cap = 140

        unmatched = slice_document(doc, "99. Missing", cap)
        self.assertEqual(unmatched, DocumentSlice(text=doc[:cap], window_start=0, truncated=True))

        no_heading = slice_document(doc, "", cap)
        self.assertEqual(no_heading, DocumentSlice(text=doc[:cap], window_start=0, truncated=True))

        early = slice_document(doc, "1. First", 250)
        self.assertEqual(early, DocumentSlice(text=doc[:250], window_start=0, truncated=True))

    def test_centers_window_around_section_past_cap_and_avoids_fenced_code_interiors(self) -> None:
        code_lines = ["line_" + ("x" * 18) for _ in range(25)]
        doc = "\n".join(
            [
                "# Large ADR",
                "",
                "## Early Fence",
                "```python",
                *code_lines,
                "```",
                "",
                "## Buffer Paragraph",
                "Context immediately before target.",
                "",
                "### 12. Target Rule",
                "Key requirement line one.",
                "Key requirement line two.",
                "",
                "### 13. Following Rule",
                "Aftermath " * 30,
            ]
        )
        cap = 260
        span = find_section_span(doc, "12. Target Rule")
        self.assertIsNotNone(span)
        sec_start, sec_end = span  # type: ignore[misc]
        self.assertGreater(sec_end, cap)

        sliced = slice_document(doc, "12. Target Rule", cap)
        self.assertTrue(sliced.truncated)
        self.assertGreater(sliced.window_start, 0)
        self.assertLessEqual(sliced.window_start, sec_start)
        self.assertLessEqual(len(sliced.text), cap)
        self.assertIn("### 12. Target Rule\nKey requirement line one.\nKey requirement line two.", sliced.text)
        # Window starts cleanly on a line boundary outside the open fence.
        self.assertEqual(doc[sliced.window_start - 1], "\n")
        self.assertFalse(sliced.text.lstrip().startswith("line_"))
        self.assertIsNotNone(find_section_span(sliced.text, "12. Target Rule"))

    def test_handles_section_near_eof_and_oversized_section(self) -> None:
        filler = "\n".join(f"Line {i:03d}: " + ("a" * 20) for i in range(40))
        tail = "### 99. Tail Section\nFinal words here."
        doc = f"{filler}\n\n{tail}"
        sliced = slice_document(doc, "99. Tail Section", 180)
        self.assertTrue(sliced.truncated)
        self.assertGreater(sliced.window_start, 0)
        self.assertLessEqual(len(sliced.text), 180)
        self.assertTrue(sliced.text.endswith(tail))

        huge_section_doc = "# Intro\nShort intro.\n\n### 2. Huge Section\n" + ("word " * 120)
        huge_span = find_section_span(huge_section_doc, "2. Huge Section")
        self.assertIsNotNone(huge_span)
        oversized = slice_document(huge_section_doc, "2. Huge Section", 100)
        self.assertTrue(oversized.truncated)
        self.assertEqual(oversized.window_start, huge_span[0])  # type: ignore[index]
        self.assertLessEqual(len(oversized.text), 100)
        self.assertTrue(oversized.text.startswith("### 2. Huge Section\n"))

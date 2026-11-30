import { findDocumentSection } from "./documentSection";

const ADR_DOC = [
  "# ADR-0045: What Is Found Is A Finding",
  "",
  "## Context",
  "",
  "Foreman collects defects.",
  "",
  "## Decision",
  "",
  "### 1. A finding is a record of its own",
  "",
  "A finding has a project key.",
  "",
  "### 3. A finding’s state is worked out, never stored twice",
  "",
  "State comes from events.",
  "",
  "### 4. Repeats and limits",
  "",
  "Duplicates match without line numbers.",
  "",
  "#### 4.1 Limits",
  "",
  "At most five.",
  "",
  "### 5. An escape",
  "",
  "One cause per escape.",
  "",
  "## Consequences",
  "",
  "Keep checks small.",
].join("\n");

describe("findDocumentSection", () => {
  it("matches exact numbered headings and spans until the next heading of same or higher level", () => {
    const s3 = findDocumentSection(ADR_DOC, "3. A finding's state is worked out, never stored twice");
    expect(s3).toEqual({
      startLine: 12,
      endLine: 15,
      before: ADR_DOC.split("\n").slice(0, 11).join("\n"),
      text: "### 3. A finding’s state is worked out, never stored twice\n\nState comes from events.",
      after: ADR_DOC.split("\n").slice(16).join("\n"),
    });

    const s4 = findDocumentSection(ADR_DOC, "4. Repeats and limits");
    expect(s4.text).toBe(
      "### 4. Repeats and limits\n\nDuplicates match without line numbers.\n\n#### 4.1 Limits\n\nAt most five.",
    );

    const s5 = findDocumentSection(ADR_DOC, "5. An escape");
    expect(s5.text).toBe("### 5. An escape\n\nOne cause per escape.");
    expect(s5.after).toBe("## Consequences\n\nKeep checks small.");

    const decision = findDocumentSection(ADR_DOC, "Decision");
    expect(decision.text).toContain("### 1. A finding is a record of its own");
    expect(decision.text).toContain("### 5. An escape");
    expect(decision.text).not.toContain("## Consequences");
    expect(decision.after).toBe("## Consequences\n\nKeep checks small.");
  });

  it("ignores # lines inside backtick and tilde fenced code blocks", () => {
    const doc = [
      "# Spec",
      "",
      "```toml",
      "# roles/developer.toml",
      "## 6. Fake Heading In Code",
      "```",
      "",
      "~~~markdown",
      "### 6. Another Fake Heading",
      "~~~",
      "",
      "### 6. What each step is given",
      "",
      "Three layers, pointers not contents.",
    ].join("\n");

    const section = findDocumentSection(doc, "6");
    expect(section.text).toBe("### 6. What each step is given\n\nThree layers, pointers not contents.");
    expect(section.before).toContain("## 6. Fake Heading In Code");
  });

  it("matches numbered section prefixes accurately without confusing 6 with 6.1 or 60", () => {
    const doc = [
      "### 60. Later Rule",
      "Not this one.",
      "",
      "### 6.1 Sub-rule",
      "Also not this one.",
      "",
      "### 6. What each step is given",
      "This one.",
      "",
      "### 6.3 Detail",
      "Sub-detail.",
      "",
      "### 7. Existing definitions",
      "End.",
    ].join("\n");

    const s6 = findDocumentSection(doc, "6");
    expect(s6.text).toBe("### 6. What each step is given\nThis one.");

    const s63 = findDocumentSection(doc, "6.3");
    expect(s63.text).toBe("### 6.3 Detail\nSub-detail.");

    const sec7 = findDocumentSection(doc, "Section 7");
    expect(sec7.text).toBe("### 7. Existing definitions\nEnd.");
  });

  it("matches GitHub slugs, unnumbered titles, inline markdown formatting, and CRLF line endings", () => {
    const crlf = ADR_DOC.replace(/\n/g, "\r\n");
    expect(findDocumentSection(crlf, "4-repeats-and-limits").text).toContain("#### 4.1 Limits");
    expect(findDocumentSection(ADR_DOC, "Repeats and limits").text).toContain("### 4. Repeats and limits");

    const formatted = [
      "## Decisions",
      "",
      "### 2. Every `role_name` uses **plain** _rules_ ###",
      "Kept in TOML.",
      "",
      "### 3. Next",
      "Done.",
    ].join("\n");

    const matched = findDocumentSection(formatted, "2. Every role_name uses plain rules");
    expect(matched.text).toBe("### 2. Every `role_name` uses **plain** _rules_ ###\nKept in TOML.");
    expect(findDocumentSection(formatted, "every-role_name-uses-plain-rules").text).toContain("Kept in TOML.");
  });

  it("supports Setext headings, start/end of file sections, and unmatched/empty queries", () => {
    const setext = [
      "Top Title",
      "=========",
      "",
      "Intro.",
      "",
      "Second Section",
      "--------------",
      "Body of second.",
    ].join("\n");

    const top = findDocumentSection(setext, "Top Title");
    expect(top.before).toBe("");
    expect(top.text).toContain("Second Section");
    expect(top.after).toBe("");

    const second = findDocumentSection(setext, "Second Section");
    expect(second.before).toBe("Top Title\n=========\n\nIntro.");
    expect(second.text).toBe("Second Section\n--------------\nBody of second.");
    expect(second.after).toBe("");

    expect(findDocumentSection("# ADR-0041\nThe task layer.", "6")).toBeNull();
    expect(findDocumentSection(ADR_DOC, "")).toBeNull();
    expect(findDocumentSection("", "Context")).toBeNull();
  });

  it("falls back to an exact trimmed line match only when headings do not match", () => {
    const doc = [
      "# Notes",
      "",
      "Key invariant:",
      "Hold locks in order.",
    ].join("\n");

    const found = findDocumentSection(doc, "Key invariant:");
    expect(found).toEqual({
      startLine: 2,
      endLine: 3,
      before: "# Notes",
      text: "Key invariant:",
      after: "Hold locks in order.",
    });
    expect(findDocumentSection(doc, "locks")).toBeNull();
  });
});

const OPEN_FENCE = /^[ ]{0,3}(`{3,}|~{3,})(.*)$/;
const ATX_HEADING = /^[ ]{0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/;
const SETEXT_UNDERLINE = /^[ ]{0,3}(=+|-+)[ \t]*$/;
const NON_SETEXT_LINE = /^[ ]{0,3}(?:>|[-*+][ \t]|\d+[.)][ \t])/;
const CLOSING_HASHES = /[ \t]+#+[ \t]*$/;

function stripCr(line) {
  return line.endsWith("\r") ? line.slice(0, -1) : line;
}

function normalize(value) {
  return String(value ?? "")
    .replace(/^#+[ \t]*/, "")
    .replace(/[’‘]/g, "'")
    .replace(/[“”]/g, '"')
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

function plainText(value) {
  return normalize(value)
    .replace(/`+/g, "")
    .replace(/\*+/g, "")
    .replace(/(^|[^\w])_+|_+(?=$|[^\w])/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

function slugify(value) {
  return plainText(value)
    .replace(/[^\w\s-]/g, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function stripNumber(value) {
  return value.replace(/^\d+(?:\.\d+)*\.?\s+/, "");
}

function stripSectionWord(value) {
  return value.replace(/^(?:section|sec\.?|§)\s*/i, "");
}

function escapeRegex(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function parseMarkdown(lines) {
  const headings = [];
  const fencedLines = new Set();
  const atxLines = new Set();
  let fenceChar = "";
  let fenceLen = 0;

  for (let i = 0; i < lines.length; i += 1) {
    const line = stripCr(lines[i]);

    if (fenceChar) {
      fencedLines.add(i);
      const trimmed = line.replace(/^[ ]{0,3}/, "");
      if (trimmed.startsWith(fenceChar)) {
        let count = 0;
        while (trimmed[count] === fenceChar) count += 1;
        if (count >= fenceLen && /^[ \t]*$/.test(trimmed.slice(count))) {
          fenceChar = "";
          fenceLen = 0;
        }
      }
      continue;
    }

    const fenceMatch = OPEN_FENCE.exec(line);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      const info = fenceMatch[2];
      // CommonMark: backtick fence info strings may not contain backticks.
      if (!(marker[0] === "`" && info.includes("`"))) {
        fenceChar = marker[0];
        fenceLen = marker.length;
        fencedLines.add(i);
        continue;
      }
    }

    const atxMatch = ATX_HEADING.exec(line);
    if (atxMatch) {
      const rawTitle = (atxMatch[2] ?? "").replace(CLOSING_HASHES, "").trim();
      if (rawTitle) {
        headings.push({ level: atxMatch[1].length, title: rawTitle, lineIndex: i });
        atxLines.add(i);
      }
      continue;
    }

    if (i > 0 && !fencedLines.has(i - 1) && !atxLines.has(i - 1)) {
      const prevLine = stripCr(lines[i - 1]);
      if (prevLine.trim() && !NON_SETEXT_LINE.test(prevLine)) {
        const setextMatch = SETEXT_UNDERLINE.exec(line);
        if (setextMatch) {
          headings.push({
            level: setextMatch[1][0] === "=" ? 1 : 2,
            title: prevLine.trim(),
            lineIndex: i - 1,
          });
        }
      }
    }
  }

  return { headings, fencedLines };
}

function matchHeadingIndex(headings, query) {
  const normQuery = normalize(query);
  const plainQuery = plainText(query);
  const slugQuery = slugify(query);

  // 1. Exact title match (raw normalized or inline-markup-stripped).
  const exactIdx = headings.findIndex((h) => normalize(h.title) === normQuery || plainText(h.title) === plainQuery);
  if (exactIdx >= 0) return exactIdx;

  // 2. Exact GitHub-style slug match.
  if (slugQuery) {
    const slugIdx = headings.findIndex((h) => slugify(h.title) === slugQuery);
    if (slugIdx >= 0) return slugIdx;
  }

  // 3. Numbered section prefix (e.g. "6", "6.3", "Section 3").
  const num = stripSectionWord(normQuery).replace(/\.$/, "");
  if (/^\d+(?:\.\d+)*$/.test(num)) {
    const numberPattern = new RegExp(`^${escapeRegex(num)}(?:\\.(?!\\d)|[:)\\s—–-]|$)`);
    const numberIdx = headings.findIndex((h) => numberPattern.test(normalize(h.title)));
    if (numberIdx >= 0) return numberIdx;
  }

  // 4. Unnumbered heading match.
  const unnumberedIdx = headings.findIndex((h) => {
    const unnumbered = stripNumber(h.title);
    if (normalize(unnumbered) === normQuery || plainText(unnumbered) === plainQuery) return true;
    return Boolean(slugQuery && slugify(unnumbered) === slugQuery);
  });
  if (unnumberedIdx >= 0) return unnumberedIdx;

  // 5. Prefix, then substring match on headings for descriptive queries.
  if (plainQuery.length >= 3) {
    const prefixIdx = headings.findIndex((h) => plainText(h.title).startsWith(plainQuery));
    if (prefixIdx >= 0) return prefixIdx;
    const subIdx = headings.findIndex((h) => plainText(h.title).includes(plainQuery));
    if (subIdx >= 0) return subIdx;
  }

  return -1;
}

/**
 * Locate the Markdown section referenced by a `rests_on` heading inside `text`.
 *
 * Returns `{ startLine, endLine, before, text, after }` so the viewer can
 * keep the whole document scrollable while jumping straight to and framing
 * the linked section, or `null` when no heading matches.
 */
export function findDocumentSection(text, heading) {
  if (!text || !heading || !String(heading).trim()) return null;

  const lines = String(text).split("\n");
  const { headings, fencedLines } = parseMarkdown(lines);
  const matchedIdx = matchHeadingIndex(headings, heading);

  let startLine = -1;
  let rawEnd = lines.length;

  if (matchedIdx >= 0) {
    const matched = headings[matchedIdx];
    startLine = matched.lineIndex;
    for (let i = matchedIdx + 1; i < headings.length; i += 1) {
      if (headings[i].level <= matched.level) {
        rawEnd = headings[i].lineIndex;
        break;
      }
    }
  } else {
    const plainQuery = plainText(heading);
    if (plainQuery.length >= 3) {
      for (let i = 0; i < lines.length; i += 1) {
        if (fencedLines.has(i)) continue;
        const candidate = stripCr(lines[i]).trim();
        if (candidate && plainText(candidate) === plainQuery) {
          startLine = i;
          rawEnd = i + 1;
          break;
        }
      }
    }
  }

  if (startLine < 0) return null;

  let endLine = rawEnd;
  while (endLine > startLine + 1 && stripCr(lines[endLine - 1]).trim() === "") {
    endLine -= 1;
  }

  let beforeEnd = startLine;
  while (beforeEnd > 0 && stripCr(lines[beforeEnd - 1]).trim() === "") {
    beforeEnd -= 1;
  }

  let afterStart = endLine;
  while (afterStart < lines.length && stripCr(lines[afterStart]).trim() === "") {
    afterStart += 1;
  }

  return {
    startLine,
    endLine,
    before: lines.slice(0, beforeEnd).join("\n"),
    text: lines.slice(startLine, endLine).join("\n"),
    after: lines.slice(afterStart).join("\n"),
  };
}

import React from "react";

import { InlineMarkdown } from "../../ui/Markdown";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";

const ITEM_START = /^\s*(?:[-*+]|\d+[.)])\s+/;

/** A line without its bullet or number, as the engine's `bullet_free`. */
const bulletFree = (text) => String(text ?? "").replace(ITEM_START, "");

/**
 * A criterion's key, as the engine's `_norm` makes it (`normal_text` of
 * `bullet_free`): the bullet or number dropped, then lower case, the
 * punctuation of markdown and sentences made spaces, spaces collapsed. Any
 * other character is kept, so criteria in another script, or that differ by
 * a sign ("≤" and "≥"), keep their own keys, and a criterion the planner
 * copied with its bullet keeps its check. The cases both sides are tested on
 * are in `src/testing/criterionKeys.json`.
 */
export const criterionKey = (text) =>
  bulletFree(text).toLowerCase().replace(/[`*_"'.,;:()[\]]/g, " ").split(/\s+/).filter(Boolean).join(" ");

/**
 * The task's criteria, one item each, as the engine reads them: a line that
 * starts with a bullet or a number starts an item and the lines under it
 * continue it; with no bullets each non-blank line is one.
 */
export function criteriaItems(text) {
  const lines = String(text ?? "").split("\n").filter((line) => line.trim());
  if (!lines.some((line) => ITEM_START.test(line))) return lines.map((line) => line.trim());
  const items = [];
  for (const line of lines) {
    if (ITEM_START.test(line) || !items.length) items.push(line.replace(ITEM_START, "").trim());
    else items[items.length - 1] = `${items[items.length - 1]} ${line.trim()}`;
  }
  return items;
}

/**
 * The files the planner expects the developer to change, each with why. The
 * criteria and their checks are in the criteria list. Nothing when the task
 * was not planned.
 */
export function Plan({ task }) {
  const plan = task.plan;
  if (!plan) return null;
  const files = plan.expected_files ?? [];
  return (
    <Section id="task-plan" title="Files the plan expects" count={files.length || undefined}>
      {files.length ? (
        <ul className="task-details__list secondary plan-check" aria-label="Expected files">
          {files.map((file) => (
            <li key={file.path}>
              <Mono>{file.path}</Mono>
              <span className="secondary"> <InlineMarkdown text={file.why} /></span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">The planner named no files.</p>
      )}
    </Section>
  );
}

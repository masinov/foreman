import React from "react";

import { InlineMarkdown } from "../../ui/Markdown";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { plural } from "../../ui/format";

const CHECK_WORDS = { test: "Test", command: "Command", judgement: "Reviewer's judgement" };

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

/** Whether the task was planned: the criteria are then listed with their checks. */
export function planCoversCriteria(task) {
  return (task.plan?.criteria ?? []).length > 0;
}

/**
 * The task's own criteria, as filed and as a person or the plan added them,
 * each with its check inline (matched to the plan's by its words, case and
 * punctuation ignored) and, in a muted word, who wrote it. A criterion the
 * plan has no check for shows none; one only the plan has is not shown, for
 * the task does not list it.
 */
export function PlannedCriteria({ task }) {
  const checks = new Map();
  for (const item of task.plan?.criteria ?? []) {
    const key = criterionKey(item.criterion);
    // An empty key matches nothing: it would stand for every empty criterion.
    if (key && !checks.has(key)) checks.set(key, item);
  }
  const own = criteriaItems(task.acceptance_criteria);
  const items = own.length ? own : (task.plan?.criteria ?? []).map((item) => item.criterion);
  return (
    <ol className="run-report__criteria" aria-label="Criteria and their checks">
      {items.map((text, index) => {
        const key = criterionKey(text);
        const item = key ? checks.get(key) : undefined;
        return (
          <li key={index}>
            <div>
              <InlineMarkdown text={text} />
              {item ? <span className="secondary"> · {item.origin === "planner" ? "planner" : "filed"}</span> : null}
            </div>
            {item ? (
              <div className="secondary plan-check">
                {CHECK_WORDS[item.check] ?? item.check}:{" "}
                {item.check === "judgement" ? <InlineMarkdown text={item.how} /> : <Mono quiet>{item.how}</Mono>}
              </div>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

/**
 * The files the planner expects the developer to change, each with why. The
 * criteria and their checks are in the criteria list. Nothing when the task
 * was not planned.
 */
export function Plan({ task }) {
  const plan = task.plan;
  if (!plan) return null;
  const criteria = plan.criteria ?? [];
  const files = plan.expected_files ?? [];
  return (
    <section className="task-section" aria-labelledby="task-plan">
      <SectionHeading id="task-plan" title="Plan" note="written by the planner" />
      <p className="secondary">
        {plural(criteria.length, "criterion", "criteria")}, {plural(criteria.filter((item) => item.check !== "judgement").length, "check")},{" "}
        {plural(files.length, "expected file")}.
      </p>
      <h3 className="run-report__heading">Expected files</h3>
      {files.length ? (
        <ul className="task-details__list quiet plan-check" aria-label="Expected files">
          {files.map((file) => (
            <li key={file.path}>
              <Mono quiet>{file.path}</Mono>
              <span className="secondary"> <InlineMarkdown text={file.why} /></span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">The planner named no files.</p>
      )}
    </section>
  );
}

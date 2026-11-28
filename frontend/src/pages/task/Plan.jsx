import React from "react";

import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { plural } from "../../ui/format";

const CHECK_WORDS = { test: "Test", command: "Command", judgement: "Reviewer's judgement" };

const squash = (text) => String(text ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

/**
 * Whether the plan's list is the task's criteria list: every criterion of the
 * plan is in the task's text. A person who edited the criteria since leaves
 * the plan's list out of date, and the criteria are then shown as written.
 */
export function planCoversCriteria(task) {
  const criteria = task.plan?.criteria ?? [];
  const text = squash(task.acceptance_criteria);
  return criteria.length > 0 && criteria.every((item) => text.includes(squash(item.criterion)));
}

/**
 * The criteria with each one's check inline and, in a muted word, who wrote
 * it (the filer or the planner). Replaces the criteria text when the task was
 * planned (the plan's list is the criteria, as filed and as added).
 */
export function PlannedCriteria({ task }) {
  const criteria = task.plan?.criteria ?? [];
  return (
    <ol className="run-report__criteria" aria-label="Criteria and their checks">
      {criteria.map((item, index) => (
        <li key={index}>
          <div>
            {item.criterion}
            <span className="secondary"> · {item.origin === "planner" ? "planner" : "filed"}</span>
          </div>
          <div className="secondary plan-check">
            {CHECK_WORDS[item.check] ?? item.check}: {item.check === "judgement" ? item.how : <Mono quiet>{item.how}</Mono>}
          </div>
        </li>
      ))}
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
      <h4 className="run-report__heading">Expected files</h4>
      {files.length ? (
        <ul className="task-details__list quiet plan-check" aria-label="Expected files">
          {files.map((file) => (
            <li key={file.path}>
              <Mono quiet>{file.path}</Mono>
              <span className="secondary"> {file.why}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">The planner named no files.</p>
      )}
    </section>
  );
}

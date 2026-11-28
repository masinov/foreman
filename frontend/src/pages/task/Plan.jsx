import React from "react";

import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { plural } from "../../ui/format";

const CHECK_WORDS = { test: "Test", command: "Command", judgement: "Reviewer's judgement" };

/**
 * The plan a planner wrote before the developer started: each criterion with
 * how it is checked, and the files the developer is expected to change, each
 * with why. Shown beside the criteria; nothing when the task was not planned.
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
      <h4 className="run-report__heading">How each criterion is checked</h4>
      <ol className="run-report__criteria" aria-label="Criteria and their checks">
        {criteria.map((item, index) => (
          <li key={index}>
            <div>
              {item.criterion}
              {item.added ? <span className="secondary"> (added by the planner)</span> : null}
            </div>
            <div className="secondary plan-check">
              {CHECK_WORDS[item.check] ?? item.check}: {item.check === "judgement" ? item.how : <Mono quiet>{item.how}</Mono>}
            </div>
          </li>
        ))}
      </ol>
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

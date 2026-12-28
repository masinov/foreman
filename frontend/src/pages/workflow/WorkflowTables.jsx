import React from "react";

import { LongText } from "../../ui/LongText";
import { Mono } from "../../ui/Mono";
import { NEAR, Table } from "../../ui/Table";
import { LEVEL_WORDS } from "../task/timelineWords";
import { GATE, stepLabel } from "../settings/workflowWords";
import { capWords, gateDecider, leavesTogether, MARK_DONE, MERGE, mergeRequirements, stepBy, stepPathWords } from "./drawingWords";

import "../../styles/workflow.css";

/** A version of a definition, as a page names it: the start of its digest. */
export const shortDigest = (digest) => String(digest ?? "").slice(0, 7);

/** Facts about a workflow in a line, `[term, value]` each; a missing one is left out. */
export function WorkflowFacts({ rows }) {
  return (
    <dl className="wf-facts">
      {rows.filter(Boolean).map(([term, value]) => (
        <div key={term} className="wf-facts__item">
          <dt>{term}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The lines of a cell, one under the other; nothing for none, so that a phone shows no header alone. */
function Lines({ lines }) {
  if (!lines.length) return null;
  return (
    <span className="wf-lines">
      {lines.map((line, index) => (
        <span key={index}>{line}</span>
      ))}
    </span>
  );
}

const COMMANDS = new Set(["_builtin:run_tests", "_builtin:command"]);

function DoneBy({ step, testCommand, decidedBy }) {
  const command = step.role === "_builtin:run_tests" ? testCommand : step.command;
  if (COMMANDS.has(step.role) && command) {
    return (
      <LongText lines={2}>
        <Mono>{command}</Mono>
      </LongText>
    );
  }
  if (step.role === GATE) {
    const { who, setting } = gateDecider(step, decidedBy);
    return (
      <>
        {who}
        {setting ? <span className="quiet">, set by {setting}</span> : null}
      </>
    );
  }
  return stepBy(step);
}

const capital = (words) => words.charAt(0).toUpperCase() + words.slice(1);

/** Where a step leads, as one sentence: "Passed to Review, failed to Develop with its output". */
function Then({ ways }) {
  if (!ways.length) return <span className="quiet">The last step</span>;
  // A condition has commas of its own.
  const apart = ways.some((way) => way.when) ? "; " : ", ";
  return ways.map((way, index) => {
    const outcomes = way.outcomes.join(" or ");
    const to = !outcomes && !index ? "To" : "to";
    return (
      <React.Fragment key={index}>
        {index ? apart : null}
        {outcomes ? <span className="wf-steps__outcome">{index ? outcomes : capital(outcomes)}</span> : null}
        {outcomes ? " " : null}
        {to} {way.to}
        {way.when ? <em className="quiet"> when {way.when}</em> : null}
        {way.otherwise ? " otherwise" : null}
        {way.carries ? " with its output" : null}
      </React.Fragment>
    );
  });
}

/**
 * A workflow's steps in a table, which says in words what the drawing over it
 * shows: who does each, where each of its ends leads, its limits when one has
 * any, and what it needs. With `path` (`pathOf`), a column says what it did at
 * each step (`pathHeader`), and the step it is at is the current one.
 *
 * `decidedBy` says who answers a gate now, by its policy; `testCommand` is the
 * project's.
 */
export function StepsTable({ workflow, path = null, pathHeader = "", decidedBy = {}, testCommand = "" }) {
  // The end is where the last step leads, and no step of its own, unless a path says something of it.
  const steps = workflow.steps.filter((step) => step.role !== MARK_DONE || path?.steps[step.id]);
  const columns = [
    {
      key: "step",
      header: "Step",
      className: "wf-steps__step",
      render: (step) =>
        path?.steps[step.id]?.now ? (
          <span aria-current="step">
            {stepLabel(step.id)} <span className="tone-running">now</span>
          </span>
        ) : (
          stepLabel(step.id)
        ),
    },
    path ? { key: "path", header: pathHeader, className: "secondary", render: (step) => <Lines lines={stepPathWords(path, step.id)} /> } : null,
    {
      key: "by",
      header: "Done by",
      wraps: true,
      phone: "beside",
      className: "wf-steps__by secondary",
      render: (step) => <DoneBy step={step} testCommand={testCommand} decidedBy={decidedBy} />,
    },
    { key: "then", header: "Then", className: "wf-steps__then secondary", render: (step) => <Then ways={leavesTogether(workflow, step)} /> },
    steps.some((step) => capWords(step).length)
      ? { key: "limits", header: "Limits", phone: "labelled", className: "secondary", render: (step) => (capWords(step).length ? <Lines lines={capWords(step).map(capital)} /> : null) }
      : null,
    {
      key: "needs",
      header: "Needs",
      phone: "labelled",
      className: "wf-steps__needs quiet",
      render: (step) => [...(step.needs ?? []), ...(step.role === MERGE ? ["Merge"] : [])].join(", ") || null,
    },
  ].filter(Boolean);
  return <Table caption="Steps of the workflow" className="wf-steps" rows={steps} columns={columns} />;
}

/** What the merge requires: each fact, and who must have established it at least. */
export function RequirementsTable({ workflow }) {
  return (
    <Table
      caption="What the merge requires"
      rows={mergeRequirements(workflow)}
      columns={[
        { key: "fact", header: "A fact", track: NEAR, render: (row) => row.fact },
        {
          key: "level",
          header: "Established at least as",
          wraps: true,
          className: "secondary",
          render: (row) => (
            <span>
              {LEVEL_WORDS[row.level] ?? row.level}
              {row.note ? <span className="quiet">, {row.note}</span> : null}
            </span>
          ),
        },
        { key: "of", header: "About", className: "secondary", render: () => "the commit that is merged" },
      ]}
    />
  );
}

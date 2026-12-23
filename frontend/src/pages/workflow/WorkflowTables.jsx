import React from "react";

import { LongText } from "../../ui/LongText";
import { Mono } from "../../ui/Mono";
import { Table } from "../../ui/Table";
import { LEVEL_WORDS } from "../task/timelineWords";
import { stepLabel } from "../settings/workflowWords";
import { capWords, leavesOn, MERGE, mergeRequirements, stepKind, stepPathWords } from "./drawingWords";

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

function Kind({ step, testCommand }) {
  const [kind, detail] = stepKind(step);
  const command = step.role === "_builtin:run_tests" ? testCommand : step.command;
  if (COMMANDS.has(step.role) && command) {
    return (
      <LongText short className="secondary">
        {kind} · <Mono>{command}</Mono>
      </LongText>
    );
  }
  return <span className="secondary">{detail ? `${kind} · ${detail}` : kind}</span>;
}

/** One way out: its outcome, the step it leads to, and the condition or the other route it depends on. */
function Way({ way }) {
  return (
    <>
      {way.outcome ? <Mono>{way.outcome}</Mono> : null}
      {way.when ? (
        <em className="quiet">
          {way.outcome ? ", " : ""}when {way.when}
        </em>
      ) : way.otherwise ? (
        <span className="quiet">{way.outcome ? ", " : ""}otherwise</span>
      ) : null}
      <span aria-hidden="true"> → </span>
      <span className="visually-hidden">: goes to </span>
      {way.to}
      {way.carries ? <span className="quiet">, with its output</span> : null}
    </>
  );
}

/**
 * A workflow's steps in a table, which says in words what the drawing over it
 * shows: each step's kind, where each of its ends leads, its caps and what it
 * holds. With `path` (`pathOf`), a column says what it did at each step
 * (`pathHeader`), and the step it is at is the current one.
 *
 * `decidedBy` says who answers a gate now, by its policy; `testCommand` is the
 * project's.
 */
export function StepsTable({ workflow, path = null, pathHeader = "", decidedBy = {}, testCommand = "" }) {
  const columns = [
    {
      key: "step",
      header: "Step",
      render: (step) =>
        path?.steps[step.id]?.now ? (
          <span aria-current="step">
            {stepLabel(step.id)} <span className="tone-running">· now</span>
          </span>
        ) : (
          stepLabel(step.id)
        ),
    },
    path ? { key: "path", header: pathHeader, render: (step) => <Lines lines={stepPathWords(path, step.id)} /> } : null,
    { key: "kind", header: "Kind", className: "wf-steps__kind", render: (step) => <Kind step={step} testCommand={testCommand} /> },
    {
      key: "leaves",
      className: "wf-steps__leaves",
      header: "Leaves on",
      render: (step) => {
        const ways = leavesOn(workflow, step);
        if (!ways.length) return <span className="quiet">The last step</span>;
        return <Lines lines={ways.map((way, index) => <Way key={index} way={way} />)} />;
      },
    },
    {
      key: "caps",
      header: "Caps",
      render: (step) => {
        const lines = capWords(step);
        if (step.policy) lines.push(`answered by ${step.policy}${decidedBy[step.policy] ? `: ${decidedBy[step.policy]}` : ""}`);
        return lines.length ? <span className="secondary"><Lines lines={lines} /></span> : null;
      },
    },
    {
      key: "holds",
      header: "Holds",
      render: (step) => {
        const held = [...(step.needs ?? []), ...(step.role === MERGE ? ["the project's merge"] : [])];
        return held.length ? <span className="secondary">{held.join(", ")}</span> : null;
      },
    },
  ].filter(Boolean);
  return <Table stacked caption="Steps of the workflow" className="wf-steps" rows={workflow.steps} columns={columns} />;
}

/** What the merge requires: each fact, and who must have established it at least. */
export function RequirementsTable({ workflow }) {
  return (
    <Table
      stacked
      caption="What the merge requires"
      rows={mergeRequirements(workflow)}
      columns={[
        { key: "fact", header: "A fact", render: (row) => row.fact },
        {
          key: "level",
          header: "Established at least as",
          render: (row) => (
            <span>
              {LEVEL_WORDS[row.level] ?? row.level}
              {row.note ? <span className="quiet"> · {row.note}</span> : null}
            </span>
          ),
        },
        { key: "of", header: "About", render: () => <span className="secondary">the commit that is merged</span> },
      ]}
    />
  );
}

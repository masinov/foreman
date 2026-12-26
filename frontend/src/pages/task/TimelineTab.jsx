import React, { useEffect, useId, useRef, useState } from "react";

import { getTaskTimeline } from "../../api/tasks";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Caret } from "../../ui/Caret";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { formatDayTime, humanize, plural } from "../../ui/format";
import { TimelineRow } from "./TimelineRow";
import { LEGEND, LEVEL_WORDS, overridesIn, runsApart, runsApartWords, timelineRows } from "./timelineWords";

import "../../styles/timeline.css";

// A long timeline opens on its last rows, which is where the task is; the
// ones before them are one press away.
export const ROWS_SHOWN = 12;

/** The words used before each fact, said once. */
function Legend() {
  return (
    <dl className="timeline__facts" aria-label="Who established a fact">
      {LEGEND.map(([level, meaning]) => (
        <div key={level} className="timeline__fact">
          <dt className="timeline-level">{LEVEL_WORDS[level]}</dt>
          <dd className="timeline__fact-value">{meaning}</dd>
        </div>
      ))}
    </dl>
  );
}

const CHOSEN_BY = {
  task: "named on the task",
  rule: "chosen by the project's rule",
  project: "the project's own",
  sprint: "the sprint's",
};

/** The workflow the task runs through, as it was pinned. */
function Pinned({ timeline }) {
  const { instance, task } = timeline;
  if (!instance) {
    return timeline.entries.length ? <p className="timeline__about">The workflow it ran through is not on record.</p> : null;
  }
  const chosen = CHOSEN_BY[instance.chosen_by] ?? (instance.chosen_by ? humanize(instance.chosen_by).toLowerCase() : "");
  return (
    <p className="timeline__about">
      Workflow {instance.workflow_id} <Mono quiet>{String(instance.digest ?? "").slice(0, 7)}</Mono>, pinned {formatDayTime(instance.started_at)}
      {chosen ? `, ${chosen}` : ""}
      {instance.rule_text ? <> “{instance.rule_text}”</> : null}.{" "}
      <Link className="timeline__link" href={paths.projectSettingsWorkflow(task.project_id, task.id)}>
        See its path on the workflow
      </Link>
    </p>
  );
}

/** The task's runs that no visit holds, so that every run is accounted for. */
function RunsApart({ timeline, taskId }) {
  const words = runsApartWords(timeline);
  return (
    <p className="timeline__about">
      {words}{" "}
      <Link className="timeline__link" href={paths.taskActivity(taskId)}>
        Open Activity
      </Link>
    </p>
  );
}

function Placeholder() {
  return (
    <div className="timeline__placeholder" role="status">
      <span className="visually-hidden">Reading the timeline</span>
      {[0, 1, 2].map((index) => (
        <span key={index} className="table__placeholder-bar" aria-hidden="true" />
      ))}
    </div>
  );
}

/**
 * Timeline: each visit of a step in order, who made each move and what it
 * rested on (docs/design/navigation-draft/09, ADR-0053). It is read only while
 * the tab is open, and again whenever the page reads the task again.
 */
export function TimelineTab({ task, revision }) {
  const timeline = useResource(["task-timeline", task.id], (client, options) => getTaskTimeline(client, task.id, options));
  const reload = timeline.reload;
  const mounted = useRef(false);
  useEffect(() => {
    if (mounted.current) reload();
    mounted.current = true;
  }, [revision, reload]);
  const placeholder = useDelayedFlag(timeline.loading && !timeline.data);

  const listId = useId();
  const aboutId = useId();
  const [all, setAll] = useState(false);
  // The first row shown when the timeline was first read. A row that arrives
  // later is added at the end; none is taken from the top of what is being read.
  const [firstKey, setFirstKey] = useState(null);
  const data = timeline.data;
  const rows = data ? timelineRows(data.entries) : [];
  const start = Math.max(0, rows.length - ROWS_SHOWN);
  const kept = firstKey === null ? -1 : rows.findIndex((row) => row.key === firstKey);
  const hidden = kept >= 0 ? kept : start;
  const opening = rows[start]?.key ?? null;
  useEffect(() => {
    if (firstKey === null && opening !== null) setFirstKey(opening);
  }, [firstKey, opening]);

  if (!data) {
    if (timeline.error) {
      return (
        <p className="notice notice--error" role="alert">
          {timeline.error}
        </p>
      );
    }
    return placeholder ? <Placeholder /> : null;
  }

  const { filed, ran } = runsApart(data);
  const shown = all ? rows : rows.slice(hidden);
  const overrides = overridesIn(rows.slice(0, hidden));
  const ended = ["done", "cancelled"].includes(data.task.status);
  const last = rows[rows.length - 1];
  const apart = runsApartWords(data) ? <RunsApart timeline={data} taskId={task.id} /> : null;
  return (
    <>
      {timeline.error ? (
        <p className="notice notice--error" role="alert">
          {timeline.error}
        </p>
      ) : null}
      {hidden || !rows.length || apart ? (
        <Section className="timeline__before" label="Before the first row">
          {rows.length ? null : (
            <p className="empty">
              {ran
                ? "No move or fact of this task is on record."
                : `Nothing has run on this task yet.${filed ? ` Filed ${formatDayTime(filed.started_at)}.` : ""}`}
            </p>
          )}
          {rows.length ? null : <Pinned timeline={data} />}
          {apart}
          {hidden ? (
            <button
              type="button"
              className="timeline__earlier expander"
              aria-expanded={all}
              aria-controls={listId}
              onClick={() => setAll(!all)}
            >
              <Caret direction={all ? "up" : "down"} />
              {all ? "Show only the latest" : `Show the ${hidden} earlier`}
              {overrides ? `, with ${plural(overrides, "move")} by a person` : ""}
            </button>
          ) : null}
        </Section>
      ) : null}
      {rows.length ? (
        <>
          <ol className="timeline__rows" id={listId} aria-label="Timeline">
            {shown.map((row) => (
              <TimelineRow key={row.key} row={row} rows={rows} task={task} ended={ended && row === last} />
            ))}
          </ol>
          <section className="timeline__row timeline__row--about" aria-labelledby={aboutId}>
            <div className="timeline__at">
              <h3 className="timeline__step" id={aboutId}>
                About this timeline
              </h3>
            </div>
            <div className="timeline__what">
              <Pinned timeline={data} />
              <Legend />
              <p className="timeline__detail">A move that names nobody was made by the step, on its outcome.</p>
            </div>
          </section>
        </>
      ) : null}
    </>
  );
}

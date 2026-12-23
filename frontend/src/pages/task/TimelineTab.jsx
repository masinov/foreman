import React, { useEffect, useId, useRef, useState } from "react";

import { getTaskTimeline } from "../../api/tasks";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Caret } from "../../ui/Caret";
import { Mono } from "../../ui/Mono";
import { formatDayTime, humanize, plural } from "../../ui/format";
import { TimelineRow } from "./TimelineRow";
import { LEGEND, LEVEL_WORDS, overridesIn, timelineRows } from "./timelineWords";

import "../../styles/timeline.css";

// A long timeline opens on its last rows, which is where the task is; the
// ones before them are one press away.
export const ROWS_SHOWN = 12;

/** The words used before each fact, said once. */
function Legend() {
  return (
    <dl className="timeline__legend">
      {LEGEND.map(([level, meaning]) => (
        <div key={level} className="timeline__legend-item">
          <dt className={`timeline-level timeline-level--${level}`}>{LEVEL_WORDS[level]}</dt>
          <dd>{meaning}</dd>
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
  const { instance } = timeline;
  if (!instance) {
    return timeline.entries.length ? <p className="timeline__about">The workflow it ran through is not on record.</p> : null;
  }
  const chosen = CHOSEN_BY[instance.chosen_by] ?? (instance.chosen_by ? humanize(instance.chosen_by).toLowerCase() : "");
  return (
    <p className="timeline__about">
      Workflow {instance.workflow_id} <Mono quiet>{String(instance.digest ?? "").slice(0, 7)}</Mono>, pinned {formatDayTime(instance.started_at)}
      {chosen ? `; ${chosen}` : ""}
      {instance.rule_text ? <> “{instance.rule_text}”</> : null}.
    </p>
  );
}

/** The task's runs that no visit holds, so that every run is accounted for. */
function RunsApart({ timeline, taskId }) {
  const runs = timeline.runs_apart ?? [];
  const before = runs.filter((run) => run.as === "before_ledger");
  const other = runs.filter((run) => run.as === "of_no_visit");
  if (!before.length && !other.length) return null;
  return (
    <p className="timeline__about">
      {before.length ? `${plural(before.length, "step")} ran before moves and facts were kept, so what they rested on is not on record. ` : ""}
      {other.length ? `${plural(other.length, "run")} ${other.length === 1 ? "belongs" : "belong"} to no visit. ` : ""}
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

  const filed = (data.runs_apart ?? []).find((run) => run.as === "filing");
  const shown = all ? rows : rows.slice(hidden);
  const overrides = overridesIn(rows.slice(0, hidden));
  const ended = ["done", "cancelled"].includes(data.task.status);
  const last = rows[rows.length - 1];
  return (
    <div className="timeline">
      {timeline.error ? (
        <p className="notice notice--error" role="alert">
          {timeline.error}
        </p>
      ) : null}
      {rows.length ? <Legend /> : null}
      <Pinned timeline={data} />
      <RunsApart timeline={data} taskId={task.id} />
      {rows.length ? (
        <>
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
          <ol className="timeline__rows" id={listId} aria-label="Timeline">
            {shown.map((row) => (
              <TimelineRow key={row.key} row={row} rows={rows} task={task} ended={ended && row === last} />
            ))}
          </ol>
        </>
      ) : (
        <p className="empty">
          {data.runs_apart?.some((run) => run.as !== "filing")
            ? "No move or fact of this task is on record."
            : `Nothing has run on this task yet.${filed ? ` Filed ${formatDayTime(filed.started_at)}.` : ""}`}
        </p>
      )}
    </div>
  );
}

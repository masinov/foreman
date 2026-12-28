import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Spend } from "../../ui/Spend";
import { Status } from "../../ui/Status";
import { CellLine, TITLE_FIRST } from "../../ui/Table";
import { formatSince, humanize } from "../../ui/format";
import { doingWords, sinceOf } from "../shared/doingWords";
import { stateOf } from "./taskStage";

/** The column of a task's title, a link to it, with `under` as its second line where there is one. */
export function TaskTitle({ task, after = null, under = "" }) {
  const title = (
    <CellLine title>
      <Link className="row-link" href={paths.task(task.id)} title={task.title}>
        {task.title}
      </Link>
      {after}
    </CellLine>
  );
  if (!under) return title;
  return (
    <div className="cell-stack">
      {title}
      <CellLine cutOnPhone className="cell-under">
        <span className="cell-line__text" title={under}>
          {under}
        </span>
      </CellLine>
    </div>
  );
}

/** The machine a task's step runs on; a step no worker has taken yet runs on none. */
export function machineOf(task) {
  if (!task.running || task.running.queued) return "";
  return task.running.worker ?? "This server";
}

/** Feature, Fix, Refactor. */
export const typeColumn = (track) => ({ key: "type", header: "Type", track, render: (task) => <span className="quiet">{humanize(task.task_type)}</span> });

/**
 * The columns of the tasks under way, two lines each (docs/design/look/README.md,
 * "The second round"): what the task is doing in a word, its key, its title over
 * its step and what it does or waits for, the machine, for how long, and what it
 * cost. `tracks` are the widths, by column, where other lists stand under this
 * one; with `tracks.type` the task's type is among them.
 */
export function underWayColumns(engine, tracks = {}) {
  return [
    {
      key: "status",
      phone: "end",
      header: "Status",
      track: tracks.state ?? "max-content",
      render: (task) => {
        const { tone, word, title } = stateOf(task, engine);
        return (
          <span title={title || undefined}>
            <Status tone={tone}>{word}</Status>
          </span>
        );
      },
    },
    { key: "key", header: "Key", track: tracks.key ?? "max-content", render: (task) => <Figures quiet>{task.task_key}</Figures> },
    {
      key: "title",
      phone: "main",
      header: "Task",
      track: TITLE_FIRST,
      // A task that runs nowhere has the machine's room too.
      span: (task) => (task.running || tracks.type ? 1 : 2),
      render: (task) => <TaskTitle task={task} under={doingWords(task, engine)} />,
    },
    tracks.type ? typeColumn(tracks.type) : null,
    // Where its step runs, and nothing while none does.
    { key: "machine", header: "Machine", track: tracks.machine ?? "minmax(max-content, 1fr)", className: "under-way__machine", render: machineOf },
    { key: "since", header: "For", numeric: true, track: tracks.took, render: (task) => <Figures quiet>{formatSince(sinceOf(task))}</Figures> },
    { key: "spend", header: "Spend", numeric: true, track: tracks.spend, render: (task) => <Spend amount={task.totals?.total_cost_usd ?? task.cost_usd} where="row" quiet /> },
  ].filter(Boolean);
}

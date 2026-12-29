import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Spend } from "../../ui/Spend";
import { Status } from "../../ui/Status";
import { CellLine, TITLE_FIRST } from "../../ui/Table";
import { formatSince, humanize } from "../../ui/format";
import { doingWords, machineOf, sinceOf } from "../shared/doingWords";
import { stateOf } from "./taskStage";

/**
 * The column of a task's title, a link to it, with `under` as its second line where
 * there is one: `whole` where nothing else says it, up to two lines, in the colour of `tone`.
 */
export function TaskTitle({ task, after = null, under = "", underTitle = under, tone = "idle", whole = false }) {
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
      <CellLine title={whole} cutOnPhone={!whole} className={tone === "idle" ? "cell-under" : `cell-under tone-${tone}`}>
        <span className="cell-line__text" title={underTitle}>
          {under}
        </span>
      </CellLine>
    </div>
  );
}

/** Feature, Fix, Refactor. */
export const typeColumn = (track) => ({ key: "type", header: "Type", track, render: (task) => <span className="quiet">{humanize(task.task_type)}</span> });

/**
 * The columns of the tasks under way, two lines each
 * (docs/design/look/02-sprint.html): what the task is doing in a word, its key, its title over
 * its step and what it does or waits for, the machine, for how long, and what it
 * cost. `tracks` are the widths, by column: other lists stand under this one.
 */
export function underWayColumns(engine, tracks) {
  return [
    {
      key: "status",
      header: "Status",
      track: tracks.state,
      render: (task) => {
        const { tone, word, title } = stateOf(task, engine);
        return (
          <span title={title || undefined}>
            <Status tone={tone}>{word}</Status>
          </span>
        );
      },
    },
    { key: "key", header: "Key", track: tracks.key, render: (task) => <Figures quiet>{task.task_key}</Figures> },
    {
      key: "title",
      phone: "main",
      header: "Task",
      track: TITLE_FIRST,
      render: (task) => <TaskTitle task={task} under={doingWords(task, engine)} />,
    },
    typeColumn(tracks.type),
    // Where its step runs, and nothing while none does.
    { key: "machine", header: "Machine", track: tracks.machine, render: (task) => (machineOf(task) ? <span className="quiet">{machineOf(task)}</span> : null) },
    { key: "since", header: "For", numeric: true, track: tracks.took, render: (task) => <Figures quiet>{formatSince(sinceOf(task))}</Figures> },
    { key: "spend", header: "Spend", numeric: true, track: tracks.spend, render: (task) => <Spend amount={task.totals?.total_cost_usd ?? task.cost_usd} where="row" quiet /> },
  ];
}

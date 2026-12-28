import React, { useEffect } from "react";

import { listSprintTasks } from "../../api/sprints";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Section } from "../../ui/Section";
import { Spend } from "../../ui/Spend";
import { Status } from "../../ui/Status";
import { CellLine, Table } from "../../ui/Table";
import { formatDay, formatSince } from "../../ui/format";
import { doneWords } from "../shared/progress";
import { GROUPS, stageOf } from "../sprint/taskStage";
import { doingWords } from "./doingWords";

const UNDER_WAY = new Set(["in_progress", "blocked"]);

const columnsOf = (engine) => [
  {
    key: "status",
    phone: "end",
    header: "Status",
    track: "max-content",
    render: (task) => {
      const stage = stageOf(task, engine);
      const waitsForPerson = stage.group === GROUPS.needsYou && !task.hold;
      return (
        <span title={stage.title || undefined}>
          <Status tone={waitsForPerson ? "attention" : stage.tone}>{waitsForPerson ? "Needs you" : stage.status}</Status>
        </span>
      );
    },
  },
  { key: "key", header: "Key", track: "max-content", render: (task) => <Figures quiet>{task.task_key}</Figures> },
  {
    key: "title",
    phone: "main",
    header: "Task",
    track: "minmax(var(--column-min-width), 1fr)",
    // A task that runs nowhere has the machine's room too.
    span: (task) => (task.running ? 1 : 2),
    render: (task) => {
      const doing = doingWords(task, engine);
      return (
        <div className="cell-stack">
          <CellLine>
            <Link className="row-link" href={paths.task(task.id)} title={task.title}>
              {task.title}
            </Link>
          </CellLine>
          {doing ? (
            <CellLine cutOnPhone className="cell-under">
              <span className="cell-line__text" title={doing}>
                {doing}
              </span>
            </CellLine>
          ) : null}
        </div>
      );
    },
  },
  // Where its step runs, and nothing while none does.
  { key: "machine", header: "Machine", track: "max-content", className: "under-way__machine", render: (task) => (task.running ? (task.running.worker ?? "This server") : "") },
  {
    key: "since",
    header: "For",
    numeric: true,
    render: (task) => <Figures quiet>{formatSince(task.running?.started_at ?? task.waits_since)}</Figures>,
  },
  { key: "spend", header: "Spend", numeric: true, render: (task) => <Spend amount={task.totals?.total_cost_usd ?? task.cost_usd} where="row" quiet /> },
];

/**
 * The active sprint on its project's Overview (docs/design/look/01-project.html):
 * how far it is, and the tasks under way alone. The queued and the finished ones
 * are on the sprint's page, where All tasks leads. They are read again as
 * `revision` grows.
 */
export function TasksUnderWay({ sprint, engine, revision }) {
  const tasks = useResource(["sprint-tasks", sprint.id], (client, options) => listSprintTasks(client, sprint.id, options));
  const reload = tasks.reload;
  useEffect(() => {
    if (revision) reload();
  }, [revision, reload]);
  const placeholder = useDelayedFlag(tasks.loading && !tasks.data);
  const columns = columnsOf(engine);
  const underWay = tasks.data?.filter((task) => UNDER_WAY.has(task.status));
  return (
    <Section
      id="under-way-title"
      title={sprint.title}
      count={doneWords(sprint.task_counts)}
      actions={
        <>
          <Spend amount={sprint.totals?.total_cost_usd} where="row" />
          {sprint.started_at ? <span>since {formatDay(sprint.started_at)}</span> : null}
          <Link className="under-way__all" href={paths.sprint(sprint.id)}>
            All tasks
          </Link>
        </>
      }
    >
      {tasks.error ? (
        <p className="notice notice--error" role="alert">
          {tasks.error}
        </p>
      ) : null}
      {placeholder ? <Table caption="Tasks under way" columns={columns} hideHeader placeholderRows={2} /> : null}
      {underWay?.length === 0 ? <p className="empty">No task is under way.</p> : null}
      {underWay?.length ? <Table caption="Tasks under way" columns={columns} rows={underWay} rowHref={(task) => paths.task(task.id)} hideHeader className="under-way" /> : null}
    </Section>
  );
}

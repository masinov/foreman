import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { Spend } from "../../ui/Spend";
import { TaskChecks } from "./TaskChecks";
import { GROUPS, orderTasks, stageOf, waitsForMerge } from "./taskStage";

/**
 * The sprint's tasks as a table (docs/design/look/02-sprint.html): what needs
 * a person first, finished last and quieter. A task whose step waits for a
 * resource says which under its title. The Approve column is there only while
 * a task waits for one, so that Spend ends the row.
 */
export function TaskList({ tasks, engine, busy, onApprove }) {
  const columns = [
    {
      key: "key",
      header: "Key",
      track: "max-content",
      className: "task-list__key",
      render: (task) => <Figures quiet>{task.task_key || "—"}</Figures>,
    },
    {
      key: "title",
      phone: "main",
      header: "Task",
      fill: true,
      render: (task) => {
        const { wait } = stageOf(task, engine);
        return (
          <>
            <Link className="row-link" href={paths.task(task.id)}>
              {task.title}
            </Link>
            {wait ? (
              <span className="task-list__wait" title={wait.title}>
                {wait.text}
              </span>
            ) : null}
          </>
        );
      },
    },
    { key: "checks", header: "Checks", className: "task-list__checks", render: (task) => <TaskChecks task={task} /> },
    {
      key: "runs",
      header: "Runs",
      numeric: true,
      className: "task-list__runs",
      render: (task) => <Figures quiet>{task.totals?.run_count ?? 0}</Figures>,
    },
    { key: "step", header: "Step", className: "task-list__step", render: (task) => stageOf(task, engine).step || null },
    {
      key: "stage",
      phone: "end",
      header: "Status",
      className: "task-list__stage",
      render: (task) => {
        const { tone, status, title } = stageOf(task, engine);
        return (
          <span title={title || undefined}>
            <Status tone={tone}>{status}</Status>
          </span>
        );
      },
    },
    {
      key: "spend",
      header: "Spend",
      numeric: true,
      className: "task-list__spend",
      render: (task) => <Spend amount={task.totals?.total_cost_usd} where="row" quiet />,
    },
    tasks.some(waitsForMerge)
      ? {
          key: "decision",
          phone: "end",
          header: <span className="visually-hidden">Decision</span>,
          className: "task-list__decision",
          render: (task) =>
            waitsForMerge(task) ? (
              <Button
                variant="ordinary"
                small
                disabled={busy}
                aria-label={`Approve ${task.task_key || task.title}`}
                onClick={() => onApprove(task)}
              >
                Approve
              </Button>
            ) : null,
        }
      : null,
  ].filter(Boolean);
  return (
    <Table
      caption="Tasks"
      columns={columns}
      rows={orderTasks(tasks)}
      rowHref={(task) => paths.task(task.id)}
      finished={(task) => stageOf(task).group === GROUPS.finished}
      className="task-list"
    />
  );
}

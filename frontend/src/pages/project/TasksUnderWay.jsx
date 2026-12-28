import React, { useEffect } from "react";

import { listSprintTasks } from "../../api/sprints";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Section } from "../../ui/Section";
import { Spend } from "../../ui/Spend";
import { Table } from "../../ui/Table";
import { formatDay } from "../../ui/format";
import { doneWords } from "../shared/progress";
import { underWayColumns } from "../sprint/underWay";

const UNDER_WAY = new Set(["in_progress", "blocked"]);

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
  const underWay = tasks.data?.filter((task) => UNDER_WAY.has(task.status));
  // Before a step has cost anything there is no column of costs.
  const spent = !underWay || underWay.some((task) => task.totals?.total_cost_usd ?? task.cost_usd);
  const columns = underWayColumns(engine).filter((column) => spent || column.key !== "spend");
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

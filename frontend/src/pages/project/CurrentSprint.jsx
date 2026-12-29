import React, { useEffect } from "react";

import { listSprintTasks } from "../../api/sprints";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { LongText } from "../../ui/LongText";
import { Spend } from "../../ui/Spend";
import { formatDayTime } from "../../ui/format";
import { SprintProgress } from "../shared/progress";
import { useLastSaid } from "../shared/useLastSaid";
import { WorkBlock } from "../shared/WorkBlock";
import { tasksOf } from "./PlannedSprints";

/** The way to every task of the sprint: "All 10 tasks". */
function allTasks(sprint) {
  const count = tasksOf(sprint);
  if (count === 1) return "Its 1 task";
  return count ? `All ${count} tasks` : "All tasks";
}

/**
 * The sprint under way on its project's page (docs/design/look/01-project.html):
 * its goal, how far it is, and the tasks that run now alone, each with the last
 * thing its agent said. Every task is on the sprint's page. They are read again
 * as `revision` grows. `work` is what the project's work does now, which is this
 * sprint's: how many of its tasks run is in it.
 */
export function CurrentSprint({ sprint, engine, work, revision }) {
  const tasks = useResource(["sprint-tasks", sprint.id], (client, options) => listSprintTasks(client, sprint.id, options));
  const reload = tasks.reload;
  useEffect(() => {
    if (revision) reload();
  }, [revision, reload]);
  const saidBy = useLastSaid();
  const loading = useDelayedFlag(tasks.loading && !tasks.data);
  const running = tasks.data?.filter((task) => task.running);
  return (
    <WorkBlock
      title={sprint.title}
      href={paths.sprint(sprint.id)}
      about={sprint.goal ? <LongText short>{sprint.goal}</LongText> : null}
      figures={
        <>
          <span>
            <SprintProgress counts={sprint.task_counts} running={running ? running.length : (work?.running ?? null)} />
          </span>
          <Spend amount={sprint.totals?.total_cost_usd} where="row" />
          {sprint.started_at ? <span>Since {formatDayTime(sprint.started_at)}</span> : null}
        </>
      }
      actions={
        <Link className="band-link" href={paths.sprint(sprint.id)}>
          {allTasks(sprint)}
        </Link>
      }
      tasks={running}
      engine={engine}
      saidBy={saidBy}
    >
      {tasks.error ? (
        <p className="notice notice--error" role="alert">
          {tasks.error}
        </p>
      ) : null}
      {loading ? <p className="empty">Reading what runs…</p> : null}
      {running?.length === 0 ? <p className="empty">No task is running.</p> : null}
    </WorkBlock>
  );
}

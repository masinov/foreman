import React, { useState } from "react";

import { useApiClient, useDataRefresh } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { moveSprint, SPRINT_STATUSES } from "../../api/sprints";
import { useDelayedFlag } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Section } from "../../ui/Section";
import { Status } from "../../ui/Status";
import { CellLine, Table } from "../../ui/Table";
import { formatDay } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { useToast } from "../../ui/Toast";
import { TaskCounts } from "../shared/TaskCounts";
import { FinishedSprints } from "./FinishedSprints";
import { NewSprintDialog } from "./NewSprintDialog";

// Design README: planned sprints 5, with a way to see the rest.
export const PLANNED_CAP = 5;

const COLUMNS = [
  {
    key: "sprint",
    phone: "main",
    fill: true,
    header: "Sprint",
    render: (sprint) => (
      <CellLine>
        <Link className="row-link row-link--strong" href={paths.sprint(sprint.id)} title={sprint.title}>
          {sprint.title}
        </Link>
      </CellLine>
    ),
  },
  { key: "state", phone: "end", header: "State", className: "sprints__state", render: (sprint) => <State sprint={sprint} /> },
  { key: "tasks", header: "Tasks", numeric: true, className: "sprints__tasks", render: (sprint) => <TaskCounts counts={sprint.task_counts} /> },
  {
    key: "spend",
    header: "Spend",
    numeric: true,
    className: "sprints__spend",
    render: (sprint) => <Spend amount={sprint.totals?.total_cost_usd} where="row" />,
  },
  {
    key: "started",
    phone: "beside",
    header: "Started",
    numeric: true,
    className: "sprints__date",
    render: (sprint) =>
      sprint.status === SPRINT_STATUSES.active && sprint.started_at ? (
        formatDay(sprint.started_at)
      ) : (
        <span className="quiet">not started</span>
      ),
  },
];

/** Active, or ready to finish once its every task is done or cancelled (ADR-0037); or planned. */
function State({ sprint }) {
  if (sprint.status !== SPRINT_STATUSES.active) return <Status>Planned</Status>;
  if (!sprint.ready_to_finish) return <Status tone="running">Active</Status>;
  return (
    <span title="Every task is done or cancelled.">
      <Status tone="attention">Ready to finish</Status>
    </span>
  );
}

function EmptyQueue({ active, planned }) {
  if (active.length === 0 && planned.length === 0) {
    return <p className="empty">No sprint is active or planned.</p>;
  }
  // An active sprint with nothing planned after it needs no line of its own:
  // the queue shows one sprint, and that is the whole truth.
  if (planned.length === 0 && active.length > 0) return null;
  if (active.length === 0) {
    return <p className="empty">No sprint is active. Open a planned sprint and click Start sprint to begin.</p>;
  }
  return null;
}

/**
 * The sprints of a project (docs/design/look/01-project.html): the active one,
 * then the planned ones in the order they will run, and in a section of their
 * own the latest finished ones.
 */
export function SprintQueue({ projectId, revision, queue, title = "Sprints" }) {
  const placeholder = useDelayedFlag(queue.loading && !queue.data);
  const { show } = useToast();
  const [creating, setCreating] = useState(false);
  const [allPlanned, setAllPlanned] = useState(false);
  // The bar lists the queue too, so a change to it reads everything again.
  const { refresh } = useDataRefresh();

  const sprints = queue.data?.items ?? [];
  const active = sprints.filter((sprint) => sprint.status === SPRINT_STATUSES.active);
  const planned = sprints.filter((sprint) => sprint.status === SPRINT_STATUSES.planned);
  const shownPlanned = allPlanned ? planned : planned.slice(0, PLANNED_CAP);

  const client = useApiClient();
  const [moving, setMoving] = useState(false);
  const [moveError, setMoveError] = useState(null);
  async function move(sprint, direction) {
    setMoving(true);
    setMoveError(null);
    try {
      await moveSprint(client, sprint.id, direction);
      refresh();
    } catch (error) {
      setMoveError(errorSentence(error));
    } finally {
      setMoving(false);
    }
  }
  // The order of planned sprints is the order they will run in, and a person
  // can change it. With one planned sprint there is nothing to reorder.
  const columns =
    planned.length > 1
      ? [
          COLUMNS[0],
          {
            key: "order",
            phone: "end",
            actions: true,
            header: <span className="visually-hidden">Order</span>,
            className: "sprints__order",
            render: (sprint) => {
              const index = planned.findIndex((entry) => entry.id === sprint.id);
              if (index < 0) return null;
              return (
                <span className="sprints__move">
                  <Button
                    variant="ghost"
                    small
                    icon="up"
                    iconOnly
                    disabled={moving || index === 0}
                    aria-label={`Move ${sprint.title} earlier`}
                    title="Run earlier"
                    onClick={() => move(sprint, "up")}
                  />
                  <Button
                    variant="ghost"
                    small
                    icon="down"
                    iconOnly
                    disabled={moving || index === planned.length - 1}
                    aria-label={`Move ${sprint.title} later`}
                    title="Run later"
                    onClick={() => move(sprint, "down")}
                  />
                </span>
              );
            },
          },
          ...COLUMNS.slice(1),
        ]
      : COLUMNS;

  return (
    <>
      <Section
        id="queue-title"
        title={title}
        actions={
          <Button small icon="plus" onClick={() => setCreating(true)}>
            New sprint
          </Button>
        }
      >
        {queue.error ? (
          <p className="notice notice--error" role="alert">
            {queue.error}
          </p>
        ) : null}
        {moveError ? (
          <p className="notice notice--error" role="alert">
            {moveError}
          </p>
        ) : null}
        {placeholder ? <Table caption="Sprint queue" columns={COLUMNS} placeholderRows={2} className="sprints" /> : null}
        {queue.data && sprints.length > 0 ? (
          <Table caption="Sprint queue" columns={columns} rows={[...active, ...shownPlanned]} className="sprints" />
        ) : null}
        {queue.data ? <EmptyQueue active={active} planned={planned} /> : null}
        {planned.length > PLANNED_CAP ? (
          <Button variant="ghost" className="list-more expander" onClick={() => setAllPlanned((value) => !value)}>
            <Caret direction={allPlanned ? "up" : "down"} />
            {allPlanned ? "Show fewer" : `Show all ${planned.length} planned`}
          </Button>
        ) : null}
      </Section>
      <FinishedSprints projectId={projectId} revision={revision} />
      <NewSprintDialog
        projectId={projectId}
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(sprint) => {
          setCreating(false);
          show(`${sprint?.title ?? "The sprint"} is planned, last in the queue.`);
          refresh();
        }}
      />
    </>
  );
}

import React, { useEffect, useState } from "react";

import { listProjectSprints, SPRINT_STATUSES } from "../../api/sprints";
import { usePagedList } from "../../api/usePagedList";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { ControlLine } from "../../ui/ControlLine";
import { Field } from "../../ui/Field";
import { Figures } from "../../ui/Figures";
import { ListPager } from "../../ui/ListPager";
import { Section } from "../../ui/Section";
import { Spend, spendWords } from "../../ui/Spend";
import { CellLine, Table } from "../../ui/Table";
import { DetailsGroup } from "../../ui/WithDetails";
import { formatDay, formatTook, plural } from "../../ui/format";
import { useSettled } from "../shared/useSettled";
import { describeTaskCounts } from "../shared/words";
import { tasksOf } from "./PlannedSprints";

// How many the project's page lists before its link to all of them
// (docs/design/look/01-project.html).
export const FINISHED_SHOWN = 5;
// Design README: finished sprints 10 at a time.
const FINISHED_PAGE = 10;
// The most one request may ask for.
const MAX_PAGE = 200;

function finished(projectId, options) {
  return { statuses: [SPRINT_STATUSES.completed], order: "recent", ...options };
}

/** How long a sprint took, from its start to its end. */
const tookOf = (sprint) => formatTook(new Date(sprint.completed_at ?? NaN) - new Date(sprint.started_at ?? NaN));

/** Its tasks that were not done, where there are any: "1 cancelled". */
const notDone = (sprint) => describeTaskCounts({ ...sprint.task_counts, done: 0 });

const FIGURE = "minmax(var(--sprint-figure-width), max-content)";

const COLUMNS = [
  {
    key: "sprint",
    phone: "main",
    header: "Sprint",
    fill: true,
    render: (sprint) => (
      <div className="cell-stack">
        <CellLine title>
          <Link className="row-link" href={paths.sprint(sprint.id)} title={sprint.title}>
            {sprint.title}
          </Link>
        </CellLine>
        {sprint.goal ? <p className="cell-under finished__goal">{sprint.goal}</p> : null}
      </div>
    ),
  },
  {
    key: "tasks",
    phone: "labelled",
    header: "Tasks",
    numeric: true,
    track: FIGURE,
    render: (sprint) => (
      <Figures quiet>
        {tasksOf(sprint)}
        {(sprint.task_counts?.done ?? 0) < tasksOf(sprint) ? `, ${notDone(sprint)}` : ""}
      </Figures>
    ),
  },
  { key: "took", phone: "labelled", header: "Took", numeric: true, track: FIGURE, render: (sprint) => <Figures quiet>{tookOf(sprint)}</Figures> },
  { key: "spend", header: "Spend", numeric: true, track: FIGURE, render: (sprint) => <Spend amount={sprint.totals?.total_cost_usd} where="row" quiet /> },
  { key: "finished", phone: "end", header: "Finished", numeric: true, track: FIGURE, render: (sprint) => <Figures quiet>{formatDay(sprint.completed_at)}</Figures> },
];

/** Every finished sprint, newest first: filtered and paged on the server (docs/design/look/23-finished-sprints.html). */
export function FinishedList({ projectId }) {
  const [filter, setFilter] = useState("");
  const q = useSettled(filter.trim());
  const list = usePagedList(
    ["finished-sprints", projectId, q],
    (client, options) => listProjectSprints(client, projectId, finished(projectId, { q, ...options })),
    { pageSize: FINISHED_PAGE },
  );
  const left = (list.total ?? 0) - (list.items?.length ?? 0);
  return (
    <Section label="Finished sprints">
      <ControlLine label="Filter finished sprints">
        <Field
          label="Filter finished sprints"
          hideLabel
          type="search"
          placeholder="Filter by number or title"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          className="control-line__filter"
        />
      </ControlLine>
      {list.error ? (
        <p className="notice notice--error" role="alert">
          {list.error}
        </p>
      ) : null}
      {list.items?.length === 0 ? <p className="empty">{q ? `No finished sprint matches “${q}”.` : "No sprint has finished yet."}</p> : null}
      {list.items?.length ? (
        <>
          <Table caption="Finished sprints" columns={COLUMNS} rows={list.items} className="finished" />
          <ListPager
            more={`Show ${Math.min(FINISHED_PAGE, left)} more`}
            loading={list.loadingMore}
            hasMore={list.hasMore}
            expanded={list.expanded}
            onMore={() => list.loadMore()}
            onFewer={list.collapse}
          >
            {left > FINISHED_PAGE ? (
              <Button variant="ghost" className="expander" disabled={list.loadingMore} onClick={() => list.loadMore(Math.min(left, MAX_PAGE))}>
                <Caret />
                Show all {list.total}
              </Button>
            ) : null}
          </ListPager>
        </>
      ) : null}
    </Section>
  );
}

/** The latest few finished sprints on the project's page, and the way to all of them. */
export function FinishedSprints({ projectId, revision }) {
  const latest = useResource(["finished-sprints-shown", projectId], (client, options) =>
    listProjectSprints(client, projectId, finished(projectId, { limit: FINISHED_SHOWN, ...options })),
  );
  const reload = latest.reload;
  useEffect(() => {
    if (revision) reload();
  }, [revision, reload]);

  const { total, items } = latest.data ?? { total: 0, items: [] };
  if (!latest.data && !latest.error) return null;
  return (
    <DetailsGroup
      id="finished-title"
      title="Finished sprints"
      actions={
        total ? (
          <Link className="band-link" href={paths.projectFinished(projectId)} aria-label={`All ${total} finished sprints`}>
            All {total}
          </Link>
        ) : null
      }
    >
      {latest.error ? (
        <p className="notice notice--error" role="alert">
          {latest.error}
        </p>
      ) : null}
      {latest.data && total === 0 ? <p className="empty">No sprint has finished yet.</p> : null}
      {total ? (
        <ul className="aside-list" aria-label="Finished sprints">
          {items.map((sprint) => (
            <li key={sprint.id} className="aside-list__item sprint-line sprint-line--finished">
              <Link className="row-link sprint-line__title" href={paths.sprint(sprint.id)}>
                {sprint.title}
              </Link>
              <p className="cell-under">
                {[formatDay(sprint.completed_at), plural(tasksOf(sprint), "task"), spendWords(sprint.totals?.total_cost_usd, 0, "row")].filter(Boolean).join(", ")}
              </p>
            </li>
          ))}
        </ul>
      ) : null}
    </DetailsGroup>
  );
}

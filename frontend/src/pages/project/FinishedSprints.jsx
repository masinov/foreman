import React, { useEffect, useState } from "react";

import { listProjectSprints, SPRINT_STATUSES } from "../../api/sprints";
import { usePagedList } from "../../api/usePagedList";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { ControlLine } from "../../ui/ControlLine";
import { ListPager } from "../../ui/ListPager";
import { Section } from "../../ui/Section";
import { Field } from "../../ui/Field";
import { CellLine, Table } from "../../ui/Table";
import { formatDay } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { describeTaskCounts } from "../shared/words";

// How many the project's page lists before its link to all of them
// (docs/design/look/01-project.html).
export const FINISHED_SHOWN = 5;
// Design README: finished sprints 10 at a time.
export const FINISHED_PAGE = 10;
// The most one request may ask for.
const MAX_PAGE = 200;

function shownLine(shown, total, q) {
  const what = q ? ` matching “${q}”` : "";
  if (shown >= total) return `Showing all ${total}${what}, newest first`;
  return `Showing ${shown} of ${total}${what}, newest first`;
}

function finished(projectId, options) {
  return { statuses: [SPRINT_STATUSES.completed], order: "recent", ...options };
}

// The widths are the sprint queue's (SprintQueue.jsx), so that one list's
// columns stand under the other's.
const columnsOf = (header) => [
  {
    key: "sprint",
    header,
    render: (sprint) => (
      <CellLine>
        <Link className="row-link" href={paths.sprint(sprint.id)} title={sprint.title}>
          {sprint.title}
        </Link>
      </CellLine>
    ),
  },
  { key: "tasks", header: "Tasks", numeric: true, className: "sprints__tasks", render: (sprint) => describeTaskCounts(sprint.task_counts) },
  {
    key: "spend",
    header: "Spend",
    numeric: true,
    className: "sprints__spend",
    render: (sprint) => <Spend amount={sprint.totals?.total_cost_usd} where="row" />,
  },
  { key: "finished", phone: "end", header: "Finished", numeric: true, className: "sprints__date", render: (sprint) => formatDay(sprint.completed_at) },
];

function FinishedTable({ sprints, header = "Sprint" }) {
  return <Table caption="Finished sprints" columns={columnsOf(header)} rows={sprints} className="sprints sprints--finished" />;
}

/** Every finished sprint, newest first: filtered and paged on the server. */
export function FinishedList({ projectId }) {
  const [filter, setFilter] = useState("");
  const trimmed = filter.trim();
  const [q, setQ] = useState(trimmed);
  useEffect(() => {
    if (!trimmed) {
      setQ("");
      return undefined;
    }
    const timer = setTimeout(() => setQ(trimmed), 200);
    return () => clearTimeout(timer);
  }, [trimmed]);
  const list = usePagedList(
    ["finished-sprints", projectId, q],
    (client, options) => listProjectSprints(client, projectId, finished(projectId, { q, ...options })),
    { pageSize: FINISHED_PAGE },
  );
  return (
    <>
      <ControlLine>
        <Field
          label="Filter finished sprints"
          hideLabel
          type="search"
          placeholder="Filter by number or title"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          className="control-line__filter"
        />
        {list.items && list.total > 0 ? <p className="quiet">{shownLine(list.items.length, list.total, q)}</p> : null}
      </ControlLine>
      <Section label="Finished sprints">
        {list.error ? (
          <p className="notice notice--error" role="alert">
            {list.error}
          </p>
        ) : null}
        {list.items && list.items.length === 0 ? (
          <p className="empty">{q ? `No finished sprint matches “${q}”.` : "No sprint has finished yet."}</p>
        ) : null}
        {list.items && list.items.length > 0 ? <FinishedTable sprints={list.items} /> : null}
        <ListPager
          more={`Show ${Math.min(FINISHED_PAGE, (list.total ?? 0) - (list.items?.length ?? 0))} more`}
          loading={list.loadingMore}
          hasMore={list.hasMore}
          expanded={list.expanded}
          onMore={() => list.loadMore()}
          onFewer={list.collapse}
        >
          {(list.total ?? 0) - (list.items?.length ?? 0) > FINISHED_PAGE ? (
            <Button
              variant="ghost"
              className="expander"
              disabled={list.loadingMore}
              onClick={() => list.loadMore(Math.min(list.total - list.items.length, MAX_PAGE))}
            >
              <Caret />
              Show all {list.total}
            </Button>
          ) : null}
        </ListPager>
      </Section>
    </>
  );
}

/**
 * The finished sprints on the project's page: the latest few under the queue,
 * and the way to all of them, where they are filtered and paged.
 */
export function FinishedSprints({ projectId, revision }) {
  const latest = useResource(["finished-sprints-shown", projectId], (client, options) =>
    listProjectSprints(client, projectId, finished(projectId, { limit: FINISHED_SHOWN, ...options })),
  );
  const reload = latest.reload;
  useEffect(() => {
    if (revision) reload();
  }, [revision, reload]);

  if (latest.error) {
    return (
      <p className="notice notice--error" role="alert">
        {latest.error}
      </p>
    );
  }
  if (!latest.data) return null;
  const { total, items } = latest.data;
  if (total === 0) return <p className="empty">No sprint has finished yet.</p>;
  return (
    <div className="finished">
      <FinishedTable sprints={items} header="Finished sprints" />
      <Link className="finished__all" href={paths.projectFinishedSprints(projectId)}>
        {total === 1 ? "The finished sprint" : `All ${total} finished sprints`}
        <Caret direction="right" />
      </Link>
    </div>
  );
}

import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Section } from "../../ui/Section";
import { Spend } from "../../ui/Spend";
import { Status } from "../../ui/Status";
import { CellLine, Table } from "../../ui/Table";
import { formatDay } from "../../ui/format";
import { SprintProgress } from "../shared/progress";

const COLUMNS = [
  {
    key: "sprint",
    phone: "main",
    header: "Sprint",
    fill: true,
    render: (sprint) => (
      <div className="cell-stack">
        <CellLine>
          <Link className="row-link" href={paths.sprint(sprint.id)} title={sprint.title}>
            {sprint.title}
          </Link>
        </CellLine>
        <CellLine className="cell-under">
          <span className="cell-line__text">
            <SprintProgress counts={sprint.task_counts} />
          </span>
        </CellLine>
      </div>
    ),
  },
  {
    // Ready to finish once its every task is done or cancelled (ADR-0037).
    key: "state",
    phone: "end",
    header: "State",
    render: (sprint) => (sprint.ready_to_finish ? <Status tone="attention">Ready to finish</Status> : <Status tone="running">Active</Status>),
  },
  { key: "spend", header: "Spend", numeric: true, render: (sprint) => <Spend amount={sprint.totals?.total_cost_usd} where="row" quiet /> },
  {
    key: "started",
    header: "Started",
    numeric: true,
    render: (sprint) => (sprint.started_at ? <Figures quiet>since {formatDay(sprint.started_at)}</Figures> : ""),
  },
];

/** The sprint under way, in the list of every sprint; one line says that there is none. */
export function ActiveSprint({ sprints }) {
  return (
    <Section title="Active sprint">
      {sprints.length ? <Table caption="Active sprint" columns={COLUMNS} rows={sprints} hideHeader className="sprints" /> : <p className="empty">No sprint is active.</p>}
    </Section>
  );
}

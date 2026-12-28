import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Spend } from "../../ui/Spend";
import { CellLine, Table } from "../../ui/Table";
import { formatNear, plural } from "../../ui/format";
import { SprintProgress } from "../shared/progress";
import { WorkStatus } from "../shared/WorkStatus";

/** The project's sprint and how far it is; without one, what is planned and what its backlog has. */
function SprintCell({ project: p }) {
  const sprint = p.active_sprint;
  return (
    <div className="cell-stack">
      <CellLine title>
        {sprint ? (
          <Link className="row-link" href={paths.sprint(sprint.id)} title={sprint.title}>
            {sprint.title}
          </Link>
        ) : (
          <Link className="row-link quiet" href={paths.projectSprints(p.id)}>
            {p.planned_sprints ? `${plural(p.planned_sprints, "sprint")} planned` : "Nothing planned"}
          </Link>
        )}
      </CellLine>
      <CellLine className="cell-under">
        <span className="cell-line__text">
          {sprint ? <SprintProgress counts={sprint.task_counts} running={p.work?.running} /> : `No sprint, ${plural(p.backlog, "task")} in the backlog`}
        </span>
      </CellLine>
    </div>
  );
}

const COLUMNS = [
  {
    key: "project",
    phone: "main",
    header: "Project",
    track: "minmax(var(--project-name-width), max-content)",
    render: (p) => (
      <Link className="row-link" href={paths.project(p.id)}>
        {p.name}
      </Link>
    ),
  },
  { key: "sprint", phone: "rest", header: "Active sprint", track: "minmax(var(--column-min-width), var(--project-sprint-width))", className: "projects__sprint", render: (p) => <SprintCell project={p} /> },
  // What the project's work is doing now: its active sprint's status line (ADR-0043).
  { key: "work", phone: "beside", header: "Work", track: "minmax(auto, var(--project-work-width))", render: (p) => <WorkStatus work={p.work} /> },
  {
    key: "spend",
    header: "Sprint spend",
    numeric: true,
    track: "minmax(var(--column-figure-width), 0.6fr)",
    render: (p) => (p.active_sprint ? <Spend amount={p.active_sprint.spend_usd} where="row" quiet /> : ""),
  },
  {
    key: "last",
    phone: "end",
    header: "Last activity",
    numeric: true,
    track: "minmax(var(--column-figure-width), 1fr)",
    render: (p) => (p.last_activity_at ? <Figures quiet>{formatNear(p.last_activity_at)}</Figures> : ""),
  },
];

/** The projects, each with its sprint and how far it is in two lines (docs/design/look/10-workspace.html). */
export function ProjectsTable({ projects, placeholder }) {
  if (placeholder) return <Table caption="Projects" columns={COLUMNS} hideHeader placeholderRows={3} />;
  if (!projects) return null;
  if (projects.length === 0) return <p className="empty">No projects yet.</p>;
  return <Table caption="Projects" columns={COLUMNS} rows={projects} hideHeader className="projects" />;
}

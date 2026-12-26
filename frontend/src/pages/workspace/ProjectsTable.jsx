import React, { useState } from "react";

import { useNarrow } from "../../app/frame";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";
import { CellLine, Table } from "../../ui/Table";
import { DetailsList } from "../../ui/WithDetails";
import { formatWhen } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { milestoneSentence } from "../shared/milestones";
import { TaskCounts } from "../shared/TaskCounts";
import { WorkStatus } from "../shared/WorkStatus";

/** Two lines of one cell, the second quieter: what the first is known by. */
function Pair({ children, under }) {
  return (
    <div className="cell-stack">
      <CellLine>{children}</CellLine>
      {under ? <CellLine className="quiet">{under}</CellLine> : null}
    </div>
  );
}

const ProjectLink = ({ project }) => (
  <Link className="row-link row-link--strong" href={paths.project(project.id)} title={project.name}>
    {project.name}
  </Link>
);

const Location = ({ project }) =>
  project.repo_path ? (
    <Mono className="cell-line__text" title={project.repo_path}>
      {project.repo_path}
    </Mono>
  ) : null;

const plannedWording = (count) => (count > 0 ? `${count} planned` : "nothing planned");

const SprintLink = ({ sprint }) => (
  <Link className="row-link" href={paths.sprint(sprint.id)} title={sprint.title}>
    {sprint.title}
  </Link>
);

const NoSprint = ({ planned }) => <span className="quiet">None, {plannedWording(planned)}</span>;

const NeedsYouCount = ({ project }) => <span className={project.needs_you > 0 ? "attention" : "quiet"}>{project.needs_you}</span>;

const BacklogLink = ({ project }) => (
  <Link className="row-link" href={paths.projectBacklog(project.id)} aria-label={`${project.name} backlog, ${project.backlog}`}>
    {project.backlog}
  </Link>
);

/** The project's latest milestone, in words, leading to its sprint when it has one. */
function LastChange({ milestone }) {
  const said = milestoneSentence(milestone);
  return milestone.sprint_id ? (
    <Link className="row-link" href={paths.sprint(milestone.sprint_id)} title={said}>
      {said}
    </Link>
  ) : (
    <span className="cell-line__text" title={said}>
      {said}
    </span>
  );
}

const COLUMNS = [
  {
    key: "project",
    header: "Project",
    className: "projects__project",
    render: (p) => (
      <Pair
        under={
          <>
            <Location project={p} />
            {p.default_branch ? <Mono>{p.default_branch}</Mono> : null}
          </>
        }
      >
        <ProjectLink project={p} />
      </Pair>
    ),
  },
  {
    key: "sprint",
    header: "Active sprint",
    render: (p) =>
      p.active_sprint ? (
        <Pair
          under={
            <span className="cell-line__text">
              <TaskCounts counts={p.active_sprint.task_counts} />
            </span>
          }
        >
          <SprintLink sprint={p.active_sprint} />
        </Pair>
      ) : (
        <NoSprint planned={p.planned_sprints} />
      ),
  },
  // What the project's work is doing now: its active sprint's status line (ADR-0043).
  { key: "work", header: "Work", className: "projects__work", render: (p) => <WorkStatus work={p.work} /> },
  { key: "needs-you", header: "Needs you", numeric: true, className: "projects__needs", render: (p) => <NeedsYouCount project={p} /> },
  { key: "backlog", header: "Backlog", numeric: true, className: "projects__backlog", render: (p) => <BacklogLink project={p} /> },
  {
    key: "spend",
    header: "Sprint spend",
    numeric: true,
    className: "projects__spend",
    render: (p) => (p.active_sprint ? <Spend amount={p.active_sprint.spend_usd} where="row" quiet /> : null),
  },
  {
    key: "last",
    header: "Last change",
    numeric: true,
    className: "projects__last",
    render: (p) =>
      p.latest_milestone ? (
        <Pair under={<LastChange milestone={p.latest_milestone} />}>
          <span className="quiet">{formatWhen(p.latest_milestone.at)}</span>
        </Pair>
      ) : (
        <span className="quiet">nothing yet</span>
      ),
  },
];

/** On a phone, what the two lines of a project's row have no room for. */
function ProjectFacts({ project: p }) {
  const sprint = p.active_sprint;
  return (
    <DetailsList
      rows={[
        p.repo_path ? { key: "location", term: "Location", value: <Mono>{p.repo_path}</Mono> } : null,
        p.default_branch ? { key: "branch", term: "Branch", value: <Mono>{p.default_branch}</Mono> } : null,
        sprint ? { key: "tasks", term: "Tasks", value: <TaskCounts counts={sprint.task_counts} /> } : null,
        sprint ? { key: "spend", term: "Sprint spend", value: <Spend amount={sprint.spend_usd} /> } : null,
        { key: "needs-you", term: "Needs you", value: <NeedsYouCount project={p} /> },
        { key: "backlog", term: "Backlog", value: <BacklogLink project={p} /> },
        {
          key: "last",
          term: "Last change",
          value: p.latest_milestone ? (
            <>
              <LastChange milestone={p.latest_milestone} /> <span className="quiet">{formatWhen(p.latest_milestone.at)}</span>
            </>
          ) : (
            "nothing yet"
          ),
        },
      ]}
    />
  );
}

/** At phone width a row is two lines and opens to the rest. */
function PhoneProjects({ projects }) {
  const [open, setOpen] = useState(() => new Set());
  const toggle = (id) =>
    setOpen((before) => {
      const after = new Set(before);
      if (!after.delete(id)) after.add(id);
      return after;
    });
  const columns = [
    { key: "project", header: "Project", phone: "main", render: (p) => <ProjectLink project={p} /> },
    { key: "work", header: "Work", phone: "beside", render: (p) => <WorkStatus work={p.work} /> },
    {
      key: "sprint",
      header: "Active sprint",
      className: "projects__sprint-line",
      render: (p) => (p.active_sprint ? <SprintLink sprint={p.active_sprint} /> : <NoSprint planned={p.planned_sprints} />),
    },
    {
      key: "more",
      header: "More",
      phone: "end",
      className: "projects__more",
      render: (p) => (
        <Button
          variant="ghost"
          small
          iconOnly
          icon={open.has(p.id) ? "chevron-up" : "chevron-down"}
          aria-expanded={open.has(p.id)}
          aria-label={`More about ${p.name}`}
          onClick={() => toggle(p.id)}
        />
      ),
    },
  ];
  return (
    <Table
      caption="Projects"
      columns={columns}
      rows={projects}
      isExpanded={(p) => open.has(p.id)}
      renderExpanded={(p) => <ProjectFacts project={p} />}
    />
  );
}

/**
 * The projects as a list (docs/design/look/10-workspace.html). Each cell keeps
 * under it what the drawing has no room for: where the project is, how its
 * sprint stands, what the last change was.
 */
export function ProjectsTable({ projects, placeholder }) {
  const narrow = useNarrow();
  if (placeholder) {
    return <Table caption="Projects" columns={COLUMNS} placeholderRows={3} />;
  }
  if (!projects) return null;
  if (projects.length === 0) {
    return (
      <p className="empty">
        No projects yet. Add one to give Foreman a repository to work in.
      </p>
    );
  }
  return narrow ? <PhoneProjects projects={projects} /> : <Table caption="Projects" columns={COLUMNS} rows={projects} className="projects" />;
}

import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Section } from "../../ui/Section";
import { Spend } from "../../ui/Spend";
import { CellLine, Table } from "../../ui/Table";
import { formatNear, plural } from "../../ui/format";
import { SprintProgress } from "../shared/progress";
import { SprintHoldControls } from "../shared/SprintHoldControls";
import { WorkBlock } from "../shared/WorkBlock";
import { WorkStatus } from "../shared/WorkStatus";

/** Whether a project works: a step of one of its tasks runs now. */
const works = (project) => Boolean(project.active_sprint?.running_tasks?.length);

/** "Active 10:42": when something last happened in a project. */
const lastActivity = (project) => (project.last_activity_at ? `Active ${formatNear(project.last_activity_at)}` : "");

/** Whether its running tasks say all there is of its state: anything held, or no worker, is said beside its name. */
const plainlyWorking = ({ work }) => work?.state === "working" && !work.no_worker && !work.paused;

/** A project that works: its sprint, how far it is, and the tasks that run. What their agents say is on its own page. */
function WorkingProject({ project, onChanged }) {
  const { active_sprint: sprint, work } = project;
  return (
    <WorkBlock
      title={project.name}
      href={paths.project(project.id)}
      about={
        <p>
          <Link className="row-link" href={paths.sprint(sprint.id)}>
            {sprint.title}
          </Link>
        </p>
      }
      figures={
        <>
          <span>
            <SprintProgress counts={sprint.task_counts} running={sprint.running_tasks.length} />
          </span>
          <Spend amount={sprint.spend_usd} where="row" />
          <span>{lastActivity(project)}</span>
        </>
      }
      actions={
        <>
          {plainlyWorking(project) ? null : <WorkStatus work={work} />}
          <SprintHoldControls sprintId={sprint.id} sprintTitle={sprint.title} work={work} menu={false} onChanged={onChanged} />
        </>
      }
      tasks={sprint.running_tasks}
      engine={project.engine}
    />
  );
}

/** What there is of a project whose work does not run: its sprint and how far it is or, without one, what its backlog has. */
function Idle({ project }) {
  const { active_sprint: sprint } = project;
  return (
    <div className="cell-stack">
      <CellLine>
        <Link className="row-link" href={paths.project(project.id)}>
          {project.name}
        </Link>
        {sprint ? (
          <WorkStatus work={project.work} />
        ) : (
          <span className="quiet">{project.planned_sprints ? `${plural(project.planned_sprints, "sprint")} planned` : "Nothing planned"}</span>
        )}
      </CellLine>
      <p className="cell-under">
        {sprint ? (
          <>
            <Link className="row-link" href={paths.sprint(sprint.id)}>
              {sprint.title}
            </Link>
            , <SprintProgress counts={sprint.task_counts} running={project.work?.running} />
          </>
        ) : (
          `${project.backlog ? plural(project.backlog, "task") : "Nothing"} in the backlog`
        )}
      </p>
    </div>
  );
}

const COLUMNS = [
  { key: "project", phone: "main", header: "Project", fill: true, render: (project) => <Idle project={project} /> },
  { key: "spend", header: "Sprint spend", numeric: true, render: (project) => <Spend amount={project.active_sprint?.spend_usd} where="row" quiet /> },
  { key: "last", phone: "end", header: "Last activity", numeric: true, render: (project) => <Figures quiet>{lastActivity(project)}</Figures> },
];

/** Where the projects will be, while they are read. */
export function ProjectsLoading() {
  return (
    <Section label="Projects">
      <Table caption="Projects" columns={COLUMNS} hideHeader placeholderRows={3} />
    </Section>
  );
}

/** The projects (docs/design/look/10-workspace.html): each that works, then those that do not run in one list. */
export function Projects({ projects, onChanged }) {
  const idle = projects.filter((project) => !works(project));
  return (
    <>
      {projects.filter(works).map((project) => (
        <WorkingProject key={project.id} project={project} onChanged={onChanged} />
      ))}
      {idle.length ? (
        <Section title="Not running" count={idle.length}>
          <Table caption="Projects that do not run" columns={COLUMNS} rows={idle} hideHeader />
        </Section>
      ) : null}
      {projects.length ? null : (
        <Section label="Projects">
          <p className="empty">No projects yet.</p>
        </Section>
      )}
    </>
  );
}

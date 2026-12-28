import React, { useCallback, useState } from "react";

import { useResource } from "../../api/useResource";
import { SPRINT_STATUSES } from "../../api/sprints";
import { getWorkspace } from "../../api/workspace";

import { BacklogTab } from "./BacklogTab";
import { FindingsTab } from "./FindingsTab";
import { ActiveSprint } from "./ActiveSprint";
import { BranchGroup } from "./BranchGroup";
import { FinishedList, FinishedSprints } from "./FinishedSprints";
import { NotesTab } from "./NotesTab";
import { ProjectActivity } from "./ProjectActivity";
import { ProjectResource, ProjectResources } from "./ProjectResources";
import { ProjectLayout } from "./ProjectLayout";
import { PlannedSprints } from "./PlannedSprints";
import { TasksUnderWay } from "./TasksUnderWay";
import { MachinesGroup } from "../shared/MachinesGroup";
import { ProjectNeedsYou } from "../shared/NeedsYou";
import { NoProjectPage } from "../status/NoProjectPage";
import { Page } from "../../ui/Page";
import { Tabs } from "../../ui/Tabs";
import { PageHead } from "../../ui/PageHead";
import { WithDetails } from "../../ui/WithDetails";
import { paths } from "../../app/paths";

import "../../styles/project.css";

const isActive = (sprint) => sprint.status === SPRINT_STATUSES.active;

/**
 * /dashboard/projects/{id}: the project's Overview
 * (docs/design/look/01-project.html): the tasks under way, the next sprints and
 * the last finished ones; beside them what waits for the person, who works for
 * the project and whether its default branch passes its tests.
 */
export function ProjectPage({ params }) {
  const { projectId } = params;
  return (
    <ProjectLayout projectId={projectId} title="Overview" work>
      {({ revision, queue, project, changed }) => {
        const sprints = queue.data?.items ?? [];
        const active = sprints.filter(isActive);
        return (
          <WithDetails
            label="Needs you, machines and tests"
            first={<ProjectNeedsYou projectId={projectId} empty="Nothing needs you." onChanged={changed} />}
            details={
              <>
                <MachinesGroup title="Working for this project" projectId={projectId} resources={paths.projectResources(projectId)} />
                <BranchGroup projectId={projectId} />
              </>
            }
          >
            {active.map((sprint) => (
              <TasksUnderWay key={sprint.id} sprint={sprint} engine={project?.engine} revision={revision} />
            ))}
            {queue.data && !active.length ? <ActiveSprint sprints={active} /> : null}
            {queue.data ? <PlannedSprints projectId={projectId} planned={sprints.filter((sprint) => !isActive(sprint))} /> : null}
            <FinishedSprints projectId={projectId} revision={revision} />
          </WithDetails>
        );
      }}
    </ProjectLayout>
  );
}

/**
 * /dashboard/projects/{id}/sprints: every sprint, the active one, those planned
 * and the finished ones with their filter. The bar leads here while no sprint is
 * active, and the Overview's All does always; its old address for the finished
 * ones shows it too.
 */
export function ProjectSprintsPage({ params }) {
  const { projectId } = params;
  return (
    <ProjectLayout projectId={projectId} title="Sprints">
      {({ queue, project }) => {
        const sprints = queue.data?.items ?? [];
        return (
          <>
            {queue.data ? (
              <>
                <ActiveSprint sprints={sprints.filter(isActive)} work={project?.work} />
                <PlannedSprints projectId={projectId} planned={sprints.filter((sprint) => !isActive(sprint))} />
              </>
            ) : null}
            <FinishedList projectId={projectId} />
          </>
        );
      }}
    </ProjectLayout>
  );
}

function useNoProject(projectId) {
  const { data } = useResource(["workspace"], getWorkspace);
  return Boolean(data) && !data.projects.some((entry) => entry.id === projectId);
}

/** /dashboard/projects/{id}/activity: what happened in the project, a page of its own. */
export function ProjectActivityPage({ params }) {
  if (useNoProject(params.projectId)) return <NoProjectPage projectId={params.projectId} />;
  return <ProjectActivity projectId={params.projectId} />;
}

/** /dashboard/projects/{id}/resources: what its steps share, who holds it and who waits. */
export function ProjectResourcesPage({ params }) {
  if (useNoProject(params.projectId)) return <NoProjectPage projectId={params.projectId} />;
  return <ProjectResources projectId={params.projectId} />;
}

/** /dashboard/projects/{id}/resources/{name}: one of them, with the notes about it. */
export function ProjectResourcePage({ params }) {
  if (useNoProject(params.projectId)) return <NoProjectPage projectId={params.projectId} />;
  return <ProjectResource projectId={params.projectId} name={params.resourceName} />;
}

/**
 * /dashboard/projects/{id}/backlog: the backlog, a page of its own below the
 * project, the way a sprint is. It holds the project's tasks that are in no
 * sprint; it is not a tab of the project page.
 */
export function ProjectBacklogPage({ params, routeName = "project-backlog" }) {
  const workspace = useResource(["workspace"], getWorkspace);
  const [revision, setRevision] = useState(0);
  const reloadWorkspace = workspace.reload;
  const changed = useCallback(() => {
    reloadWorkspace();
    setRevision((value) => value + 1);
  }, [reloadWorkspace]);
  const project = workspace.data?.projects.find((entry) => entry.id === params.projectId) ?? null;
  const tabLine = (controls) => (
    <Tabs
      label="Backlog, findings and notes"
      controls={controls}
      items={[
        { href: paths.projectBacklog(params.projectId), label: "Backlog", count: project?.backlog },
        { href: paths.projectFindings(params.projectId), label: "Findings", count: project?.open_findings },
        // Only what waits is counted, so none is said by no figure.
        { href: paths.projectNotes(params.projectId), label: "Notes", count: project?.notes_to_decide || null, attention: true },
      ]}
    />
  );
  return (
    <Page>
      <PageHead title="Backlog" />
      {routeName === "project-notes" ? (
        <NotesTab projectId={params.projectId} projects={workspace.data?.projects ?? []} tabLine={tabLine} />
      ) : routeName === "project-findings" ? (
        <FindingsTab projectId={params.projectId} revision={revision} onChanged={changed} tabLine={tabLine} />
      ) : (
        <BacklogTab projectId={params.projectId} revision={revision} onChanged={changed} tabLine={tabLine} />
      )}
    </Page>
  );
}

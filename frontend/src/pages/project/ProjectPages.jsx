import React, { useCallback, useState } from "react";

import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";

import { BacklogTab } from "./BacklogTab";
import { FindingsTab } from "./FindingsTab";
import { FinishedList } from "./FinishedSprints";
import { NotesTab } from "./NotesTab";
import { ProjectActivity } from "./ProjectActivity";
import { ProjectResource, ProjectResources } from "./ProjectResources";
import { ProjectLayout } from "./ProjectLayout";
import { NeedsYou } from "../shared/NeedsYou";
import { SprintQueue } from "./SprintQueue";
import { NoProjectPage } from "../status/NoProjectPage";
import { Page } from "../../ui/Page";
import { Tabs } from "../../ui/Tabs";
import { PageHead } from "../../ui/PageHead";
import { paths } from "../../app/paths";

import "../../styles/lists.css";
import "../../styles/project.css";

/** /dashboard/projects/{id}: the project's Overview, what waits for the person and its sprints. */
export function ProjectPage({ params }) {
  return (
    <ProjectLayout projectId={params.projectId} title="Overview" work>
      {({ revision, queue, changed }) => (
        <>
          <NeedsYou projectId={params.projectId} empty="Nothing needs you in this project." onChanged={changed} />
          <SprintQueue projectId={params.projectId} revision={revision} queue={queue} />
        </>
      )}
    </ProjectLayout>
  );
}

/** /dashboard/projects/{id}/sprints: the sprints alone, which a sprint's path leads back to. */
export function ProjectSprintsPage({ params }) {
  return (
    <ProjectLayout projectId={params.projectId} title="Sprints">
      {({ revision, queue }) => (
        <SprintQueue projectId={params.projectId} revision={revision} queue={queue} title="Active and planned" />
      )}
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

/** /dashboard/projects/{id}/finished-sprints: the whole list, of which the project's page has the latest. */
export function FinishedSprintsPage({ params }) {
  if (useNoProject(params.projectId)) return <NoProjectPage projectId={params.projectId} />;
  return (
    <Page>
      <PageHead title="Finished sprints" />
      <FinishedList projectId={params.projectId} />
    </Page>
  );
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

import React, { useCallback, useEffect, useState } from "react";

import { useResource } from "../../api/useResource";
import { listSprintQueue, SPRINT_STATUSES } from "../../api/sprints";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { useNavigate } from "../../app/router";
import { Page } from "../../ui/Page";
import { PageHead } from "../../ui/PageHead";
import { Section } from "../../ui/Section";
import { Tabs } from "../../ui/Tabs";
import { WithDetails } from "../../ui/WithDetails";
import { NeedsYou } from "../shared/NeedsYou";
import { DayLimit } from "../shared/DayLimit";
import { UnusableDefinitions } from "../shared/UnusableDefinitions";
import { WorkStatus } from "../shared/WorkStatus";
import { NoProjectPage } from "../status/NoProjectPage";
import { BacklogTab } from "./BacklogTab";
import { CurrentSprint } from "./CurrentSprint";
import { FindingsTab } from "./FindingsTab";
import { FinishedList, FinishedSprints } from "./FinishedSprints";
import { PlannedSprints } from "./PlannedSprints";
import { ProjectActivity } from "./ProjectActivity";
import { ProjectGroup } from "./ProjectGroup";
import { ProjectWorkControls } from "./ProjectWorkControls";
import { UsageWaits } from "./UsageWaits";

import "../../styles/project.css";

const isActive = (sprint) => sprint.status === SPRINT_STATUSES.active;

/**
 * /dashboard/projects/{id}: the project's page, its Sprints
 * (docs/design/look/01-project.html): what waits for the person, the sprint
 * under way with the tasks that run, and beside them the next sprints, the last
 * finished ones and what is around the work. The top bar has the work's state and
 * its controls (ADR-0043).
 */
export function ProjectPage({ params }) {
  const { projectId } = params;
  const workspace = useResource(["workspace"], getWorkspace);
  // Grows whenever something changed the project (a hold, an approval), so what is shown is read again.
  const [revision, setRevision] = useState(0);
  const reloadWorkspace = workspace.reload;
  const changed = useCallback(() => {
    reloadWorkspace();
    setRevision((value) => value + 1);
  }, [reloadWorkspace]);

  const queue = useResource(["sprint-queue", projectId], (client, options) => listSprintQueue(client, projectId, options));
  const reloadQueue = queue.reload;
  useEffect(() => {
    if (revision) reloadQueue();
  }, [revision, reloadQueue]);

  const project = workspace.data?.projects.find((entry) => entry.id === projectId) ?? null;
  if (workspace.data && !project) return <NoProjectPage projectId={projectId} />;

  const sprints = queue.data?.items ?? [];
  const active = sprints.filter(isActive);
  return (
    <Page>
      <PageHead
        title="Sprints"
        state={project ? <WorkStatus work={project.work} /> : null}
        actions={project ? <ProjectWorkControls project={project} onChanged={changed} /> : null}
      />
      {[workspace.error, queue.error].filter(Boolean).map((words) => (
        <p key={words} className="notice notice--error" role="alert">
          {words}
        </p>
      ))}
      <WithDetails
        label="Other sprints and the project"
        wide
        details={
          <>
            {queue.data ? <PlannedSprints projectId={projectId} planned={sprints.filter((sprint) => !isActive(sprint))} /> : null}
            <FinishedSprints projectId={projectId} revision={revision} />
            <ProjectGroup projectId={projectId} />
          </>
        }
      >
        <NeedsYou projectId={projectId} onChanged={changed} />
        {project?.usage_waits?.length || project?.work?.unusable || project?.work?.day_limit ? (
          <Section title="What holds the work">
            <UsageWaits projectId={projectId} waits={project.usage_waits} onChanged={changed} />
            <UnusableDefinitions projectId={projectId} unusable={project.work?.unusable} />
            <DayLimit spent={project.work?.day_limit} />
          </Section>
        ) : null}
        {active.map((sprint) => (
          <CurrentSprint key={sprint.id} sprint={sprint} engine={project?.engine} work={project?.work} revision={revision} />
        ))}
        {queue.data && !active.length ? (
          <Section title="Current sprint">
            <p className="empty">No sprint is active.</p>
          </Section>
        ) : null}
      </WithDetails>
    </Page>
  );
}

/** /dashboard/projects/{id}/finished-sprints: every finished sprint, a page inside Sprints. */
export function ProjectFinishedPage({ params }) {
  const { projectId } = params;
  if (useNoProject(projectId)) return <NoProjectPage projectId={projectId} />;
  return (
    <Page>
      <PageHead title="Finished sprints" />
      <FinishedList projectId={projectId} />
    </Page>
  );
}

/** /dashboard/projects/{id}/sprints, where every sprint was listed until 2026-12-29: the project's page has them. */
export function ProjectSprintsMoved({ params }) {
  const navigate = useNavigate();
  const place = paths.project(params.projectId);
  useEffect(() => navigate(place, { replace: true }), [navigate, place]);
  return null;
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
      label="Backlog"
      controls={controls}
      items={[
        { href: paths.projectBacklog(params.projectId), label: "Tasks", count: project?.backlog, waiting: project?.requests_to_answer },
        { href: paths.projectFindings(params.projectId), label: "Findings", count: project?.open_findings, waiting: project?.findings_to_decide },
      ]}
    />
  );
  return (
    <Page>
      <PageHead title="Backlog" />
      {routeName === "project-findings" ? (
        <FindingsTab projectId={params.projectId} revision={revision} onChanged={changed} tabLine={tabLine} />
      ) : (
        <BacklogTab projectId={params.projectId} revision={revision} onChanged={changed} tabLine={tabLine} />
      )}
    </Page>
  );
}

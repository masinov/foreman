import React, { useCallback, useEffect, useState } from "react";

import { useResource } from "../../api/useResource";
import { listSprintQueue } from "../../api/sprints";
import { getWorkspace } from "../../api/workspace";
import { Page } from "../../ui/Page";
import { PageHead } from "../../ui/PageHead";
import { Section } from "../../ui/Section";
import { UnusableDefinitions } from "../shared/UnusableDefinitions";
import { WorkStatus } from "../shared/WorkStatus";
import { NoProjectPage } from "../status/NoProjectPage";
import { ProjectWorkControls } from "./ProjectWorkControls";
import { UsageWaits } from "./UsageWaits";

import "../../styles/project.css";

/**
 * The frame of the project's Overview and of its Sprints. With `work` the head
 * has the work's status and its controls (ADR-0043), and over the sections
 * stand a spent usage window the worker waits for and what keeps the project
 * from running. `children({ revision, queue, project, changed })` is what follows;
 * `revision` grows whenever something changed the project (a hold, an
 * approval), so what is shown can be read again.
 */
export function ProjectLayout({ projectId, title, work = false, children }) {
  const workspace = useResource(["workspace"], getWorkspace);
  const [revision, setRevision] = useState(0);
  const reloadWorkspace = workspace.reload;
  const changed = useCallback(() => {
    reloadWorkspace();
    setRevision((value) => value + 1);
  }, [reloadWorkspace]);

  const queue = useResource(["sprint-queue", projectId], (client, options) =>
    listSprintQueue(client, projectId, options),
  );
  const reloadQueue = queue.reload;
  useEffect(() => {
    if (revision) reloadQueue();
  }, [revision, reloadQueue]);

  const project = workspace.data?.projects.find((entry) => entry.id === projectId) ?? null;
  if (workspace.data && !project) return <NoProjectPage projectId={projectId} />;

  const shown = work ? project : null;
  return (
    <Page className="project">
      <PageHead
        title={title}
        state={shown ? <WorkStatus work={shown.work} /> : null}
        actions={shown ? <ProjectWorkControls project={shown} onChanged={changed} /> : null}
      />
      {workspace.error ? (
        <p className="notice notice--error" role="alert">
          {workspace.error}
        </p>
      ) : null}
      {queue.error ? (
        <p className="notice notice--error" role="alert">
          {queue.error}
        </p>
      ) : null}
      {shown?.usage_waits?.length || shown?.work?.unusable ? (
        <Section label="What holds the work">
          <UsageWaits projectId={projectId} waits={shown.usage_waits} onChanged={changed} />
          <UnusableDefinitions projectId={projectId} unusable={shown.work?.unusable} />
        </Section>
      ) : null}
      {children({ revision, queue, project, changed })}
    </Page>
  );
}

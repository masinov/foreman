import React, { useCallback, useEffect, useState } from "react";

import { useResource } from "../../api/useResource";
import { listSprintQueue } from "../../api/sprints";
import { getWorkspace } from "../../api/workspace";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { TitleBlock } from "../../ui/TitleBlock";
import { NeedsYou } from "../shared/NeedsYou";
import { NoProjectPage } from "../status/NoProjectPage";
import { WorkRow } from "./WorkRow";

import "../../styles/lists.css";
import "../../styles/project.css";

function Title({ project, actions }) {
  // Where the project lives, which branch it lands on, how it works: each
  // with the icon that says which is which.
  const facts = project
    ? [
      project.repo_path ? { key: "folder", icon: "folder", value: <Mono>{project.repo_path}</Mono> } : null,
      project.default_branch ? { key: "branch", icon: "branch", value: <Mono>{project.default_branch}</Mono> } : null,
      project.workflow_id ? { key: "workflow", value: `${project.workflow_id} workflow` } : null,
    ]
    : [];
  return <TitleBlock title={project?.name ?? "\u00a0"} facts={facts} actions={actions} />;
}

/**
 * Everything above the sprints on the project's page
 * (docs/design/navigation-draft/01): title row, the work's status and
 * controls, Needs you. `actions` are the page's own, at the title's right;
 * `children(revision, queue)` is what follows;
 * `revision` grows whenever something changed the project (a hold, an
 * approval), so what is shown can be read again.
 */
export function ProjectLayout({ projectId, actions = null, children }) {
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

  return (
    <Page className="project">
      <Title project={project} actions={actions} />
      {workspace.error ? (
        <p className="notice notice--error" role="alert">
          {workspace.error}
        </p>
      ) : null}
      <WorkRow projectId={projectId} project={project} onChanged={changed} />
      <NeedsYou
        projectId={projectId}
        empty="Nothing needs you in this project. When a task waits for a decision, it appears here."
        onChanged={changed}
      />
      {children(revision, queue)}
    </Page>
  );
}

import React, { useCallback, useEffect, useState } from "react";

import { useResource } from "../../api/useResource";
import { listSprintQueue } from "../../api/sprints";
import { getWorkspace } from "../../api/workspace";
import { Icon } from "../../ui/Icon";
import { Mono } from "../../ui/Mono";
import { NeedsYou } from "../shared/NeedsYou";
import { NoProjectPage } from "../status/NoProjectPage";
import { WorkRow } from "./WorkRow";

import "../../styles/lists.css";
import "../../styles/project.css";

function TitleRow({ project }) {
  // Where the project lives, which branch it lands on, how it works: each
  // with the icon that says which is which.
  const facts = project
    ? [
        project.repo_path ? { icon: "folder", text: project.repo_path } : null,
        project.default_branch ? { icon: "branch", text: project.default_branch } : null,
        project.workflow_id ? { icon: null, text: `${project.workflow_id} workflow` } : null,
      ].filter(Boolean)
    : [];
  return (
    <div className="project__title-row">
      <div className="project__title">
        <h1 className="page-title">{project?.name ?? "\u00a0"}</h1>
        {facts.length ? (
          <Mono quiet className="facts">
            {facts.map((fact, index) => (
              <React.Fragment key={fact.text}>
                {index > 0 ? " · " : null}
                <span className="facts__item">
                  {fact.icon ? <Icon name={fact.icon} /> : null}
                  {fact.text}
                </span>
              </React.Fragment>
            ))}
          </Mono>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Everything above the sprints on the project's page
 * (docs/design/navigation-draft/01): title row, the work's status and
 * controls, Needs you. `children(revision, queue)` is what follows;
 * `revision` grows whenever something changed the project (a hold, an
 * approval), so what is shown can be read again.
 */
export function ProjectLayout({ projectId, children }) {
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
    <div className="project">
      <div className="project__head">
        <TitleRow project={project} />
        {workspace.error ? (
          <p className="notice notice--error" role="alert">
            {workspace.error}
          </p>
        ) : null}
        <WorkRow projectId={projectId} project={project} onChanged={changed} />
      </div>
      <NeedsYou
        projectId={projectId}
        empty="Nothing needs you in this project. When a task waits for a decision, it appears here."
        onChanged={changed}
      />
      {children(revision, queue)}
    </div>
  );
}

import React from "react";

import { paths } from "../../app/paths";
import { SprintHoldControls } from "../shared/SprintHoldControls";
import { StartWorker } from "../shared/StartWorker";

/**
 * What may be done with the project's work (ADR-0043), in the top bar of its
 * Overview: its active sprint's controls, the same as the sprint page's, for a
 * project has no hold of its own. "Start worker" is there only when no worker
 * runs the project. What the whole workspace's block holds is let go there.
 */
export function ProjectWorkControls({ project, onChanged }) {
  const sprint = project.active_sprint ?? null;
  const { work } = project;
  const heldByAll = work?.state === "blocked" && work.scope === "workspace";
  return (
    <SprintHoldControls
      sprintId={sprint?.id}
      sprintTitle={sprint?.title}
      work={work}
      more={heldByAll ? [{ key: "workspace", label: "Unblock on Projects", href: paths.workspace() }] : []}
      onChanged={onChanged}
    >
      {work?.no_worker ? <StartWorker projectId={project.id} onChanged={onChanged} /> : null}
    </SprintHoldControls>
  );
}

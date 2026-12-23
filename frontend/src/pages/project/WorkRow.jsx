import React from "react";

import { SprintHoldControls } from "../shared/SprintHoldControls";
import { StartWorker } from "../shared/StartWorker";
import { UnusableDefinitions } from "../shared/UnusableDefinitions";
import { WorkStatus } from "../shared/WorkStatus";
import { UsageWaits } from "./UsageWaits";

/**
 * The project's work (ADR-0043): its active sprint's status line and the
 * sprint's controls, the same as the sprint page's. A project has no hold of
 * its own. "Start worker" appears only when no worker runs the project. A
 * spent usage window its worker waits for is a line below, with "Try again";
 * so is a stored role or workflow that keeps the project from running.
 */
export function WorkRow({ projectId, project, onChanged }) {
  const sprint = project?.active_sprint ?? null;
  const work = project?.work ?? null;
  if (!project) return null;
  return (
    <section className="work" aria-labelledby="work-title">
      <h2 className="work__label" id="work-title">
        Work
      </h2>
      <div className="work__state">
        <WorkStatus work={work} />
      </div>
      <SprintHoldControls sprintId={sprint?.id} sprintTitle={sprint?.title} work={work} onChanged={onChanged} />
      {work?.no_worker ? <StartWorker projectId={projectId} onChanged={onChanged} /> : null}
      <UsageWaits projectId={projectId} waits={project.usage_waits} onChanged={onChanged} />
      <UnusableDefinitions projectId={projectId} unusable={work?.unusable} />
    </section>
  );
}

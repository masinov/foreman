import React, { useCallback, useState } from "react";

import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";

import { ActivityTab } from "./ActivityTab";
import { BacklogTab } from "./BacklogTab";
import { FindingsTab } from "./FindingsTab";
import { ProjectLayout } from "./ProjectLayout";
import { SprintsTab } from "./SprintsTab";
import { Tabs } from "../../ui/Tabs";
import { paths } from "../../app/paths";

/**
 * /dashboard/projects/{id} (the Sprints tab) and its /activity: one page. The
 * head, the engine row and Needs you stay as they are when the tab changes.
 */
export function ProjectPage({ params, routeName }) {
  return (
    <ProjectLayout projectId={params.projectId}>
      {(revision, changed, { tabLine, queue }) =>
        routeName === "project-activity" ? (
          <ActivityTab projectId={params.projectId} tabLine={tabLine} />
        ) : (
          <SprintsTab projectId={params.projectId} revision={revision} tabLine={tabLine} queue={queue} />
        )
      }
    </ProjectLayout>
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
      label="Backlog and findings"
      controls={controls}
      items={[
        { href: paths.projectBacklog(params.projectId), label: "Backlog", count: project?.backlog },
        { href: paths.projectFindings(params.projectId), label: "Findings", count: project?.open_findings },
      ]}
    />
  );
  return (
    <div className="backlog-page">
      <div className="backlog-page__head">
        <h1 className="page-title">Backlog</h1>
      </div>
      {routeName === "project-findings" ? (
        <FindingsTab projectId={params.projectId} revision={revision} onChanged={changed} tabLine={tabLine} />
      ) : (
        <BacklogTab projectId={params.projectId} revision={revision} onChanged={changed} tabLine={tabLine} />
      )}
    </div>
  );
}

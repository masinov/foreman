import React, { useState } from "react";

import { listActivity, RECENT_PARTS } from "../../api/activity";
import { useDataRefresh } from "../../api/ApiProvider";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { useNavigate } from "../../app/router";
import { Button } from "../../ui/Button";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { PageHead } from "../../ui/PageHead";
import { Status } from "../../ui/Status";
import { WithDetails } from "../../ui/WithDetails";
import { ActivityFeed } from "../shared/ActivityFeed";
import { MachinesGroup } from "../shared/MachinesGroup";
import { NeedsYou } from "../shared/NeedsYou";
import { workspaceWorkWords } from "../shared/workWords";
import { AddProjectDialog } from "./AddProjectDialog";
import { ProjectsTable } from "./ProjectsTable";
import { SpendGroup } from "./SpendGroup";
import { WorkspaceHoldControls } from "./WorkspaceHoldControls";

import "../../styles/workspace.css";

// How much of what happened the workspace shows. Each project's Activity has
// the rest.
export const RECENT_SHOWN = 10;

/**
 * The workspace: the only page that spans projects
 * (docs/design/look/10-workspace.html).
 */
export function WorkspacePage() {
  const { refresh } = useDataRefresh();
  const workspace = useResource(["workspace"], getWorkspace);
  const recent = useResource(["activity", "workspace"], (client, options) =>
    listActivity(client, { parts: RECENT_PARTS, limit: RECENT_SHOWN, count: false, ...options }),
  );
  const placeholder = useDelayedFlag(workspace.loading && !workspace.data);
  const recentPlaceholder = useDelayedFlag(recent.loading && !recent.data);
  const [adding, setAdding] = useState(false);
  const navigate = useNavigate();
  const block = workspace.data?.block ?? null;
  const work = workspaceWorkWords(workspace.data?.projects ?? [], block);
  // Pause, Stop, Resume and Block of every project are an administrator's
  // (ADR-0050): the server says whether the reader may, and the controls it
  // would refuse are not offered.
  const holdsAll = Boolean(workspace.data?.canHoldAll);

  return (
    <Page className="workspace">
      <PageHead title="Projects" state={workspace.data?.projects.length ? <Status tone={work.tone}>{work.text}</Status> : null} />
      <WithDetails
        label="Machines and spend"
        details={
          <>
            {/* The machines' page is an administrator's. */}
            <MachinesGroup title="Machines" resources={holdsAll ? paths.machines() : null} />
            <SpendGroup />
          </>
        }
      >
        <NeedsYou empty="Nothing needs you." onChanged={refresh} />
        <Section
          id="projects-title"
          title="Projects"
          count={workspace.data?.projects.length}
          actions={
            <WorkspaceHoldControls allowed={holdsAll} projects={workspace.data?.projects} block={block} onChanged={refresh}>
              <Button icon="plus" onClick={() => setAdding(true)}>
                Add project
              </Button>
            </WorkspaceHoldControls>
          }
        >
          {workspace.error ? (
            <p className="notice notice--error" role="alert">
              {workspace.error}
            </p>
          ) : null}
          <ProjectsTable projects={workspace.data ? workspace.data.projects : null} placeholder={placeholder} />
        </Section>
        <Section id="recent-title" title="Recent">
          {recent.error ? (
            <p className="notice notice--error" role="alert">
              {recent.error}
            </p>
          ) : null}
          {recentPlaceholder ? <ActivityFeed caption="Recent" showProject placeholderRows={3} /> : null}
          {recent.data?.items.length === 0 ? <p className="empty">Nothing has happened yet.</p> : null}
          {recent.data?.items.length ? <ActivityFeed caption="Recent" items={recent.data.items} showProject /> : null}
        </Section>
      </WithDetails>
      <AddProjectDialog
        open={adding}
        onClose={() => setAdding(false)}
        onAdded={(project) => {
          setAdding(false);
          workspace.reload();
          if (project?.id) navigate(paths.project(project.id));
        }}
      />
    </Page>
  );
}

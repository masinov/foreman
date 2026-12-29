import React, { useState } from "react";

import { useDataRefresh } from "../../api/ApiProvider";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { useNavigate } from "../../app/router";
import { Button } from "../../ui/Button";
import { Page } from "../../ui/Page";
import { PageHead } from "../../ui/PageHead";
import { WithDetails } from "../../ui/WithDetails";
import { MachinesGroup } from "../shared/MachinesGroup";
import { NeedsYou } from "../shared/NeedsYou";
import { StateWord } from "../shared/WorkStatus";
import { workspaceWorkWords } from "../shared/workWords";
import { AddProjectDialog } from "./AddProjectDialog";
import { Projects, ProjectsLoading } from "./Projects";
import { RecentGroup } from "./RecentGroup";
import { SpendGroup } from "./SpendGroup";
import { WorkspaceHoldControls } from "./WorkspaceHoldControls";

import "../../styles/workspace.css";

/**
 * The workspace: the only page that spans projects
 * (docs/design/look/10-workspace.html). What waits for the person, each project
 * that works, those that do not run, and beside them the machines, the spend and
 * what happened last.
 */
export function WorkspacePage() {
  const { refresh } = useDataRefresh();
  const workspace = useResource(["workspace"], getWorkspace);
  const [adding, setAdding] = useState(false);
  const navigate = useNavigate();
  const loading = useDelayedFlag(workspace.loading && !workspace.data);
  const block = workspace.data?.block ?? null;
  const projects = workspace.data?.projects ?? null;
  const work = workspaceWorkWords(projects ?? [], block);
  // Pause, Stop, Resume and Block of every project are an administrator's
  // (ADR-0050): the server says whether the reader may, and the controls it
  // would refuse are not offered.
  const holdsAll = Boolean(workspace.data?.canHoldAll);

  return (
    <Page>
      <PageHead
        title="Projects"
        state={projects?.length ? <StateWord tone={work.tone} text={work.text} detail={work.detail} /> : null}
        actions={
          <WorkspaceHoldControls allowed={holdsAll} projects={projects} block={block} onChanged={refresh}>
            <Button icon="plus" onClick={() => setAdding(true)}>
              Add project
            </Button>
          </WorkspaceHoldControls>
        }
      />
      {workspace.error ? (
        <p className="notice notice--error" role="alert">
          {workspace.error}
        </p>
      ) : null}
      <WithDetails
        label="Machines, spend and recent activity"
        wide
        details={
          <>
            {/* The machines' page is an administrator's. */}
            <MachinesGroup resources={holdsAll ? paths.machines() : null} />
            <SpendGroup />
            <RecentGroup />
          </>
        }
      >
        <NeedsYou onChanged={refresh} />
        {projects ? <Projects projects={projects} onChanged={refresh} /> : null}
        {loading ? <ProjectsLoading /> : null}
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

import React, { useEffect, useState } from "react";

import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link, useNavigate } from "../../app/router";
import { Mono } from "../../ui/Mono";
import { Tabs } from "../../ui/Tabs";
import { ConfirmDialog } from "../workspaceSettings/ConfirmDialog";
import { GeneralTab } from "./GeneralTab";
import { PeopleTab } from "./PeopleTab";
import { RolesTab } from "./RolesTab";
import { WorkflowTab } from "./WorkflowTab";

import "../../styles/lists.css";
import "../../styles/settings.css";

/**
 * Project settings is a page of its own, not a tab of the project: a title,
 * its tabs, and nothing of the project page's head (no engine row, no
 * Needs you). The engine and manager are in the top bar.
 */
function SettingsLayout({ projectId, onBeforeNavigate = null, children }) {
  const workspace = useResource(["workspace"], getWorkspace);
  const project = workspace.data?.projects.find((entry) => entry.id === projectId) ?? null;
  if (workspace.data && !project) {
    return (
      <div className="status-page">
        <h1 className="page-title">There is no project {projectId}</h1>
        <p className="status-page__text">
          It may have been removed, or the address is wrong.{" "}
          <Link className="status-page__link" href={paths.workspace()}>
            Go to the workspace
          </Link>
        </p>
      </div>
    );
  }
  return (
    <div className="settings-page">
      <div className="settings-page__title">
        <h1 className="page-title">Project settings</h1>
        {project ? <Mono quiet>{[project.name, project.repo_path].filter(Boolean).join(" · ")}</Mono> : null}
      </div>
      {workspace.error ? (
        <p className="notice notice--error" role="alert">
          {workspace.error}
        </p>
      ) : null}
      <Tabs
        label="Project settings"
        onBeforeNavigate={onBeforeNavigate}
        items={[
          { href: paths.projectSettings(projectId), label: "General" },
          { href: paths.projectSettingsWorkflow(projectId), label: "Workflow" },
          { href: paths.projectSettingsRoles(projectId), label: "Roles" },
          { href: paths.projectSettingsPeople(projectId), label: "People" },
        ]}
      />
      <div className="settings-page__tab">{children}</div>
    </div>
  );
}

// The tab each of the settings' addresses shows.
const TABS = {
  "project-settings": GeneralTab,
  "project-settings-workflow": WorkflowTab,
  "project-settings-roles": RolesTab,
  "project-settings-people": PeopleTab,
};

/**
 * /dashboard/projects/{id}/settings and its /workflow, /roles and /people: one page.
 * The head and the tab bar stay as they are when the tab changes.
 */
export function ProjectSettingsPage({ params, routeName }) {
  const [generalDirty, setGeneralDirty] = useState(false);
  const [pendingHref, setPendingHref] = useState(null);
  const navigate = useNavigate();

  useEffect(() => {
    if (routeName !== "project-settings") {
      setGeneralDirty(false);
      setPendingHref(null);
    }
  }, [routeName]);

  const Tab = TABS[routeName] ?? GeneralTab;
  const tabProps = routeName === "project-settings" ? { onDirtyChange: setGeneralDirty } : {};
  const onBeforeNavigate = (href) => {
    if (routeName === "project-settings" && generalDirty) {
      setPendingHref(href);
      return false;
    }
    return true;
  };

  return (
    <SettingsLayout projectId={params.projectId} onBeforeNavigate={onBeforeNavigate}>
      <Tab projectId={params.projectId} {...tabProps} />
      <ConfirmDialog
        open={Boolean(pendingHref)}
        title="Discard unsaved settings?"
        description="You have unsaved changes on General. Switching tabs discards them."
        confirmLabel="Discard changes"
        cancelLabel="Keep editing"
        onConfirm={() => {
          const next = pendingHref;
          setPendingHref(null);
          setGeneralDirty(false);
          navigate(next);
        }}
        onClose={() => setPendingHref(null)}
      />
    </SettingsLayout>
  );
}

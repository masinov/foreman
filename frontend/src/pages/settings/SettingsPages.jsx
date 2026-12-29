import React, { useEffect, useState } from "react";

import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { useNavigate, useRoute } from "../../app/router";
import { Page } from "../../ui/Page";
import { Tabs, TabSlot } from "../../ui/Tabs";
import { PageHead } from "../../ui/PageHead";
import { NoProjectPage } from "../status/NoProjectPage";
import { ConfirmDialog } from "../workspaceSettings/ConfirmDialog";
import { GeneralTab } from "./GeneralTab";
import { NotesTab } from "./NotesTab";
import { PeopleTab } from "./PeopleTab";
import { RolesTab } from "./RolesTab";
import { WorkflowTab } from "./WorkflowTab";

import "../../styles/lists.css";
import "../../styles/settings.css";

/**
 * Project settings is a page of its own, not a tab of the project: a title
 * and its tabs, and nothing of the project page's (no work, no Needs you).
 */
function SettingsLayout({ projectId, onBeforeNavigate = null, children }) {
  // Where the open tab puts its own button (TabControls).
  const [slot, setSlot] = useState(null);
  const workspace = useResource(["workspace"], getWorkspace);
  const project = workspace.data?.projects.find((entry) => entry.id === projectId) ?? null;
  if (workspace.data && !project) return <NoProjectPage projectId={projectId} />;
  return (
    <Page className="settings-page">
      <PageHead title="Settings" />
      {workspace.error ? (
        <p className="notice notice--error" role="alert">
          {workspace.error}
        </p>
      ) : null}
      <Tabs
        label="Project settings"
        slot={setSlot}
        onBeforeNavigate={onBeforeNavigate}
        items={[
          { href: paths.projectSettings(projectId), label: "General" },
          { href: paths.projectSettingsWorkflow(projectId), label: "Workflow" },
          { href: paths.projectSettingsRoles(projectId), label: "Roles" },
          { href: paths.projectSettingsPeople(projectId), label: "People" },
          { href: paths.projectNotes(projectId), label: "Notes", waiting: project?.notes_to_decide },
        ]}
      />
      <TabSlot.Provider value={slot}>
        <Page>{children}</Page>
      </TabSlot.Provider>
    </Page>
  );
}

// The tab each of the settings' addresses shows.
const TABS = {
  "project-settings": GeneralTab,
  "project-settings-workflow": WorkflowTab,
  "project-settings-roles": RolesTab,
  "project-settings-people": PeopleTab,
  "project-settings-notes": NotesTab,
};

/**
 * /dashboard/projects/{id}/settings and its /workflow, /roles, /people and /notes: one page.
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

/** /dashboard/projects/{id}/notes, where the notes were: their tab's address takes its place, at the same note. */
export function ProjectNotesMoved({ params }) {
  const navigate = useNavigate();
  const note = useRoute().query.get("note");
  const place = note ? paths.projectNote(params.projectId, note) : paths.projectNotes(params.projectId);
  useEffect(() => navigate(place, { replace: true }), [navigate, place]);
  return null;
}

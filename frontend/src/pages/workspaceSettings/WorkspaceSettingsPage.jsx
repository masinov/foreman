import React from "react";

import { getSession } from "../../api/access";
import { useResource } from "../../api/useResource";
import { AccessSection } from "./AccessSection";
import { ChannelsSection } from "./ChannelsSection";
import { DefinitionsSection } from "./DefinitionsSection";
import { MachineSection } from "./MachineSection";
import { OwnTokensSection } from "./OwnTokensSection";
import { PeopleSection } from "./PeopleSection";
import { RunnersSection } from "./RunnersSection";

import "../../styles/settings.css";
import "../../styles/workspaceSettings.css";

/**
 * Workspace settings (docs/design/dashboard-v7/15-workspace-settings.html):
 * what is shared by every project and by the people and systems around them.
 * Creating and editing workflows and roles is not here; their files are.
 * Accounts are an administrator's to manage (ADR-0050), so only one sees
 * People. Every person has their own tokens, for a script and for the
 * command line.
 */
export function WorkspaceSettingsPage() {
  const session = useResource(["session"], getSession);
  return (
    <div className="workspace-settings">
      <h1 className="page-title">Workspace settings</h1>
      <DefinitionsSection />
      <AccessSection />
      {session.data?.is_administrator ? <PeopleSection /> : null}
      <OwnTokensSection />
      <ChannelsSection />
      <RunnersSection />
      <MachineSection />
    </div>
  );
}

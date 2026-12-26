import React from "react";

import { Page } from "../../ui/Page";
import { TitleBlock } from "../../ui/TitleBlock";
import { AccessSection } from "./AccessSection";
import { ChannelsSection } from "./ChannelsSection";
import { MachineSection } from "./MachineSection";
import { OwnTokensSection } from "./OwnTokensSection";
import { RunnersSection } from "./RunnersSection";

import "../../styles/settings.css";
import "../../styles/workspaceSettings.css";

/**
 * Workspace settings (docs/design/dashboard-v7/15-workspace-settings.html):
 * the systems around the projects, and the person's own tokens, for a script
 * and for the command line. The shared workflows and roles, and the accounts,
 * are pages of their own in the bar.
 */
export function WorkspaceSettingsPage() {
  return (
    <Page className="workspace-settings">
      <TitleBlock title="Workspace settings" />
      <AccessSection />
      <OwnTokensSection />
      <ChannelsSection />
      <RunnersSection />
      <MachineSection />
    </Page>
  );
}

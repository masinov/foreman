import React from "react";

import { Page } from "../../ui/Page";
import { PageHead } from "../../ui/PageHead";
import { AccessSection } from "./AccessSection";
import { ChannelsSection } from "./ChannelsSection";
import { AccountAndMachine } from "./AccountAndMachine";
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
      <PageHead title="Settings" />
      <AccessSection />
      <OwnTokensSection />
      <ChannelsSection />
      <RunnersSection />
      <AccountAndMachine />
    </Page>
  );
}

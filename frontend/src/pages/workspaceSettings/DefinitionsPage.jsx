import React from "react";

import { Page } from "../../ui/Page";
import { TitleBlock } from "../../ui/TitleBlock";
import { RolesTab } from "../settings/RolesTab";
import { WorkflowsList } from "./WorkflowsList";

import "../../styles/settings.css";
import "../../styles/workspaceSettings.css";

/**
 * /dashboard/roles-and-workflows: the workspace's workflows and roles, edited
 * with the editors a project has. A change reaches every project that keeps no
 * version of its own (ADR-0024, amendment of 2026-11-16).
 */
export function DefinitionsPage() {
  return (
    <Page className="workspace-settings">
      <TitleBlock title="Roles and workflows" />
      <WorkflowsList />
      <RolesTab />
    </Page>
  );
}

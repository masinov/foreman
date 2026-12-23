import React from "react";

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
    <div className="workspace-settings">
      <h1 className="page-title">Roles and workflows</h1>
      <WorkflowsList />
      <RolesTab />
    </div>
  );
}

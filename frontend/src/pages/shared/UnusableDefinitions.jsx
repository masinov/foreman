import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";

const SETTINGS = {
  role: { words: "Open the roles", href: paths.projectSettingsRoles },
  workflow: { words: "Open the workflow", href: paths.projectSettingsWorkflow },
};

/**
 * The stored roles and workflows that keep the project from running anything:
 * the engine's one message, and the settings page where each is corrected.
 */
export function UnusableDefinitions({ projectId, unusable }) {
  if (!unusable) return null;
  const kinds = [...new Set(unusable.definitions.map((entry) => entry.kind))].filter((kind) => SETTINGS[kind]);
  return (
    <p className="notice notice--error unusable" role="status">
      {unusable.message}
      {kinds.map((kind) => (
        <React.Fragment key={kind}>
          {" "}
          <Link className="wf-link" href={SETTINGS[kind].href(projectId)}>
            {SETTINGS[kind].words}
          </Link>
        </React.Fragment>
      ))}
    </p>
  );
}

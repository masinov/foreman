import React from "react";

import { Mono } from "../../ui/Mono";

/**
 * What the author of a saved workflow should know, and Foreman did not
 * refuse: on the page above the workflows, so it stays after the editor has
 * closed on a save.
 */
export function WorkflowWarnings({ workflows }) {
  return (workflows ?? []).flatMap((workflow) =>
    (workflow.warnings ?? []).map((warning) => (
      <p key={`${workflow.id} ${warning}`} className="notice">
        <span className="attention">Warning</span> for {workflow.name} <Mono quiet>{workflow.id}</Mono>: {warning}
      </p>
    )),
  );
}

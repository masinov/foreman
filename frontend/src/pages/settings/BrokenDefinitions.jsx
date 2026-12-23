import React, { useState } from "react";

import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Table } from "../../ui/Table";
import { DefinitionDialog } from "./DefinitionDialog";

/**
 * The stored roles (or workflows) that do not load, each with why and its
 * text to correct. Nothing runs for a project with one, so it is on the page
 * above the ones that work; it has no form, since its fields cannot be read.
 */
export function BrokenDefinitions({ kind, projectId = null, broken, canEdit, onSaved }) {
  const rows = (broken ?? []).filter((entry) => entry.kind === kind);
  const [editing, setEditing] = useState(null);
  const edited = rows.find((entry) => entry.id === editing) ?? null;
  if (!rows.length) return null;
  const title = kind === "role" ? "Roles that cannot be used" : "Workflows that cannot be used";
  return (
    <section className={projectId ? "settings-section" : "settings-block"} aria-labelledby={`broken-${kind}s`}>
      <SectionHeading id={`broken-${kind}s`} title={title} />
      <Table
        caption={title}
        rows={rows}
        columns={[
          { key: "id", header: kind === "role" ? "Role" : "Workflow", render: (row) => <Mono>{row.id}</Mono> },
          { key: "reason", header: "Why", className: "definition__reason", render: (row) => row.reason },
          ...(canEdit
            ? [
                {
                  key: "open",
                  header: <span className="visually-hidden">Actions</span>,
                  className: "settings-block__action",
                  render: (row) => (
                    <Button inRow variant="quiet" aria-label={`Correct ${kind} ${row.id}`} onClick={() => setEditing(row.id)}>
                      Correct
                    </Button>
                  ),
                },
              ]
            : []),
        ]}
      />
      {edited ? (
        <DefinitionDialog
          open
          kind={kind}
          projectId={projectId}
          definition={edited}
          textOnly
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            onSaved();
          }}
        />
      ) : null}
    </section>
  );
}

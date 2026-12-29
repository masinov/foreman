import React, { useState } from "react";

import { getProjectDefinitions } from "../../api/definitions";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Section } from "../../ui/Section";
import { TabControls } from "../../ui/Tabs";
import { Table } from "../../ui/Table";
import { BrokenDefinitions } from "./BrokenDefinitions";
import { BACKEND_NAMES, endsWords, originWords, toolsWords } from "./definitionWords";
import { RoleEditor } from "./RoleEditor";
import { BLANK, StartFrom } from "./StartFrom";
import { OWNERS_ONLY, useCanEditDefinitions } from "./useCanChangeProject";

/**
 * /dashboard/projects/{id}/settings/roles: the roles this project runs with.
 * With no project it is the workspace's roles, the defaults for every project.
 */
export function RolesTab({ projectId = null }) {
  const ORIGIN = originWords(projectId);
  const definitions = useResource(["project-definitions", projectId], (client, options) =>
    getProjectDefinitions(client, projectId, options),
  );
  const [editing, setEditing] = useState(null);
  const [starting, setStarting] = useState(false);
  const canEdit = useCanEditDefinitions(projectId);

  if (definitions.error && !definitions.data) {
    return (
      <p className="notice notice--error" role="alert">
        {definitions.error}
      </p>
    );
  }
  if (!definitions.data) return <p className="notice">Loading the roles…</p>;

  const { roles, vocabulary, blank, broken } = definitions.data;
  const edited = !editing ? null : editing.id === BLANK ? blank.role : roles.find((role) => role.id === editing.id);

  const newRole = canEdit ? (
    <Button icon="plus" onClick={() => setStarting(true)}>
      New role
    </Button>
  ) : null;
  // In a project's Settings the open tab says that these are the roles.
  const heading = projectId ? { label: "Roles" } : { id: "workspace-roles", title: "Roles", count: roles.length, actions: newRole };

  return (
    <>
      <BrokenDefinitions kind="role" projectId={projectId} broken={broken} canEdit={canEdit} onSaved={definitions.reload} />
      {projectId ? <TabControls>{newRole}</TabControls> : null}
      <Section {...heading}>
        {canEdit || !projectId ? null : <p className="notice">{OWNERS_ONLY}</p>}
        <Table
          caption="Roles"
          rows={roles}
          columns={[
            {
              key: "role",
              header: "Role",
              className: "definition__nowrap",
              render: (role) => (
                <>
                  <span className="row-subject definition__name">{role.name}</span>
                  {ORIGIN[role.origin] ? <span className="quiet"> {ORIGIN[role.origin]}</span> : null}
                </>
              ),
            },
            {
              key: "model",
              header: "Model",
              track: "minmax(max-content, auto)",
              className: "definition__nowrap secondary",
              render: (role) =>
                (role.models?.length ? role.models.join(", then ") : role.model) || (projectId ? "Project default" : "Each project's default"),
            },
            { key: "tools", phone: "opened", header: "Tools", className: "secondary", render: (role) => toolsWords(role.tools) },
            { key: "ends", phone: "opened", header: "Ends with", className: "secondary", render: endsWords },
            {
              key: "used",
              phone: "opened",
              header: "Used by",
              track: "minmax(var(--column-list-width), var(--column-text-width))",
              className: "secondary",
              render: (role) =>
                role.used_by.length ? role.used_by.join(", ") : <span className="quiet">No workflow</span>,
            },
            { key: "backend", header: "Runs on", track: "minmax(max-content, auto)", className: "definition__nowrap secondary", render: (role) => BACKEND_NAMES[role.backend] ?? role.backend },
            ...(canEdit
              ? [
                {
                  key: "open",
                  header: <span className="visually-hidden">Actions</span>,
                  actions: true,
                  render: (role) => (
                    <Button aria-label={`Edit role ${role.name}`} onClick={() => setEditing({ id: role.id })}>
                        Edit
                    </Button>
                  ),
                },
              ]
              : []),
          ]}
        />
      </Section>
      <StartFrom
        open={starting}
        kind="role"
        items={roles}
        onClose={() => setStarting(false)}
        onChosen={(id) => {
          setStarting(false);
          setEditing({ id, isNew: true });
        }}
      />
      <RoleEditor
        open={Boolean(edited)}
        projectId={projectId}
        role={edited}
        isNew={Boolean(editing?.isNew)}
        vocabulary={vocabulary}
        existingIds={roles.map((entry) => entry.id)}
        onClose={() => setEditing(null)}
        onSaved={() => {
          setEditing(null);
          definitions.reload();
        }}
      />
    </>
  );
}

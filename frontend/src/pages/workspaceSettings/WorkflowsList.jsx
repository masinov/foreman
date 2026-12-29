import React, { useState } from "react";

import { getSession } from "../../api/access";
import { getProjectDefinitions } from "../../api/definitions";
import { listWorkflows } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Section } from "../../ui/Section";
import { NEAR, Table } from "../../ui/Table";
import { plural } from "../../ui/format";
import { BrokenDefinitions } from "../settings/BrokenDefinitions";
import { DEFAULT_ORIGIN } from "../settings/definitionWords";
import { BLANK, StartFrom } from "../settings/StartFrom";
import { ADMINISTRATORS_ONLY } from "../settings/useCanChangeProject";
import { WorkflowEditor } from "../settings/WorkflowEditor";
import { WorkflowWarnings } from "../settings/WorkflowWarnings";
import { WorkflowDrawing } from "../workflow/WorkflowDrawing";
import { mergeRequirements } from "../workflow/drawingWords";
import { RequirementsTable, StepsTable } from "../workflow/WorkflowTables";

/** One shared workflow, drawn as a project's Settings draw its own, with its steps in words. */
function Drawn({ id }) {
  const described = useResource(["workflows"], listWorkflows);
  const workflow = described.data?.find((entry) => entry.id === id) ?? null;
  if (!workflow) {
    if (described.error) {
      return (
        <p className="notice notice--error" role="alert">
          {described.error}
        </p>
      );
    }
    return <p className="notice">{described.data ? "This workflow cannot be drawn: it is not in use or does not load." : "Loading the workflow…"}</p>;
  }
  return (
    <div className="wf-page">
      <WorkflowDrawing workflow={workflow} label={`The workflow ${workflow.id}`} />
      <StepsTable workflow={workflow} />
      {mergeRequirements(workflow).length ? (
        <div>
          <h3 className="section-heading__title">What the merge requires</h3>
          <RequirementsTable workflow={workflow} />
        </div>
      ) : null}
    </div>
  );
}

/** The workspace's workflows: the ones every project can use, each editable. */
export function WorkflowsList() {
  const definitions = useResource(["project-definitions", null], (client, options) =>
    getProjectDefinitions(client, null, options),
  );
  const [editing, setEditing] = useState(null);
  const [starting, setStarting] = useState(false);
  const [drawn, setDrawn] = useState(null);
  // The workspace's workflows and roles are an administrator's to change (ADR-0050).
  const session = useResource(["session"], getSession);
  const canEdit = Boolean(session.data?.is_administrator);

  if (definitions.error && !definitions.data) {
    return (
      <p className="notice notice--error" role="alert">
        {definitions.error}
      </p>
    );
  }
  if (!definitions.data) return <p className="notice">Loading the workflows…</p>;

  const { workflows, vocabulary, blank, broken } = definitions.data;
  const edited = !editing
    ? null
    : editing.id === BLANK
      ? blank.workflow
      : workflows.find((workflow) => workflow.id === editing.id);

  return (
    <>
      <BrokenDefinitions kind="workflow" broken={broken} canEdit={canEdit} onSaved={definitions.reload} />
      <Section
        id="workspace-workflows"
        title="Workflows"
        count={workflows.length}
        actions={canEdit ? <Button icon="plus" onClick={() => setStarting(true)}>New workflow</Button> : null}
      >
        {session.data && !canEdit ? <p className="notice">{ADMINISTRATORS_ONLY}</p> : null}
        <WorkflowWarnings workflows={workflows} />
        <Table
          caption="Workflows"
          rows={workflows}
          isExpanded={(workflow) => drawn === workflow.id}
          renderExpanded={(workflow) => <Drawn id={workflow.id} />}
          columns={[
            {
              key: "workflow",
              header: "Workflow",
              wraps: true,
              render: (workflow) => (
                <>
                  <span className="row-subject">{workflow.name}</span> <span className="quiet">{workflow.id}</span>
                  {DEFAULT_ORIGIN[workflow.origin] ? (
                    <span className="quiet"> {DEFAULT_ORIGIN[workflow.origin]}</span>
                  ) : null}
                </>
              ),
            },
            {
              key: "steps",
              header: "Steps",
              track: NEAR,
              className: "definition__nowrap",
              render: (workflow) => (
                <Button
                  variant="ghost"
                  className="expander"
                  aria-expanded={drawn === workflow.id}
                  aria-label={`${plural(workflow.steps.length, "step")} of ${workflow.name}`}
                  onClick={() => setDrawn(drawn === workflow.id ? null : workflow.id)}
                >
                  <Caret direction={drawn === workflow.id ? "up" : "down"} />
                  {plural(workflow.steps.length, "step")}
                </Button>
              ),
            },
            {
              key: "used",
              phone: "rest",
              header: "Used by",
              className: "secondary",
              render: (workflow) =>
                workflow.used_by.length ? workflow.used_by.join(", ") : <span className="quiet">No project</span>,
            },
            ...(canEdit
              ? [
                  {
                    key: "open",
                    header: <span className="visually-hidden">Actions</span>,
                    actions: true,
                    render: (workflow) => (
                      <Button
                        aria-label={`Edit workflow ${workflow.name}`}
                        onClick={() => setEditing({ id: workflow.id })}
                      >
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
        kind="workflow"
        items={workflows}
        onClose={() => setStarting(false)}
        onChosen={(id) => {
          setStarting(false);
          setEditing({ id, isNew: true });
        }}
      />
      <WorkflowEditor
        open={Boolean(edited)}
        projectId={null}
        workflow={edited}
        isNew={Boolean(editing?.isNew)}
        vocabulary={vocabulary}
        onClose={() => setEditing(null)}
        onSaved={() => {
          setEditing(null);
          definitions.reload();
        }}
      />
    </>
  );
}

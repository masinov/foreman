import React, { useState } from "react";

import { getProjectDefinitions } from "../../api/definitions";
import { getProjectSettings, getProjectWorkflow } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Table } from "../../ui/Table";
import { ChangeWorkflowDialog } from "./ChangeWorkflowDialog";
import { ORIGIN } from "./definitionWords";
import { decider } from "./settingsWords";
import { BLANK, StartFrom } from "./StartFrom";
import { WorkflowEditor } from "./WorkflowEditor";
import { OWNERS_ONLY, useCanChangeProject } from "./useCanChangeProject";
import { REQUIREMENT_SOURCES, stepRows } from "./workflowWords";

function How({ how }) {
  return (
    <>
      {how.text}
      {how.model !== undefined ? how.model ? <Mono>{how.model}</Mono> : how.fallback : null}
    </>
  );
}

function Steps({ rows }) {
  return (
    <Table
      caption="Steps of the workflow"
      rows={rows}
      columns={[
        { key: "step", header: "Step", render: (row) => row.label },
        { key: "by", header: "Done by", render: (row) => row.doneBy },
        { key: "how", header: "How", render: (row) => (
            <>
              <How how={row.how} />
              {row.limits.map((line) => (
                <p key={line} className="workflow__line">
                  {line}
                </p>
              ))}
            </>
          ),
        },
        {
          key: "moves",
          header: "Moves on when",
          render: (row) => (row.final ? <span className="setting-row__none">The last step</span> : row.movesOn),
        },
        {
          key: "otherwise",
          header: "Otherwise",
          render: (row) =>
            row.otherwise.map((line) => (
              <p key={line} className="workflow__line">
                {line}
              </p>
            )),
        },
      ]}
    />
  );
}

function Requirements({ workflow }) {
  if (workflow.requirements.length === 0) {
    return (
      <p className="notice">
        This workflow has no test or review step, so finishing a task needs neither.
      </p>
    );
  }
  return (
    <Table
      caption="What finishing requires"
      rows={workflow.requirements}
      columns={[
        { key: "needs", header: "To finish, a task needs", render: (row) => row.text },
        { key: "kind", header: "Kind", render: (row) => REQUIREMENT_SOURCES[row.kind]?.kind ?? row.kind },
        { key: "source", header: "Where it comes from", render: (row) => REQUIREMENT_SOURCES[row.kind]?.source ?? "" },
      ]}
    />
  );
}

const BACKEND_NAMES = { claude_code: "Claude Code", codex: "Codex" };

function roleModels(role) {
  const list = role.model_ladder?.length ? role.model_ladder : role.model ? [role.model] : [];
  if (!list.length) return "Project default";
  return list.map((model, index) => (
    <React.Fragment key={model}>
      {index > 0 ? " → " : null}
      <Mono>{model}</Mono>
    </React.Fragment>
  ));
}

function Roles({ roles }) {
  return (
    <Table
      caption="Roles in this workflow"
      rows={roles}
      columns={[
        { key: "role", header: "Role", render: (row) => row.name },
        { key: "does", header: "What it does", render: (row) => row.description },
        { key: "on", header: "Runs on", render: (row) => BACKEND_NAMES[row.backend] ?? <Mono>{row.backend}</Mono> },
        { key: "model", header: "Model", render: (row) => roleModels(row) },
      ]}
    />
  );
}

/** /dashboard/projects/{id}/settings/workflow: the Workflow tab. */
export function WorkflowTab({ projectId }) {
  const workflow = useResource(["project-workflow", projectId], (client, options) =>
    getProjectWorkflow(client, projectId, options),
  );
  const settings = useResource(["project-settings", projectId], (client, options) =>
    getProjectSettings(client, projectId, options),
  );
  const definitions = useResource(["project-definitions", projectId], (client, options) =>
    getProjectDefinitions(client, projectId, options),
  );
  const [changing, setChanging] = useState(false);
  // The workflow a project uses, and its own workflows, are an owner's to change.
  const canChange = useCanChangeProject(projectId);
  // null, or the step editor: `{ id }` on a workflow, `{ id, isNew }` on a new one started from it.
  const [editing, setEditing] = useState(null);
  const [starting, setStarting] = useState(false);

  const error = workflow.error || settings.error;
  if (error && !(workflow.data && settings.data)) {
    return (
      <p className="notice notice--error" role="alert">
        {error}
      </p>
    );
  }
  if (!workflow.data || !settings.data) return <p className="notice">Loading the workflow…</p>;

  const definition = workflow.data;
  const effective = settings.data.effective;
  const decidedBy = {
    merge_approval: decider(effective.merge_approval),
    plan_approval: decider(effective.plan_approval),
  };
  const rows = stepRows(definition, { decidedBy, defaultBranch: settings.data.default_branch });
  const own = definitions.data?.workflows.find((entry) => entry.id === definition.id) ?? null;
  const edited = !editing
    ? null
    : editing.id === BLANK
      ? definitions.data?.blank.workflow
      : (definitions.data?.workflows.find((entry) => entry.id === editing.id) ?? null);
  const reloadAll = () => {
    workflow.reload();
    settings.reload();
    definitions.reload();
  };
  const otherWorkflows = (definitions.data?.workflows ?? []).filter(
    (entry) => entry.id !== definition.id && (entry.origin === "own" || entry.origin === "changed"),
  );

  return (
    <div className="workflow">
      {definitions.error ? (
        <p className="notice notice--error" role="alert">
          {definitions.error}
        </p>
      ) : null}
      {canChange ? null : <p className="notice">{OWNERS_ONLY}</p>}
      <section className="settings-section" aria-labelledby="workflow-steps">
        <SectionHeading
          id="workflow-steps"
          title={
            <>
              {definition.name} <Mono quiet>{definition.id}</Mono>
            </>
          }
          note={ORIGIN[own?.origin] || undefined}
          actions={
            canChange ? (
              <>
                <Button disabled={!own} onClick={() => setEditing({ id: definition.id })}>
                  Edit steps
                </Button>
                <Button disabled={!definitions.data} onClick={() => setStarting(true)}>
                  New workflow
                </Button>
                <Button onClick={() => setChanging(true)}>Use another workflow</Button>
              </>
            ) : null
          }
        />
        <Steps rows={rows} />
      </section>

      <section className="settings-section" aria-labelledby="workflow-finishing">
        <SectionHeading
          id="workflow-finishing"
          title="What finishing requires"
        />
        {definition.requirements_enforced ? null : (
          <p className="notice">The completion guard is off for this project, so a merge is not held to these.</p>
        )}
        <Requirements workflow={definition} />
      </section>

      <section className="settings-section" aria-labelledby="workflow-roles">
        <SectionHeading id="workflow-roles" title="Roles in this workflow" />
        <Roles roles={definition.roles} />
      </section>

      {otherWorkflows.length ? (
        <section className="settings-section" aria-labelledby="workflow-others">
          <SectionHeading id="workflow-others" title="Other workflows" />
          <Table
            caption="Other workflows"
            rows={otherWorkflows}
            rowKey={(row) => row.id}
            columns={[
              {
                key: "name",
                header: "Workflow",
                render: (row) => (
                  <>
                    {row.name} <Mono quiet>{row.id}</Mono>
                  </>
                ),
              },
              { key: "origin", header: "Origin", render: (row) => ORIGIN[row.origin] || "" },
              ...(canChange
                ? [
                    {
                      key: "action",
                      header: "",
                      render: (row) => (
                        <Button variant="quiet" inRow aria-label={`Edit workflow ${row.name}`} onClick={() => setEditing({ id: row.id })}>
                          Edit
                        </Button>
                      ),
                    },
                  ]
                : []),
            ]}
          />
        </section>
      ) : null}

      <ChangeWorkflowDialog
        open={changing}
        projectId={projectId}
        current={definition.id}
        onClose={() => setChanging(false)}
        onChanged={() => {
          setChanging(false);
          reloadAll();
        }}
      />
      <StartFrom
        open={starting}
        kind="workflow"
        items={definitions.data?.workflows ?? []}
        onClose={() => setStarting(false)}
        onChosen={(id) => {
          setStarting(false);
          setEditing({ id, isNew: true });
        }}
      />
      <WorkflowEditor
        open={Boolean(edited)}
        projectId={projectId}
        workflow={edited}
        isNew={Boolean(editing?.isNew)}
        vocabulary={definitions.data?.vocabulary}
        existingIds={(definitions.data?.workflows ?? []).map((entry) => entry.id)}
        onClose={() => setEditing(null)}
        onSaved={() => {
          setEditing(null);
          reloadAll();
        }}
      />
    </div>
  );
}

import React, { useId, useMemo, useState } from "react";

import { getProjectDefinitions } from "../../api/definitions";
import { getProjectSettings, getProjectWorkflow, listProjectTasks } from "../../api/projects";
import { getTaskTimeline, getTaskWorkflow } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link, useNavigate, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { MoreMenu } from "../../ui/Menu";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";
import { humanize, plural } from "../../ui/format";
import { Select } from "../../ui/Select";
import { timelineRows } from "../task/timelineWords";
import { mergeRequirements, pathOf } from "../workflow/drawingWords";
import { WorkflowDrawing } from "../workflow/WorkflowDrawing";
import { RequirementsTable, shortDigest, StepsTable, WorkflowFacts } from "../workflow/WorkflowTables";
import { BrokenDefinitions } from "./BrokenDefinitions";
import { ChangeWorkflowDialog } from "./ChangeWorkflowDialog";
import { BACKEND_NAMES, ORIGIN } from "./definitionWords";
import { decider, SETTING_OF_GATE } from "./settingsWords";
import { BLANK, StartFrom } from "./StartFrom";
import { WorkflowEditor } from "./WorkflowEditor";
import { WorkflowWarnings } from "./WorkflowWarnings";
import { OWNERS_ONLY, useCanChangeProject } from "./useCanChangeProject";

/** A rule that chooses a workflow, in words: "Type docs, label security: docs_only." */
function ruleWords(rule) {
  const named = (word, names) => (names?.length ? `${word} ${names.join(word === "type" ? " or " : " and ")}` : "");
  const words = [named("type", rule.types), named("label", rule.labels)].filter(Boolean).join(", ");
  return `${words.charAt(0).toUpperCase()}${words.slice(1)}: ${rule.workflow}.`;
}

/** Which workflow the project's tasks get and why, and its sprints' own. */
function Chosen({ projectId, workflow, effective }) {
  const workspace = useResource(["workspace"], getWorkspace);
  const sprint = workspace.data?.projects.find((project) => project.id === projectId)?.active_sprint ?? null;
  const rules = effective.workflow_rules ?? [];
  const others = workflow.tasks_on_other_versions ?? 0;
  return (
    <WorkflowFacts
      rows={[
        [
          "Tasks' workflow",
          <>
            {workflow.id} <Mono quiet>{shortDigest(workflow.digest)}</Mono>
            {others ? (
              <span className="quiet">
                , {plural(others, "open task")} started with another version and {others === 1 ? "keeps" : "keep"} it
              </span>
            ) : null}
          </>,
        ],
        [
          "Chosen by",
          rules.length ? `${rules.map(ruleWords).join(" ")} Otherwise ${workflow.id}.` : "The project, for every task that names no other",
        ],
        effective.sprint_workflow
          ? [
            "Sprints' workflow",
            <>
              {effective.sprint_workflow}
              {sprint ? (
                <>
                  ,{" "}
                  <Link className="wf-link" href={paths.sprintChecks(sprint.id)}>
                    where the active sprint is in its own
                  </Link>
                </>
              ) : null}
            </>,
          ]
          : null,
      ]}
    />
  );
}

/** Whether a task has a path to show: it has started. */
const started = (task) => Boolean(task.workflow_current_step) || !["todo", "triage", "cancelled"].includes(task.status);

/** "FOR-246, done": a task as the choice names it. */
const optionWords = (task) => `${task.key || task.title}, ${humanize(task.status).toLowerCase()}`;

/** The choice of the task whose path is laid over the workflow. It is the page's address, so a link opens it. */
function TaskChoice({ projectId, taskId, laid }) {
  const id = useId();
  const navigate = useNavigate();
  const listed = useResource(["project-tasks", projectId], (client, options) => listProjectTasks(client, projectId, options));
  const tasks = (listed.data?.tasks ?? []).filter(started);
  const groups = (listed.data?.sprints ?? [])
    .map((sprint) => ({ ...sprint, tasks: tasks.filter((task) => task.sprint_id === sprint.id).reverse() }))
    .filter((sprint) => sprint.tasks.length)
    .reverse();
  const known = groups.some((sprint) => sprint.tasks.some((task) => task.id === taskId));
  return (
    <span className="wf-choice">
      <label className="visually-hidden" htmlFor={id}>
        Show a task's path
      </label>
      <Select
        id={id}
        small
        icon="branch"
        value={taskId ?? ""}
        onChange={(event) => navigate(paths.projectSettingsWorkflow(projectId, event.target.value || null), { keepPlace: true })}
      >
        <option value="">{taskId ? "No task's path" : "Show a task's path"}</option>
        {taskId && !known ? (
          <option value={taskId}>{laid ? optionWords({ ...laid, key: laid.task_key }) : "The task in the address"}</option>
        ) : null}
        {groups.map((sprint) => (
          <optgroup key={sprint.id} label={sprint.title}>
            {sprint.tasks.map((task) => (
              <option key={task.id} value={task.id}>
                {optionWords(task)}
              </option>
            ))}
          </optgroup>
        ))}
      </Select>
    </span>
  );
}

/**
 * One task's path: `{ name, task, instance, workflow, path }` once it is read,
 * with the workflow at the version the task started with; else `error` or neither.
 */
function useTaskPath(projectId, taskId) {
  const enabled = Boolean(taskId);
  const ran = useResource(["task-workflow", taskId], (client, options) => getTaskWorkflow(client, taskId, options), { enabled });
  const timeline = useResource(["task-timeline", taskId], (client, options) => getTaskTimeline(client, taskId, options), { enabled });
  const entries = timeline.data?.entries;
  const path = useMemo(() => (entries ? pathOf(timelineRows(entries)) : null), [entries]);
  if (!enabled) return { laid: null, error: null };
  if (!ran.data || !path) return { laid: null, error: ran.error || timeline.error };
  if (timeline.data.task.project_id !== projectId) return { laid: null, error: "That task is not one of this project's." };
  const { task, instance, workflow } = ran.data;
  return { laid: { name: task.task_key || task.title, task, instance, workflow, path }, error: ran.error || timeline.error };
}

/** What the drawing is of, when a task's path is laid over it. */
function Laid({ laid, current }) {
  const { name, task, instance, workflow, path } = laid;
  const digest = <Mono>{shortDigest(workflow.digest)}</Mono>;
  let version = null;
  if (instance && workflow.id !== current.id) {
    version = <> It runs through {workflow.id} {digest}, which is drawn here, not the project's {current.id}.</>;
  } else if (instance && workflow.digest !== current.digest) {
    version = <> It started with another version, {digest}, which is drawn here; the project's is <Mono>{shortDigest(current.digest)}</Mono> now.</>;
  }
  return (
    <p className="wf-about">
      {Object.keys(path.steps).length ? `The path of ${name}, ` : `No step of ${name} is on record: `}
      <Link className="wf-link" href={paths.task(task.id)}>
        {task.title}
      </Link>
      .{version}{" "}
      <Link className="wf-link" href={paths.taskTimeline(task.id)}>
        Open its timeline
      </Link>
    </p>
  );
}

function Requirements({ workflow, enforced }) {
  if (!mergeRequirements(workflow).length) {
    return (
      <p className="notice">
        {workflow.steps.some((step) => step.role === "_builtin:merge")
          ? "The merge requires no test and no review."
          : "This workflow has no merge step, so its tasks end without a merge."}
      </p>
    );
  }
  return (
    <>
      {enforced ? null : (
        <p className="notice">The completion guard is off for this project, so a merge is not held to these.</p>
      )}
      <RequirementsTable workflow={workflow} />
      <p className="wf-about">
        A person may pass over one of them by an override with a reason. It is then shown as passed over, never as met.
      </p>
    </>
  );
}

function roleModels(role) {
  const list = role.model_ladder?.length ? role.model_ladder : role.model ? [role.model] : [];
  if (!list.length) return "Project default";
  return list.join(", then ");
}

function Roles({ roles }) {
  return (
    <Table
      caption="Roles in this workflow"
      rows={roles}
      columns={[
        { key: "role", header: "Role", render: (row) => row.name },
        { key: "does", header: "What it does", phone: "opened", className: "secondary", render: (row) => row.description },
        { key: "on", header: "Runs on", className: "secondary definition__nowrap", render: (row) => BACKEND_NAMES[row.backend] ?? row.backend },
        { key: "model", header: "Model", className: "secondary", render: (row) => roleModels(row) },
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
  const taskId = useRoute().query.get("task");
  const { laid, error: pathError } = useTaskPath(projectId, taskId);

  const effective = settings.data?.effective;
  // One object for as long as the settings are the same, so the drawing is not laid out again.
  const decidedBy = useMemo(
    () =>
      effective
        ? Object.fromEntries(Object.keys(SETTING_OF_GATE).map((policy) => [policy, effective[policy] ? decider(effective[policy]) : undefined]))
        : {},
    [effective],
  );

  const reloadAll = () => {
    workflow.reload();
    settings.reload();
    definitions.reload();
  };
  const brokenOnes = (
    <BrokenDefinitions
      kind="workflow"
      projectId={projectId}
      broken={definitions.data?.broken}
      canEdit={canChange}
      onSaved={reloadAll}
    />
  );
  const change = (current) => (
    <ChangeWorkflowDialog
      open={changing}
      projectId={projectId}
      current={current}
      onClose={() => setChanging(false)}
      onChanged={() => {
        setChanging(false);
        reloadAll();
      }}
    />
  );

  const error = workflow.error || settings.error;
  if (error && !(workflow.data && settings.data)) {
    // The project's workflow cannot be read: what can be corrected here still is.
    return (
      <Page className="workflow">
        <p className="notice notice--error" role="alert">
          {error}
        </p>
        {brokenOnes}
        {definitions.data?.broken?.some((entry) => entry.kind === "role") ? (
          <p className="notice">
            <Link className="wf-link" href={paths.projectSettingsRoles(projectId)}>
              Open the roles
            </Link>{" "}
            to correct the ones that cannot be used.
          </p>
        ) : null}
        {canChange && definitions.data && !definitions.data.broken?.length ? (
          <Section>
            <Button onClick={() => setChanging(true)}>Use another workflow</Button>
          </Section>
        ) : null}
        {change(null)}
      </Page>
    );
  }
  if (!workflow.data || !settings.data) return <p className="notice">Loading the workflow…</p>;

  const definition = workflow.data;
  // What is drawn: the workflow a task's path was laid over, as the task started with it, else the project's.
  const shown = laid?.workflow ?? definition;
  const isProjects = shown.id === definition.id && shown.digest === definition.digest;
  const own = definitions.data?.workflows.find((entry) => entry.id === definition.id) ?? null;
  const edited = !editing
    ? null
    : editing.id === BLANK
      ? definitions.data?.blank.workflow
      : (definitions.data?.workflows.find((entry) => entry.id === editing.id) ?? null);
  const otherWorkflows = (definitions.data?.workflows ?? []).filter(
    (entry) => entry.id !== definition.id && (entry.origin === "own" || entry.origin === "changed"),
  );

  const ruleWarnings = settings.data.workflow_rule_warnings ?? [];
  const warned = ruleWarnings.length > 0 || (definitions.data?.workflows ?? []).some((entry) => entry.warnings?.length);

  return (
    <Page className="workflow">
      {definitions.error ? (
        <p className="notice notice--error" role="alert">
          {definitions.error}
        </p>
      ) : null}
      {canChange ? null : <p className="notice">{OWNERS_ONLY}</p>}
      {brokenOnes}
      {warned ? (
        <Section>
          <WorkflowWarnings workflows={definitions.data?.workflows} />
          {ruleWarnings.map((warning) => (
            <p key={warning} className="notice">
              {warning}
            </p>
          ))}
        </Section>
      ) : null}
      <Section
        id="workflow-drawn"
        title={shown.name}
        note={(isProjects ? ORIGIN[own?.origin] : shown.id) || undefined}
        actions={
          <>
            <TaskChoice projectId={projectId} taskId={taskId} laid={laid?.task} />
            {canChange ? (
              <>
                {isProjects ? (
                  <Button small disabled={!own} onClick={() => setEditing({ id: definition.id })}>
                    Edit steps
                  </Button>
                ) : null}
                <Button small icon="plus" disabled={!definitions.data} onClick={() => setStarting(true)}>
                  New workflow
                </Button>
                <MoreMenu
                  small
                  label="The project's workflow"
                  items={[{ key: "other", label: "Use another workflow", onSelect: () => setChanging(true) }]}
                />
              </>
            ) : null}
          </>
        }
      >
        {pathError ? (
          <p className="notice notice--error" role="alert">
            The task's path could not be shown. {pathError}
          </p>
        ) : null}
        <div role="status">
          {laid ? <Laid laid={laid} current={definition} /> : taskId && !pathError ? <p className="wf-about">Reading the task's path…</p> : null}
        </div>
        <WorkflowDrawing
          workflow={shown}
          path={laid?.path ?? null}
          decidedBy={decidedBy}
          label={laid ? `The workflow ${shown.id} with the path of ${laid.name}` : `The workflow ${shown.id}`}
          pathWords={laid ? `the path ${laid.name} took` : ""}
        />
      </Section>

      <Section id="workflow-steps" title="Steps">
        <StepsTable
          workflow={shown}
          path={laid?.path ?? null}
          pathHeader={laid ? `What ${laid.name} did` : ""}
          decidedBy={decidedBy}
          testCommand={effective.test_command}
        />
      </Section>

      <Section id="workflow-chosen" title="Which workflow is used">
        <Chosen projectId={projectId} workflow={definition} effective={effective} />
      </Section>

      <Section id="workflow-finishing" title="What the merge requires">
        <Requirements workflow={shown} enforced={definition.requirements_enforced} />
      </Section>

      <Section id="workflow-roles" title="Roles in this workflow">
        <Roles roles={shown.roles} />
      </Section>

      {otherWorkflows.length ? (
        <Section id="workflow-others" title="Other workflows">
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
                    {row.name} <span className="quiet">{row.id}</span>
                  </>
                ),
              },
              { key: "origin", header: "Origin", className: "secondary", render: (row) => ORIGIN[row.origin] || "" },
              ...(canChange
                ? [
                  {
                    key: "action",
                    header: <span className="visually-hidden">Actions</span>,
                    actions: true,
                    render: (row) => (
                      <Button small aria-label={`Edit workflow ${row.name}`} onClick={() => setEditing({ id: row.id })}>
                          Edit
                      </Button>
                    ),
                  },
                ]
                : []),
            ]}
          />
        </Section>
      ) : null}

      {change(definition.id)}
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
    </Page>
  );
}

import React, { useCallback, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { getProjectWorkflow } from "../../api/projects";
import { getSprint, listSprintTasks, SPRINT_STATUSES } from "../../api/sprints";
import { approveTask } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { usePhone } from "../../app/frame";
import { Link, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Tabs } from "../../ui/Tabs";
import { TitleBlock } from "../../ui/TitleBlock";
import { WithDetails } from "../../ui/WithDetails";
import { plural } from "../../ui/format";
import { useNotice } from "../../ui/Toast";
import { decisionSentence, taskName } from "../shared/decisionWords";
import { NewTaskDialog } from "../project/NewTaskDialog";
import { AddFromBacklogDialog } from "./AddFromBacklogDialog";
import { SprintActivity } from "./SprintActivity";
import { SprintDetails, SprintHead } from "./SprintHead";
import { SprintWorkflow } from "./SprintWorkflow";
import { useProjectEngine } from "../shared/useProjectEngine";
import { TaskBoard } from "./TaskBoard";
import { TaskList } from "./TaskList";
import { approvalVersion, restartWait } from "./taskStage";

import "../../styles/lists.css";
import "../../styles/sprint.css";

// What the page shows under its head: the tasks as a list or a board, the activity, or its workflow.
export const VIEWS = { list: "list", board: "board", activity: "activity", checks: "checks" };

/** List | Board: two links, so each view has an address. */
function ViewToggle({ sprintId, view }) {
  const items = [
    { key: VIEWS.list, label: "List", href: paths.sprint(sprintId) },
    { key: VIEWS.board, label: "Board", href: paths.sprintBoard(sprintId) },
  ];
  return (
    <div className="view-toggle" role="group" aria-label="View">
      {items.map((item) => (
        <Link
          key={item.key}
          href={item.href}
          className={item.key === view ? "view-toggle__link view-toggle__link--current" : "view-toggle__link"}
          aria-current={item.key === view ? "true" : undefined}
        >
          {item.label}
        </Link>
      ))}
    </div>
  );
}

/**
 * The sprint page (docs/design/dashboard-v7/04 and 07): the head (title,
 * goal, details), then three tabs. Tasks shows them as a list or a board;
 * Activity is what happened to them; Checks and releases is the sprint's own
 * workflow (navigation-draft/11). Each tab's controls are on the tab
 * line. Only what is under the tabs changes with `view`. The details are a
 * column beside the list and the activity; on a phone they are a tab of their
 * own (`?tab=details`).
 */
export function SprintLayout({ sprintId, view }) {
  const client = useApiClient();
  const sprint = useResource(["sprint", sprintId], (apiClient, options) => getSprint(apiClient, sprintId, options));
  const tasks = useResource(["sprint-tasks", sprintId], (apiClient, options) => listSprintTasks(apiClient, sprintId, options));
  const projectId = sprint.data?.project_id ?? null;
  const engine = useProjectEngine(projectId);
  const workflow = useResource(
    ["workflow", projectId],
    (apiClient, options) => getProjectWorkflow(apiClient, projectId, options),
    { enabled: view === VIEWS.board && Boolean(projectId) },
  );
  const phone = usePhone();
  const { query } = useRoute();
  const onDetails = phone && view === VIEWS.list && query.get("tab") === "details";
  const [adding, setAdding] = useState(false);
  const [writing, setWriting] = useState(false);
  const [approving, setApproving] = useState(false);
  const [notice, setNotice] = useNotice();

  const reloadSprint = sprint.reload;
  const reloadTasks = tasks.reload;
  const changed = useCallback(() => {
    reloadSprint();
    reloadTasks();
  }, [reloadSprint, reloadTasks]);

  async function approve(task) {
    setApproving(true);
    setNotice(null);
    try {
      // The approval names the commit the row shows: refused if the branch moved since.
      const version = approvalVersion(task);
      const result = await approveTask(client, task.id, version ? { version } : undefined);
      setNotice({ error: false, text: decisionSentence(taskName(task), result) });
      changed();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setApproving(false);
    }
  }

  if (!sprint.data) {
    return sprint.error ? (
      <Page>
        <TitleBlock title="This sprint could not be shown" />
        <p className="notice" role="alert">
          {sprint.error}{" "}
          <Link className="status-page__link" href={paths.workspace()}>
            Go to the workspace
          </Link>
        </p>
      </Page>
    ) : null;
  }

  const current = sprint.data;
  const open = current.status === SPRINT_STATUSES.planned || current.status === SPRINT_STATUSES.active;
  const taskList = tasks.data ?? [];
  // One reason for every task it holds, so it is said once, above them.
  const restart = taskList.map(restartWait).find(Boolean);

  const tabLine = (controls) => (
    <Tabs
      label="Sprint"
      controls={controls}
      items={[
        {
          href: view === VIEWS.board ? paths.sprintBoard(sprintId) : paths.sprint(sprintId),
          label: "Tasks",
          count: tasks.data ? taskList.length : undefined,
          current: (view === VIEWS.list || view === VIEWS.board) && !onDetails,
        },
        { href: paths.sprintActivity(sprintId), label: "Activity" },
        { href: paths.sprintChecks(sprintId), label: "Checks and releases" },
        ...(phone ? [{ href: paths.sprintDetails(sprintId), label: "Details", current: onDetails }] : []),
      ]}
    />
  );

  const withDetails = (content) =>
    phone ? (
      content
    ) : (
      <WithDetails narrow details={<SprintDetails sprint={current} />}>
        {content}
      </WithDetails>
    );

  return (
    <Page className="sprint">
      <SprintHead sprint={current} onChanged={changed} />
      {view === VIEWS.activity ? (
        <SprintActivity sprintId={sprintId} tabLine={tabLine} withDetails={withDetails} />
      ) : view === VIEWS.checks ? (
        <>
          {tabLine(null)}
          <SprintWorkflow sprint={current} tasks={taskList} engine={engine} />
        </>
      ) : onDetails ? (
        <>
          {tabLine(null)}
          <SprintDetails sprint={current} />
        </>
      ) : (
        <>
          {tabLine(
            <>
              {open ? (
                <>
                  <Button onClick={() => setAdding(true)}>Add from backlog</Button>
                  <Button icon="plus" onClick={() => setWriting(true)}>
                    New task
                  </Button>
                </>
              ) : null}
              <ViewToggle sprintId={sprintId} view={view} />
            </>,
          )}
          {(view === VIEWS.list ? withDetails : (content) => content)(
            <Section className={view === VIEWS.board ? "sprint__board" : ""}>
              {notice ? (
                <p className="notice notice--error" role="alert">
                  {notice.text}
                </p>
              ) : null}
              {tasks.error ? (
                <p className="notice notice--error" role="alert">
                  {tasks.error}
                </p>
              ) : null}
              {view === VIEWS.board && workflow.error ? (
                <p className="notice notice--error" role="alert">
                  {workflow.error}
                </p>
              ) : null}
              {restart ? <p className="notice">{restart}</p> : null}
              {tasks.data && taskList.length === 0 ? (
                <p className="empty">
                  No task is planned into this sprint. {open ? "Add accepted work from the backlog." : ""}
                </p>
              ) : null}
              {tasks.data && taskList.length > 0 && view === VIEWS.list ? (
                <TaskList tasks={taskList} engine={engine} busy={approving} onApprove={approve} />
              ) : null}
              {tasks.data && taskList.length > 0 && view === VIEWS.board && workflow.data ? (
                <TaskBoard projectId={projectId} tasks={taskList} workflow={workflow.data} busy={approving} onApprove={approve} />
              ) : null}
            </Section>,
          )}
        </>
      )}
      <NewTaskDialog
        projectId={projectId}
        sprint={current}
        open={writing}
        onClose={() => setWriting(false)}
        onFiled={(task) => {
          setWriting(false);
          setNotice({ error: false, text: `${task?.task_key || "The task"} added to ${current.title}.` });
          changed();
        }}
      />
      <AddFromBacklogDialog
        open={adding}
        projectId={projectId}
        sprint={current}
        onClose={() => setAdding(false)}
        onPlanned={(count) => {
          setAdding(false);
          setNotice({ error: false, text: `${plural(count, "task")} planned into ${current.title}.` });
          changed();
        }}
      />
    </Page>
  );
}

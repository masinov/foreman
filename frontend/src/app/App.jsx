import React, { useEffect } from "react";

import { getSprint } from "../api/sprints";
import { getWorkspace } from "../api/workspace";
import { getTask } from "../api/tasks";
import { useResource } from "../api/useResource";
import { WorkMenu } from "../pages/shared/WorkMenu";
import { NotFoundPage } from "../pages/status/NotFoundPage";
import { RebuildingPage } from "../pages/status/RebuildingPage";
import { BUILT_PAGES, SIGNED_OUT_PAGES, pageKey } from "./pages";
import { ManagerPanel } from "../pages/manager/ManagerPanel";
import { AgentPanel } from "../pages/task/AgentPanel";
import { useAgentOpen, useManagerOpen, useManagerTarget } from "./manager";
import { onManagerRequest } from "./managerRequests";
import { ManagerToggle } from "./ManagerToggle";
import { useRoute } from "./router";
import { useLiveData } from "./useLiveData";
import { ToastProvider } from "../ui/Toast";
import { Shell } from "./Shell";
import { SignInGate } from "./SignInGate";

/** The work of the project a sprint or task belongs to (ADR-0043). */
function WorkOf({ resourceKey, load, sprintId = null }) {
  const { data } = useResource(resourceKey, load);
  const viewedSprintId = sprintId ?? data?.sprint_id ?? null;
  return data?.project_id ? <WorkMenu projectId={data.project_id} viewedSprintId={viewedSprintId} /> : null;
}

function TopBarRight({ route, params, manager }) {
  if (route.level === "sprint") {
    return (
      <>
        <WorkOf
          resourceKey={["sprint", params.sprintId]}
          load={(client, options) => getSprint(client, params.sprintId, options)}
          sprintId={params.sprintId}
        />
        {manager}
      </>
    );
  }
  if (route.level === "task") {
    return (
      <>
        <WorkOf
          resourceKey={["task", params.taskId]}
          load={(client, options) => getTask(client, params.taskId, options)}
        />
        {manager}
      </>
    );
  }
  if (route.level === "project") {
    // The project page shows its work in the page. The pages below it
    // (settings, backlog) are pages of their own, so the work is in the bar.
    return route.name.startsWith("project-settings") || route.name === "project-backlog" || route.name === "project-findings" ? (
      <>
        <WorkMenu projectId={params.projectId} />
        {manager}
      </>
    ) : (
      manager
    );
  }
  return null;
}

function useProjectName(projectId) {
  const { data } = useResource(["workspace"], getWorkspace, { enabled: Boolean(projectId) });
  const loaded = data?.projects.find((project) => project.id === projectId)?.name || "";
  return { loaded, display: loaded || projectId };
}

/**
 * The application behind its sign-in: see SignInGate. A page for someone who
 * is not signed in (setting a password from a link) is drawn in its place,
 * outside the sign-in and the shell, so nothing of the workspace is asked for.
 */
export function App() {
  const { route, params } = useRoute();
  const SignedOutPage = route.signedOut ? SIGNED_OUT_PAGES[route.name] : null;
  return (
    <ToastProvider>
      {SignedOutPage ? (
        <SignedOutPage key={pageKey(route.name, params)} params={params} />
      ) : (
        <SignInGate>
          <SignedInApp />
        </SignInGate>
      )}
    </ToastProvider>
  );
}

function SignedInApp() {
  const { route, params } = useRoute();
  const [managerOpen, setManagerOpen] = useManagerOpen();
  const [agentOpen, setAgentOpen] = useAgentOpen();
  const target = useManagerTarget(route, params);
  // The side bar is the conversation with whoever works at this level: the
  // manager on a project or a sprint, the task's agents on a task. Each is
  // closed until the user opens it and stays as the user left it, across
  // pages and visits; nothing opens it on its own (owner, 2026-11-24).
  const onTask = route.level === "task";
  const taskId = onTask ? params.taskId : null;
  const panelOpen = onTask ? agentOpen : managerOpen;
  const setPanel = onTask ? setAgentOpen : setManagerOpen;
  const projectName = useProjectName(target.projectId);
  const sprint = useResource(
    ["sprint", params.sprintId],
    (client, options) => getSprint(client, params.sprintId, options),
    { enabled: route.level === "sprint" },
  );
  useEffect(() => onManagerRequest(() => setManagerOpen(true)), [setManagerOpen]);
  useLiveData({ projectId: target.projectId, poll: route.name === "workspace" });

  useEffect(() => {
    let title = route.title;
    if (route.level === "project") {
      if (route.name.startsWith("project-settings")) {
        title = projectName.loaded ? route.title.replace(/^Project settings\b/, `${projectName.loaded} settings`) : route.title;
      } else if (route.name === "project-backlog") {
        title = projectName.loaded ? `Backlog · ${projectName.loaded}` : route.title;
      } else if (route.name === "project-findings") {
        title = projectName.loaded ? `Findings · ${projectName.loaded}` : route.title;
      } else {
        title = projectName.loaded ? route.title.replace(/^Project\b/, projectName.loaded) : route.title;
      }
    } else if (route.level === "sprint") {
      title = sprint.data?.title || route.title;
    } else if (route.level === "task") {
      title = [target.task?.task_key, target.task?.title].filter(Boolean).join(" ") || route.title;
    }
    document.title = `${title} · Foreman`;
  }, [route, projectName.loaded, sprint.data?.title, target.task?.task_key, target.task?.title]);

  let page;
  if (route.name === "not-found") {
    page = <NotFoundPage />;
  } else if (BUILT_PAGES[route.name]) {
    const Page = BUILT_PAGES[route.name];
    page = <Page params={params} routeName={route.name} />;
  } else {
    page = <RebuildingPage route={route} params={params} />;
  }

  return (
    <Shell
      topBarRight={
        <TopBarRight
          route={route}
          params={params}
          manager={
            target.hasManager ? (
              <ManagerToggle open={panelOpen} word={onTask ? "Agent" : "Manager"} onToggle={() => setPanel(!panelOpen)} />
            ) : null
          }
        />
      }
      managerOpen={panelOpen}
      managerLabel={onTask ? "Agent" : "Manager"}
      manager={
        onTask ? (
          <AgentPanel key={taskId} task={target.task} onClose={() => setPanel(false)} />
        ) : target.hasManager ? (
          <ManagerPanel
            key={target.projectId || "no-project"}
            projectId={target.projectId}
            projectName={projectName.display}
            page={target.page}
            context={target.context}
            onClose={() => setPanel(false)}
          />
        ) : null
      }
    >
      {/* A new key resets page state when the page changes; the tabs of one
          page share a key, so its head stays put and is not loaded again. */}
      <React.Fragment key={pageKey(route.name, params)}>{page}</React.Fragment>
    </Shell>
  );
}

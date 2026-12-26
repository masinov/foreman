import React, { useEffect, useRef } from "react";

import { WorkMenu } from "../pages/shared/WorkMenu";
import { WorkspaceWorkMenu } from "../pages/shared/WorkspaceWorkMenu";
import { NotFoundPage } from "../pages/status/NotFoundPage";
import { RebuildingPage } from "../pages/status/RebuildingPage";
import { BUILT_PAGES, SIGNED_OUT_PAGES, pageKey } from "./pages";
import { ManagerPanel } from "../pages/manager/ManagerPanel";
import { AgentPanel } from "../pages/task/AgentPanel";
import { managerTarget, useAgentOpen, useManagerOpen } from "./manager";
import { onManagerRequest } from "./managerRequests";
import { ManagerToggle } from "./ManagerToggle";
import { useRoute } from "./router";
import { isPolled, useLiveData } from "./useLiveData";
import { useNavigation } from "./useNavigation";
import { ToastProvider } from "../ui/Toast";
import { Shell } from "./Shell";
import { SignInGate } from "./SignInGate";

/** The strip's right end: the work of the project, or of the workspace on its pages, and the side bar's toggle. */
function StripRight({ route, params, projectId, toggle }) {
  if (route.level === "workspace") return <WorkspaceWorkMenu />;
  // The menu is there with the page, before a sprint or a task has named its
  // project: so it shares the frame's request instead of asking again after it.
  return (
    <>
      <WorkMenu projectId={projectId} viewedSprintId={route.level === "sprint" ? params.sprintId : null} />
      {toggle && projectId ? <span className="strip__divider" aria-hidden="true" /> : null}
      {toggle}
    </>
  );
}

function titleOf(route, params, { ownProject, sprint, task }) {
  const name = ownProject?.name ?? "";
  if (route.name === "key") return params.key;
  if (route.name === "worker") return params.workerName;
  if (route.name === "machine-resource") return params.resourceName;
  if (route.name === "project-resource") return [params.resourceName, name].filter(Boolean).join(" · ");
  if (route.level === "sprint") return sprint?.title || route.title;
  if (route.level === "task") return [task?.task_key, task?.title].filter(Boolean).join(" ") || route.title;
  if (route.level !== "project" || !name) return route.title;
  if (route.name.startsWith("project-settings")) return route.title.replace(/^Project settings\b/, `${name} settings`);
  if (["project-backlog", "project-findings", "project-notes", "project-resources"].includes(route.name)) {
    return `${route.title} · ${name}`;
  }
  return route.title.replace(/^Project\b/, name);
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
  const navigation = useNavigation({ route, params });
  const target = managerTarget(route, params, navigation);
  // The side bar is the conversation with whoever works at this level: the
  // manager on a project or a sprint, the task's agents on a task. Each is
  // closed until the user opens it and stays as the user left it, across
  // pages and visits; nothing opens it on its own (owner, 2026-11-24).
  const onTask = route.level === "task";
  const taskId = onTask ? params.taskId : null;
  const panelOpen = onTask ? agentOpen : managerOpen;
  const setPanel = onTask ? setAgentOpen : setManagerOpen;
  const toggleRef = useRef(null);
  // Closed from inside, what had the focus is gone: it goes to the toggle.
  function closePanel() {
    setPanel(false);
    toggleRef.current?.focus();
  }
  useEffect(() => onManagerRequest(() => setManagerOpen(true)), [setManagerOpen]);
  useLiveData({ projectId: target.projectId, poll: isPolled(route.name) });

  const title = titleOf(route, params, navigation);
  useEffect(() => {
    document.title = `${title} · Foreman`;
  }, [title]);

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
      route={route}
      params={params}
      navigation={navigation}
      stripRight={
        <StripRight
          route={route}
          params={params}
          projectId={target.projectId}
          toggle={
            target.hasManager ? (
              <ManagerToggle ref={toggleRef} open={panelOpen} word={onTask ? "Agent" : "Manager"} onToggle={() => setPanel(!panelOpen)} />
            ) : null
          }
        />
      }
      onDrawerOpen={() => target.hasManager && setPanel(false)}
      sideOpen={target.hasManager && panelOpen}
      sideLabel={onTask ? "Agent" : "Manager"}
      side={
        onTask ? (
          <AgentPanel key={taskId} task={navigation.task} onClose={closePanel} />
        ) : target.hasManager ? (
          <ManagerPanel
            key={target.projectId || "no-project"}
            projectId={target.projectId}
            projectName={navigation.ownProject?.name ?? target.projectId}
            page={target.page}
            context={target.context}
            onClose={closePanel}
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

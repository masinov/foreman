import { useEffect, useMemo, useRef, useState } from "react";

import { getSession } from "../api/access";
import { getSprint, latestFinishedSprint, listSprintQueue, listSprintTasks, SPRINT_STATUSES } from "../api/sprints";
import { getTask } from "../api/tasks";
import { useResource } from "../api/useResource";
import { getWorkspace } from "../api/workspace";
import { readRemembered, writeRemembered } from "./remembered";
import { projectNodes, trailOf, workspaceNodes } from "./tree";
import { isPolled, WORKSPACE_POLL_MS } from "./useLiveData";

/** The project the bar last showed, for the pages that belong to no project. */
export const PROJECT_KEY = "foreman.dashboard.project";

/**
 * Everything the frame knows: the page's own sprint and task, the projects,
 * and the bar's tree. The bar, the path and the side bar all read it, so what
 * they need is asked for once however many nodes there are: the workspace, who
 * is signed in, the project's queue, its count of finished sprints and the
 * active sprint's tasks (and the page's own sprint and task).
 *
 * It is read again with everything else when the project's events say that
 * something changed (useLiveData). What no stream tells it, the other
 * projects' figures and the tree on a workspace page, is read again on a timer.
 */
export function useNavigation({ route, params }) {
  const taskId = route.level === "task" ? params.taskId : null;
  const loadedTask = useResource(["task", taskId], (client, options) => getTask(client, taskId, options), {
    enabled: Boolean(taskId),
  }).data;
  const task = loadedTask?.id === taskId ? loadedTask : null;

  const sprintId = route.level === "sprint" ? params.sprintId : task && !task.in_backlog ? task.sprint_id : null;
  const loadedSprint = useResource(["sprint", sprintId], (client, options) => getSprint(client, sprintId, options), {
    enabled: Boolean(sprintId),
  }).data;
  const sprint = sprintId ? loadedSprint : null;

  let ownProjectId = null;
  if (route.level === "project") ownProjectId = params.projectId;
  else if (route.level === "sprint") ownProjectId = sprint?.project_id ?? null;
  else if (task) ownProjectId = task.project_id ?? null;

  const workspace = useResource(["workspace"], getWorkspace);
  const session = useResource(["session"], getSession);
  const projects = workspace.data?.projects ?? null;

  // One project at a time: the page's, else the one last looked at, else the first.
  const [lastId, setLastId] = useState(() => readRemembered(PROJECT_KEY));
  const named = (id) => (id && projects?.find((entry) => entry.id === id)) || null;
  const own = named(ownProjectId);
  const project = own ?? named(lastId) ?? projects?.[0] ?? null;
  const ownId = own?.id ?? null;
  // A project that does not exist, or that the person cannot see: the bar shows
  // another one's tree, and the page is nowhere in it.
  const elsewhere = Boolean(projects && ownProjectId && !own);
  useEffect(() => {
    if (!ownId) return;
    setLastId(ownId);
    writeRemembered(PROJECT_KEY, ownId);
  }, [ownId]);

  // The page's own project is asked about at once, with the page; which other
  // one to show is known only once the projects are.
  const projectId = project?.id ?? (projects ? null : ownProjectId);
  const queue = useResource(["sprint-queue", projectId], (client, options) => listSprintQueue(client, projectId, options), {
    enabled: Boolean(projectId),
  });
  const finished = useResource(
    ["finished-sprints-latest", projectId],
    (client, options) => latestFinishedSprint(client, projectId, options),
    { enabled: Boolean(projectId) },
  );
  const sprints = queue.data?.items ?? null;
  const activeId = sprints?.find((entry) => entry.status === SPRINT_STATUSES.active)?.id ?? null;
  const tasks = useResource(["sprint-tasks", activeId], (client, options) => listSprintTasks(client, activeId, options), {
    enabled: Boolean(activeId),
  });

  // The workspace's home and some others read everything again on their own timer (useLiveData);
  // inside a project its stream does that for all but the other projects.
  const polled = isPolled(route.name);
  const inProject = route.level !== "workspace";
  const again = useRef(() => {});
  again.current = () => {
    workspace.reload();
    if (inProject) return;
    queue.reload();
    finished.reload();
    tasks.reload();
  };
  useEffect(() => {
    if (polled) return undefined;
    const id = setInterval(() => {
      if (document.visibilityState === "visible") again.current();
    }, WORKSPACE_POLL_MS);
    return () => clearInterval(id);
  }, [polled]);

  const tree = useMemo(
    () =>
      project
        ? projectNodes(project, {
            queue: sprints,
            tasks: activeId ? { [activeId]: tasks.data } : {},
            finished: finished.data?.total ?? null,
          })
        : [],
    [project, sprints, activeId, tasks.data, finished.data],
  );

  return {
    projects,
    reloadProjects: workspace.reload,
    /** The project whose tree the bar shows. */
    project,
    /** The project the page is in, when it is in one: its id (known first) and its entry. */
    ownProjectId,
    ownProject: own,
    sprint,
    task,
    workspaceTree: workspaceNodes({ projects, session: session.data }),
    projectTree: tree,
    trail: elsewhere ? [] : trailOf(route, params, { sprint, task, queue: sprints }),
  };
}

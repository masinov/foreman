import { useEffect, useRef } from "react";

import { getSession } from "../api/access";
import { getSprint } from "../api/sprints";
import { getTask } from "../api/tasks";
import { useResource } from "../api/useResource";
import { getWorkspace } from "../api/workspace";
import { parentOf } from "./Path";
import { placeOf, projectPlaces, workspacePlaces } from "./places";
import { isPolled, WORKSPACE_POLL_MS } from "./useLiveData";

/**
 * Everything the frame knows: the page's own sprint and task, the projects,
 * which level the bar shows and what is in it. The bar, the path and the side
 * bar all read it, so what they need is asked for once: the workspace, who is
 * signed in, and the page's own sprint and task.
 *
 * It is read again with everything else when the project's events say that
 * something changed (useLiveData). What no stream tells it, the other
 * projects' figures, is read again on a timer.
 */
export function useNavigation({ route, params, query }) {
  const taskId = route.level === "task" ? params.taskId : null;
  const askedTask = useResource(["task", taskId], (client, options) => getTask(client, taskId, options), {
    enabled: Boolean(taskId),
  });
  const task = askedTask.data?.id === taskId ? askedTask.data : null;

  const sprintId = route.level === "sprint" ? params.sprintId : task && !task.in_backlog ? task.sprint_id : null;
  const askedSprint = useResource(["sprint", sprintId], (client, options) => getSprint(client, sprintId, options), {
    enabled: Boolean(sprintId),
  });
  const sprint = sprintId ? (askedSprint.data ?? null) : null;

  let ownProjectId = null;
  if (route.level === "project") ownProjectId = params.projectId;
  else if (route.level === "sprint") ownProjectId = sprint?.project_id ?? null;
  else if (task) ownProjectId = task.project_id ?? null;

  const workspace = useResource(["workspace"], getWorkspace);
  const session = useResource(["session"], getSession);
  const projects = workspace.data?.projects ?? null;
  const own = (ownProjectId && projects?.find((entry) => entry.id === ownProjectId)) || null;

  // Until a sprint or a task has named its project, the bar keeps the one it had.
  const missing =
    (projects && ownProjectId && !own) || (route.level === "task" ? !task && askedTask.error : route.level === "sprint" && !sprint && askedSprint.error);
  const inProject = route.level !== "workspace" && !missing;
  const lastId = useRef(null);
  if (own) lastId.current = own.id;
  else if (!inProject) lastId.current = null;
  const project = inProject ? (own ?? (ownProjectId ? null : (projects?.find((entry) => entry.id === lastId.current) ?? null))) : null;

  // The workspace's home and some others read everything again on their own timer (useLiveData);
  // inside a project its stream does that for all but the other projects.
  const polled = isPolled(route.name);
  const again = useRef(workspace.reload);
  again.current = workspace.reload;
  useEffect(() => {
    if (polled) return undefined;
    const id = setInterval(() => {
      if (document.visibilityState === "visible") again.current();
    }, WORKSPACE_POLL_MS);
    return () => clearInterval(id);
  }, [polled]);

  let places = [];
  if (!inProject) places = workspacePlaces({ projects, session: session.data });
  else if (project) places = projectPlaces(project);
  // The project's own address says which it is before the projects are read.
  else if (ownProjectId) places = projectPlaces({ id: ownProjectId });

  return {
    projects,
    reloadProjects: workspace.reload,
    /** Whether the bar shows a project's pages, and which project it is (null until it is known). */
    inProject,
    project,
    places,
    selected: missing ? null : placeOf(route, { task }),
    parent: parentOf(route, params, { sprint, task, query }),
    /** The project the page is in, when it is in one: its id (known first) and its entry. */
    ownProjectId,
    ownProject: own,
    sprint,
    task,
  };
}

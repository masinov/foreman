// Addresses of every screen (ADR-0020, decision 6). Build links with these,
// never by hand.
export const DASHBOARD = "/dashboard";

const enc = (value) => encodeURIComponent(String(value));

/** `path` with those of `query` that say something. */
const withQuery = (path, query) => {
  const text = new URLSearchParams(Object.entries(query).filter(([, value]) => value)).toString();
  return text ? `${path}?${text}` : path;
};

export const paths = {
  workspace: () => DASHBOARD,
  workspaceSettings: () => `${DASHBOARD}/settings`,
  // The shared workflows and roles, and the accounts.
  definitions: () => `${DASHBOARD}/roles-and-workflows`,
  people: () => `${DASHBOARD}/people`,
  // The workers, and the resources of the server and the workers, with a page for each.
  // `project` narrows either to one project; `tab` is a project's "waits", in
  // the query and not in the path: a resource may be named "waits".
  machines: (project = null) => withQuery(`${DASHBOARD}/machines`, { project }),
  machinesResources: ({ project = null, tab = null } = {}) => withQuery(`${paths.machines()}/resources`, { project, tab }),
  worker: (workerName) => `${paths.machines()}/workers/${enc(workerName)}`,
  // Two workers may each have a resource of one name: a worker's is addressed with its worker.
  machineResource: (resource, project = null) =>
    withQuery(`${paths.machinesResources()}/${enc(resource.name)}`, { worker: resource.worker_name, project }),
  // The link an administrator gives a person to set their password.
  setPassword: (secret) => `${DASHBOARD}/set-password/${enc(secret)}`,
  // Where a person answers the command line's sign-in (`foreman login`); the
  // code it shows is in the query, or typed on the page.
  device: (code = "") => (code ? `${DASHBOARD}/device?code=${enc(code)}` : `${DASHBOARD}/device`),
  // A key alone leads to its thing's page (navigation question 24).
  key: (key) => `${DASHBOARD}/${enc(key)}`,
  project: (projectId) => `${DASHBOARD}/projects/${enc(projectId)}`,
  // Every sprint: the queue, and the finished ones.
  projectSprints: (projectId) => `${paths.project(projectId)}/sprints`,
  projectBacklog: (projectId) => `${paths.project(projectId)}/backlog`,
  projectFindings: (projectId, filters = null) => {
    const base = `${paths.project(projectId)}/findings`;
    if (!filters) return base;
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== null && value !== "" && value !== false) {
        query.set(key, value === true ? "1" : String(value));
      }
    }
    const text = query.toString();
    return text ? `${base}?${text}` : base;
  },
  projectActivity: (projectId) => `${paths.project(projectId)}/activity`,
  // What the project's steps may hold: the workspace's Resources, narrowed to it.
  projectResources: (projectId) => paths.machinesResources({ project: projectId }),
  projectResource: (projectId, resource) => paths.machineResource(resource, projectId),
  projectSettings: (projectId) => `${paths.project(projectId)}/settings`,
  // With a task, its path is laid over the workflow.
  projectSettingsWorkflow: (projectId, taskId = null) =>
    `${paths.project(projectId)}/settings/workflow${taskId ? `?task=${enc(taskId)}` : ""}`,
  projectSettingsRoles: (projectId) => `${paths.project(projectId)}/settings/roles`,
  projectSettingsPeople: (projectId) => `${paths.project(projectId)}/settings/people`,
  projectNotes: (projectId) => `${paths.project(projectId)}/settings/notes`,
  // The list, at one note of it.
  projectNote: (projectId, noteKey) => `${paths.projectNotes(projectId)}?note=${enc(noteKey)}`,
  sprint: (sprintId) => `${DASHBOARD}/sprints/${enc(sprintId)}`,
  sprintBoard: (sprintId) => `${paths.sprint(sprintId)}/board`,
  // On a phone, where its details are a tab of their own.
  sprintDetails: (sprintId) => `${paths.sprint(sprintId)}?tab=details`,
  sprintActivity: (sprintId) => `${paths.sprint(sprintId)}/activity`,
  sprintChecks: (sprintId) => `${paths.sprint(sprintId)}/checks`,
  task: (taskId) => `${DASHBOARD}/tasks/${enc(taskId)}`,
  taskTimeline: (taskId) => `${paths.task(taskId)}/timeline`,
  taskChanges: (taskId) => `${paths.task(taskId)}/changes`,
  taskChecks: (taskId) => `${paths.task(taskId)}/checks`,
  taskActivity: (taskId) => `${paths.task(taskId)}/activity`,
  // The task's Activity with one run picked.
  taskRun: (taskId, runId) => `${paths.taskActivity(taskId)}?run=${enc(runId)}`,
};

export function normalizePath(pathname) {
  if (!pathname || pathname === "/") return "/";
  const trimmed = pathname.replace(/\/+$/, "");
  return trimmed || "/";
}

/** True for a path the application routes itself; anything else is left to the browser. */
export function isAppPath(pathname) {
  const cleaned = normalizePath(pathname);
  return cleaned === DASHBOARD || cleaned.startsWith(`${DASHBOARD}/`);
}

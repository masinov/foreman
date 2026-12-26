import { SPRINT_STATUSES } from "../api/sprints";
import { GROUPS, orderTasks, stageOf } from "../pages/sprint/taskStage";
import { workWords } from "../pages/shared/workWords";
import { paths } from "./paths";

// The bar's tree (docs/design/dashboard-v7/README.md, "The tree"): which nodes
// there are, and which one a page is at. No React here: Bar.jsx draws it.
//
// A node is a place, with an address. It is here only when its page exists,
// and only when the person can open it. A page's tabs and long lists are never
// nodes.

/** Tasks listed under an active sprint, before "All N tasks" (question 2). */
export const TASK_CAP = 8;
/** Planned sprints listed, closed (question 3); more are on the project's page. */
export const PLANNED_CAP = 5;

const sprintNode = (sprintId) => `sprint:${sprintId}`;
const taskNode = (taskId) => `task:${taskId}`;

/** The Workspace group. `needsYou` is counted across the person's projects. */
export function workspaceNodes({ projects = null, session = null } = {}) {
  const needsYou = (projects ?? []).reduce((sum, project) => sum + (project.needs_you ?? 0), 0);
  return [
    { id: "projects", icon: "folder", label: "Projects", href: paths.workspace(), count: needsYou || null, attention: true },
    // The server's workers and its registry of resources are an administrator's (ADR-0047, ADR-0051).
    session?.is_administrator ? { id: "machines", icon: "machines", label: "Machines and workers", href: paths.machines() } : null,
    { id: "definitions", icon: "branch", label: "Roles and workflows", href: paths.definitions() },
    // The accounts are an administrator's to see and manage (ADR-0050).
    session?.is_administrator ? { id: "people", icon: "people", label: "People", href: paths.people() } : null,
    { id: "workspace-settings", icon: "settings", label: "Settings", href: paths.workspaceSettings() },
  ].filter(Boolean);
}

/** A sprint's tasks that are under way or need the person, in the order the sprint's page lists them. */
function tasksUnderWay(tasks, engine) {
  return orderTasks(tasks ?? []).filter((task) => stageOf(task, engine).group <= GROUPS.running);
}

/** The line that leads to the sprint itself, so it is never the current place. */
function allTasks(sprint) {
  const total = sprint.task_counts?.total ?? 0;
  if (!total) return null;
  return {
    id: `all:${sprint.id}`,
    label: total === 1 ? "1 task" : `All ${total} tasks`,
    href: paths.sprint(sprint.id),
    more: true,
  };
}

function activeSprint(sprint, project, tasks) {
  const { tone, text } = workWords(project.work);
  const listed = tasksUnderWay(tasks, project.engine)
    .slice(0, TASK_CAP)
    .map((task) => {
      const stage = stageOf(task, project.engine);
      return {
        id: taskNode(task.id),
        key: task.task_key,
        label: task.title,
        href: paths.task(task.id),
        // Here there is no room for the word: a dot has its colour.
        dot: true,
        tone: stage.tone,
        status: stage.word,
      };
    });
  return {
    id: sprintNode(sprint.id),
    label: sprint.title,
    href: paths.sprint(sprint.id),
    tone,
    status: text,
    startsOpen: true,
    children: [...listed, allTasks(sprint)].filter(Boolean),
  };
}

function plannedSprint(sprint) {
  return {
    id: sprintNode(sprint.id),
    label: sprint.title,
    href: paths.sprint(sprint.id),
    startsOpen: false,
    children: [allTasks(sprint)].filter(Boolean),
  };
}

/**
 * The project's tree. `queue` is its active and planned sprints in the order
 * they run, `tasks` the active sprint's (by sprint id), `finished` how many
 * sprints have finished; each may still be null while it loads.
 */
export function projectNodes(project, { queue = null, tasks = {}, finished = null } = {}) {
  const active = (queue ?? []).filter((sprint) => sprint.status === SPRINT_STATUSES.active);
  const planned = (queue ?? []).filter((sprint) => sprint.status === SPRINT_STATUSES.planned);
  return [
    {
      id: "sprints",
      icon: "clock",
      label: "Sprints",
      href: paths.project(project.id),
      startsOpen: true,
      children: [
        ...active.map((sprint) => activeSprint(sprint, project, tasks[sprint.id])),
        ...planned.slice(0, PLANNED_CAP).map(plannedSprint),
        {
          id: "finished",
          label: "Finished sprints",
          href: paths.projectFinishedSprints(project.id),
          count: finished || null,
        },
      ],
    },
    {
      id: "backlog",
      icon: "inbox",
      label: "Backlog",
      href: paths.projectBacklog(project.id),
      // What needs the person there, never the accepted work (question 12).
      count: project.backlog_needs_you || null,
      attention: true,
    },
    { id: "activity", icon: "activity", label: "Activity", href: paths.projectActivity(project.id) },
    { id: "resources", icon: "resources", label: "Resources", href: paths.projectResources(project.id) },
    { id: "project-settings", icon: "settings", label: "Settings", href: paths.projectSettings(project.id) },
  ];
}

function sprintTrail(sprintId, sprint, queue) {
  const queued = (queue ?? []).some((entry) => entry.id === sprintId);
  // Not loaded, or there is no such sprint: it is not known to be this project's.
  if (!queued && !sprint) return [];
  if (!queued && sprint?.status === SPRINT_STATUSES.completed) return ["sprints", "finished", sprintNode(sprintId)];
  return ["sprints", sprintNode(sprintId)];
}

/**
 * Where a page is in the tree: node ids from the outermost to the page's own,
 * whether or not each is in the bar. `nearest` picks the one to select.
 */
export function trailOf(route, params, { sprint = null, task = null, queue = null } = {}) {
  switch (route.name) {
    case "workspace":
      return ["projects"];
    case "definitions":
      return ["definitions"];
    case "machines":
    case "machines-resources":
      return ["machines"];
    // One worker or one resource is a place of its own, below its list and never in the bar.
    case "worker":
      return ["machines", `worker:${params.workerName}`];
    case "machine-resource":
      return ["machines", `resource:${params.resourceName}`];
    case "people":
      return ["people"];
    case "workspace-settings":
      return ["workspace-settings"];
    case "device":
      // Signing in the command line makes one of the person's own tokens, which Settings lists.
      return ["workspace-settings", "device"];
    case "project":
      return ["sprints"];
    case "project-finished":
      return ["sprints", "finished"];
    case "project-activity":
      return ["activity"];
    case "project-resources":
      return ["resources"];
    case "project-resource":
      return ["resources", `resource:${params.resourceName}`];
    case "project-backlog":
    case "project-findings":
    case "project-notes":
      return ["backlog"];
    default:
  }
  if (route.name.startsWith("project-settings")) return ["project-settings"];
  if (route.level === "sprint") return sprintTrail(params.sprintId, sprint, queue);
  if (route.level === "task" && task) {
    if (task.in_backlog) return ["backlog", taskNode(task.id)];
    return [...sprintTrail(task.sprint_id, sprint, queue), taskNode(task.id)];
  }
  return [];
}

/** Whether a node's children show: as the person left it, else as it starts. */
export function isOpen(node, opened) {
  return Boolean(node.children?.length) && (opened[node.id] ?? Boolean(node.startsOpen));
}

/** The ids of the nodes on screen, given which ones the person opened or closed. */
export function visibleIds(nodes, opened, into = new Set()) {
  for (const node of nodes) {
    into.add(node.id);
    if (isOpen(node, opened)) visibleIds(node.children, opened, into);
  }
  return into;
}

/** The innermost place of a trail that is on screen: `{ id, exact }`, `exact` when it is the page itself. */
export function nearest(trail, visible) {
  for (let index = trail.length - 1; index >= 0; index -= 1) {
    if (visible.has(trail[index])) return { id: trail[index], exact: index === trail.length - 1 };
  }
  return { id: null, exact: false };
}

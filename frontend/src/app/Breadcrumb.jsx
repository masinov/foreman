import React from "react";

import { getSprint } from "../api/sprints";
import { getTask } from "../api/tasks";
import { useResource } from "../api/useResource";
import { getWorkspace } from "../api/workspace";
import { Menu } from "../ui/Menu";
import { paths } from "./paths";
import { Link, useRoute } from "./router";

// A crumb shows a name or nothing. An id standing in for a name flashes on
// screen and then changes, which reads as a glitch.
function useLabel(key, load, pick) {
  const { data } = useResource(key, load, { enabled: Boolean(key[1]) });
  return (data && pick(data)) || "";
}

function useProjects() {
  const { data } = useResource(["workspace"], getWorkspace);
  return data ? data.projects : null;
}

/**
 * The project in the breadcrumb, as a switcher: a menu of every project with
 * what waits for a person in each, going to the chosen project.
 */
function ProjectSwitcher({ projectId, current = true }) {
  const projects = useProjects();
  const project = projects?.find((entry) => entry.id === projectId);
  const name = project?.name || "";
  if (!projects || projects.length === 0) {
    return (
      <span className="breadcrumb__current" aria-current={current ? "page" : undefined}>
        {name}
      </span>
    );
  }
  return (
    <Menu
      label="Projects"
      triggerClassName="breadcrumb__current breadcrumb__switcher"
      aria-current={current ? "page" : undefined}
      trigger={
        <>
          <span>{name}</span>
          {project?.needs_you > 0 ? (
            <span className="breadcrumb__count">
              {project.needs_you}
              <span className="visually-hidden"> need you</span>
            </span>
          ) : null}
        </>
      }
      items={projects.map((entry) => ({
        key: entry.id,
        label: entry.name,
        detail: entry.needs_you > 0 ? entry.needs_you : null,
        href: paths.project(entry.id),
        current: entry.id === projectId,
      }))}
    />
  );
}

function SprintProjectCrumb({ sprintId }) {
  const { data: sprint } = useResource(["sprint", sprintId], (client, options) => getSprint(client, sprintId, options));
  if (!sprint?.project_id) return null;
  return <ProjectLinkItem projectId={sprint.project_id} />;
}

/** A link to a project with what waits for a person there, as its own list item. */
function ProjectLinkItem({ projectId }) {
  const projects = useProjects();
  const project = projects?.find((entry) => entry.id === projectId);
  if (!project?.name) return null;
  return (
    <li className="breadcrumb__item">
      <Link className="breadcrumb__link breadcrumb__project" href={paths.project(projectId)}>
        <span>{project.name}</span>
        {project.needs_you > 0 ? (
          <span className="breadcrumb__count">
            {project.needs_you}
            <span className="visually-hidden"> need you</span>
          </span>
        ) : null}
      </Link>
    </li>
  );
}

function SprintLeafCrumb({ sprintId }) {
  const title = useLabel(["sprint", sprintId], (client, options) => getSprint(client, sprintId, options), (s) => s.title);
  if (!title) return null;
  return (
    <li className="breadcrumb__item">
      <span className="breadcrumb__current" aria-current="page">
        {title}
      </span>
    </li>
  );
}

function TaskLeafCrumb({ taskId }) {
  const title = useLabel(["task", taskId], (client, options) => getTask(client, taskId, options), (t) => t.task_key || t.title);
  if (!title) return null;
  return (
    <li className="breadcrumb__item">
      <span className="breadcrumb__current" aria-current="page">
        {title}
      </span>
    </li>
  );
}

/**
 * The project and the sprint above a task, as links. A task in the backlog
 * has the project's Backlog where a sprint would be. Until the task says
 * where it belongs, nothing shows.
 */
function TaskParentCrumb({ taskId, level }) {
  const { data: task } = useResource(["task", taskId], (client, options) => getTask(client, taskId, options));
  const sprintId = level === "sprint" && task && !task.in_backlog ? task.sprint_id : null;
  const { data: sprint } = useResource(
    ["sprint", sprintId],
    (client, options) => getSprint(client, sprintId, options),
    { enabled: Boolean(sprintId) },
  );
  if (!task?.project_id) return null;
  if (level === "project") {
    return <ProjectLinkItem projectId={task.project_id} />;
  }
  if (task.in_backlog) {
    return (
      <li className="breadcrumb__item">
        <Link className="breadcrumb__link" href={paths.projectBacklog(task.project_id)}>
          Backlog
        </Link>
      </li>
    );
  }
  if (!sprint?.title) return null;
  return (
    <li className="breadcrumb__item">
      <Link className="breadcrumb__link" href={paths.sprint(task.sprint_id)}>
        {sprint.title}
      </Link>
    </li>
  );
}

/**
 * The levels of the current route, below the workspace. The wordmark beside
 * the breadcrumb is the one way to the workspace; there is no "Workspace"
 * step and no "All projects" entry, each of which would be a second link to
 * the same page. On the workspace page itself the breadcrumb is empty.
 */
export function crumbsFor(route, params) {
  switch (route.level) {
    case "project": {
      if (route.name.startsWith("project-settings")) {
        return [
          { key: "project", ownItem: <ProjectLinkItem projectId={params.projectId} /> },
          { key: "settings", href: paths.projectSettings(params.projectId), label: "Settings" },
        ];
      }
      // The backlog is a place below the project, like a sprint: it has its
      // own page, so it has its own step. A tab is not a place and never
      // appears here.
      if (route.name === "project-backlog" || route.name === "project-findings") {
        return [
          { key: "project", ownItem: <ProjectLinkItem projectId={params.projectId} /> },
          { key: "backlog", href: paths.projectBacklog(params.projectId), label: "Backlog" },
        ];
      }
      return [{ key: "project", custom: <ProjectSwitcher projectId={params.projectId} /> }];
    }
    case "sprint":
      return [
        { key: "project", ownItem: <SprintProjectCrumb sprintId={params.sprintId} /> },
        { key: "sprint", ownItem: <SprintLeafCrumb sprintId={params.sprintId} /> },
      ];
    case "task":
      return [
        { key: "project", ownItem: <TaskParentCrumb taskId={params.taskId} level="project" /> },
        { key: "sprint", ownItem: <TaskParentCrumb taskId={params.taskId} level="sprint" /> },
        { key: "task", ownItem: <TaskLeafCrumb taskId={params.taskId} /> },
      ];
    default:
      if (route.name === "workspace-settings") {
        return [{ key: "settings", href: paths.workspaceSettings(), label: "Workspace settings" }];
      }
      if (route.name === "device") {
        return [{ key: "device", href: null, label: "Sign in the command line" }];
      }
      if (route.name === "not-found") {
        return [{ key: "not-found", href: null, label: "Not found" }];
      }
      return [];
  }
}

export function Breadcrumb() {
  const { route, params } = useRoute();
  const crumbs = crumbsFor(route, params);
  return (
    <nav className="breadcrumb" aria-label="Breadcrumb">
      <ol className="breadcrumb__list">
        {crumbs.map((crumb, index) => {
          if (crumb.ownItem) return <React.Fragment key={crumb.key}>{crumb.ownItem}</React.Fragment>;
          const last = index === crumbs.length - 1;
          return (
            <li key={crumb.key} className="breadcrumb__item">
              {crumb.custom ? (
                crumb.custom
              ) : last || !crumb.href ? (
                <span className="breadcrumb__current" aria-current={last ? "page" : undefined}>
                  {crumb.label}
                </span>
              ) : (
                <Link className="breadcrumb__link" href={crumb.href}>
                  {crumb.label}
                </Link>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

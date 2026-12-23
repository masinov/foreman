import React from "react";

import { paths } from "./paths";
import { Link } from "./router";

const NUMBERED = /^(Sprint \d+):/;

/** "Sprint 58" of "Sprint 58: Several tasks at once"; a title without a number is whole. */
export function sprintStep(title) {
  return NUMBERED.exec(title ?? "")?.[1] ?? title ?? "";
}

/**
 * The steps to a page, from the project, or from the workspace on a page that
 * is in no project: `[{ key, label, href, title?, long? }]`, the last one the page
 * itself. A tab is not a place, so it is never a step. `long` is a title, which
 * gives way before the names and keys beside it.
 *
 * A step shows a name or nothing: an id standing in for a name that has not
 * loaded would flash on screen and then change.
 */
export function pathSteps(route, params, { ownProjectId, ownProject, sprint, task }) {
  if (route.level === "workspace") {
    const home = { key: "workspace", label: "Workspace", href: paths.workspace() };
    const machines = { key: "machines", label: "Machines and workers", href: paths.machines() };
    if (route.name === "machines" || route.name === "machines-resources") return [home, machines];
    if (route.name === "worker") {
      return [home, machines, { key: "worker", label: params.workerName, href: paths.worker(params.workerName) }];
    }
    if (route.name === "machine-resource") {
      return [home, machines, { key: "resource", label: params.resourceName, href: null }];
    }
    const page = {
      definitions: { label: "Roles and workflows", href: paths.definitions() },
      people: { label: "People", href: paths.people() },
      "workspace-settings": { label: "Settings", href: paths.workspaceSettings() },
      device: { label: "Sign in the command line", href: paths.device() },
      // Until the thing is found, whose page then takes this one's place.
      key: { label: params.key, href: null },
      "not-found": { label: "Not found", href: null },
    }[route.name];
    return page ? [home, { key: route.name, ...page }] : [home];
  }

  const project = { key: "project", label: ownProject?.name, href: ownProjectId ? paths.project(ownProjectId) : null };
  const below = [];
  if (route.level === "project") {
    if (route.name.startsWith("project-settings")) {
      below.push({ key: "settings", label: "Settings", href: paths.projectSettings(params.projectId) });
    } else if (["project-backlog", "project-findings", "project-notes"].includes(route.name)) {
      below.push({ key: "backlog", label: "Backlog", href: paths.projectBacklog(params.projectId) });
    } else if (route.name === "project-activity") {
      below.push({ key: "activity", label: "Activity", href: paths.projectActivity(params.projectId) });
    } else if (route.name === "project-resources" || route.name === "project-resource") {
      below.push({ key: "resources", label: "Resources", href: paths.projectResources(params.projectId) });
      if (route.name === "project-resource") below.push({ key: "resource", label: params.resourceName, href: null });
    } else if (route.name === "project-finished") {
      below.push({ key: "finished", label: "Finished sprints", href: paths.projectFinishedSprints(params.projectId) });
    }
  } else {
    if (task?.in_backlog) {
      below.push({ key: "backlog", label: "Backlog", href: paths.projectBacklog(task.project_id) });
    } else if (sprint) {
      below.push({ key: "sprint", label: sprintStep(sprint.title), title: sprint.title, href: paths.sprint(sprint.id), long: true });
    }
    if (route.level === "task") {
      below.push({
        key: "task",
        label: task?.task_key || task?.title,
        title: task?.title,
        href: task ? paths.task(task.id) : null,
      });
    }
  }
  return [project, ...below].filter((step) => step.label);
}

/** Where the page is, in the strip on every page and at every width (navigation question 1). */
export function Path({ route, params, navigation }) {
  const steps = pathSteps(route, params, navigation);
  return (
    <nav className="path" aria-label="Where you are">
      <ol className="path__list">
        {steps.map((step, index) => {
          const last = index === steps.length - 1;
          return (
            <li key={step.key} className={step.long ? "path__step path__step--title" : "path__step"}>
              {last ? (
                <span className="path__here" aria-current="page" title={step.title}>
                  {step.label}
                </span>
              ) : (
                <Link className="path__link" href={step.href} title={step.title}>
                  {step.label}
                </Link>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

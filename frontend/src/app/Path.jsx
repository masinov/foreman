import React from "react";

import { Icon } from "../ui/Icon";
import { paths } from "./paths";
import { Link } from "./router";

/**
 * The page a page is inside, `{ label, href, key? }`, or null for one that
 * stands on its own, which has no path (docs/design/dashboard-v7/README.md,
 * "Second round"). `here` is what names the page where its title is not in the
 * top bar: a task's key.
 *
 * A step shows a name or nothing: an id standing in for a name that has not
 * loaded would flash on screen and then change.
 */
export function parentOf(route, params, { sprint = null, task = null } = {}) {
  if (route.name === "worker") return { label: "Resources", href: paths.machines() };
  if (route.name === "machine-resource") return { label: "Resources", href: paths.machinesResources() };
  if (route.name === "project-resource") return { label: "Resources", href: paths.projectResources(params.projectId) };
  if (route.name === "project-finished") return { label: "Sprints", href: paths.projectSprints(params.projectId) };
  if (route.level === "sprint") return sprint ? { label: "Sprints", href: paths.projectSprints(sprint.project_id) } : null;
  if (route.level !== "task" || !task) return null;
  const here = task.task_key || task.title;
  if (task.in_backlog || !task.sprint_id) return { label: "Backlog", href: paths.projectBacklog(task.project_id), here };
  return sprint ? { label: sprint.title, href: paths.sprint(sprint.id), here } : null;
}

/** The path in the top bar: the page this one is inside. On a phone it is the way back. */
export function Path({ parent, phone }) {
  if (!parent) return null;
  return (
    <nav className="path" aria-label="Where you are">
      {phone ? (
        <Link className="strip__menu" href={parent.href} aria-label={`Back to ${parent.label}`}>
          <Icon name="chevron-left" />
        </Link>
      ) : (
        <>
          <Link className="path__link" href={parent.href} title={parent.label}>
            {parent.label}
          </Link>
          <span className="path__slash" aria-hidden="true">
            /
          </span>
        </>
      )}
      {parent.here ? (
        <span className="path__here" aria-current="page">
          {parent.here}
        </span>
      ) : null}
    </nav>
  );
}

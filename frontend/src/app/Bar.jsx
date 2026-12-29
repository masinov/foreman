import React, { useLayoutEffect, useRef } from "react";

import { Icon } from "../ui/Icon";
import { Waiting } from "../ui/Waiting";
import { Logo } from "../ui/Logo";
import { paths } from "./paths";
import { ProjectSwitcher } from "./ProjectSwitcher";
import { Link } from "./router";
import { UserMenu } from "./UserMenu";

function Entry({ place, selected }) {
  const current = selected?.id === place.id;
  return (
    <li className={current ? "node node--current" : "node"}>
      <Link
        className="node__link"
        href={place.href}
        // The page itself, or the nearest entry to a page that has none.
        aria-current={current ? (selected.exact ? "page" : "true") : undefined}
      >
        <Icon name={place.icon} />
        <span className="node__label">{place.label}</span>
        {place.count ? (
          <Waiting count={place.count} before=", " after=" need you" />
        ) : null}
      </Link>
    </li>
  );
}

/**
 * The bar (docs/design/dashboard-v7/README.md, "Second round"): one level at a
 * time. On a page of the workspace it has the workspace's pages; in a project,
 * the way back to all of them, the project with the list of the others, and
 * the project's own pages. Who is signed in is at its foot. In a drawer
 * `drawerHead` stands for the wordmark's row.
 */
export function Bar({ navigation, drawerHead = null, onHide, hideRef }) {
  const { projects, project, inProject, places, selected, reloadProjects } = navigation;
  const root = useRef(null);

  // The entries of the other level take these ones' place: the focus that was on one goes to the selected.
  const level = inProject ? (project?.id ?? "project") : "workspace";
  const held = useRef(false);
  held.current = Boolean(root.current?.contains(document.activeElement));
  useLayoutEffect(() => {
    if (held.current && document.activeElement === document.body) {
      (root.current.querySelector("[aria-current]") ?? root.current.querySelector("a"))?.focus();
    }
  }, [level]);

  return (
    <>
      {drawerHead ?? (
        <div className="bar__head">
          <Link className="bar__home" href={paths.workspace()} aria-label="Foreman">
            <Logo />
          </Link>
          <button type="button" ref={hideRef} className="strip__menu" aria-label="Hide the bar" title="Hide the bar" onClick={onHide}>
            <Icon name="panel-left" />
          </button>
        </div>
      )}
      <nav className="bar__scroll" aria-label={inProject ? (project?.name ?? "Project") : "Workspace"} ref={root}>
        <div className="bar__menu">
        {inProject ? (
          <>
            <Link className="bar__back" href={paths.workspace()}>
              <Icon name="chevron-left" />
              All projects
            </Link>
            {project ? <ProjectSwitcher projects={projects} project={project} onOpen={reloadProjects} /> : null}
          </>
        ) : null}
        <ul className="bar__places">
          {places.map((place) => (
            <Entry key={place.id} place={place} selected={selected} />
          ))}
        </ul>
        </div>
      </nav>
      <div className="bar__foot">
        <UserMenu />
      </div>
    </>
  );
}

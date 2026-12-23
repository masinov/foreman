import React, { useCallback, useState } from "react";

import { Icon } from "../ui/Icon";
import { Logo } from "../ui/Logo";
import { Find } from "./Find";
import { paths } from "./paths";
import { ProjectSwitcher } from "./ProjectSwitcher";
import { Link } from "./router";
import { nearest, visibleIds } from "./tree";
import { Tree } from "./Tree";
import { UserMenu } from "./UserMenu";

/** Which nodes the person opened or closed, by id. Kept by the frame, so hiding the bar does not lose it. */
export function useOpened() {
  const [opened, setOpened] = useState({});
  const toggle = useCallback((id, open) => setOpened((all) => ({ ...all, [id]: open })), []);
  return [opened, toggle];
}

/**
 * The bar (docs/design/dashboard-v7/README.md, "The frame"): the wordmark and
 * the control that puts the bar away, the find field, the Workspace group, the project and its
 * tree, and who is signed in at its foot. It is the navigation: a tree of the
 * places there are, on every page.
 */
export function Bar({ navigation, opened, onToggle, drawer, onClose, closeRef, findRef, onLeaveFind }) {
  const { projects, project, workspaceTree, projectTree, trail, reloadProjects } = navigation;
  const visible = visibleIds(projectTree, opened, visibleIds(workspaceTree, opened));
  const selected = nearest(trail, visible);
  const shared = { opened, onToggle, selected };
  return (
    <>
      <div className="bar__head">
        <Link className="bar__home" href={paths.workspace()} aria-label="Foreman" title="Workspace: all projects">
          <Logo />
        </Link>
        <button
          type="button"
          ref={closeRef}
          className="bar__close"
          aria-label={drawer ? "Close the menu" : "Hide the bar"}
          title={drawer ? undefined : "Hide the bar"}
          onClick={onClose}
        >
          <Icon name={drawer ? "close" : "panel-left"} />
        </button>
      </div>
      <Find projects={projects} project={project} fieldRef={findRef} onLeave={onLeaveFind} />
      <nav className="bar__scroll" aria-label="Foreman">
        <p className="bar__group" id="bar-workspace">
          Workspace
        </p>
        <Tree labelledBy="bar-workspace" nodes={workspaceTree} {...shared} />
        {project ? (
          <div className="bar__project">
            <ProjectSwitcher projects={projects} project={project} onOpen={reloadProjects} />
            {/* Another project's tree is another tree: none of its state carries over. */}
            <Tree key={project.id} label={project.name} nodes={projectTree} {...shared} />
          </div>
        ) : null}
      </nav>
      <div className="bar__foot">
        <UserMenu />
      </div>
    </>
  );
}

import { DevicePage } from "../pages/account/DevicePage";
import { SetPasswordPage } from "../pages/account/SetPasswordPage";
import { KeyPage } from "../pages/find/KeyPage";
import { MachineResourcePage, MachinesPage, WorkerPage } from "../pages/machines/MachinesPage";
import {
  ProjectActivityPage,
  ProjectBacklogPage,
  ProjectPage,
  ProjectResourcePage,
  ProjectResourcesPage,
  ProjectSprintsPage,
} from "../pages/project/ProjectPages";
import { ProjectNotesMoved, ProjectSettingsPage } from "../pages/settings/SettingsPages";
import { SprintPage } from "../pages/sprint/SprintPages";
import { TaskPage } from "../pages/task/TaskPages";
import { DefinitionsPage } from "../pages/workspaceSettings/DefinitionsPage";
import { PeoplePage } from "../pages/workspaceSettings/PeoplePage";
import { WorkspaceSettingsPage } from "../pages/workspaceSettings/WorkspaceSettingsPage";
import { WorkspacePage } from "../pages/workspace/WorkspacePage";

// Routes that have a rebuilt page. Every other route in ROUTES renders the
// shared "being rebuilt" page until its slice lands.
//
// The addresses of one thing's tabs share one page component, which is given
// the route's name and shows the tab for it. That is what keeps the head of
// the page in place, and what it has loaded, when only the tab changes.
export const BUILT_PAGES = {
  workspace: WorkspacePage,
  "workspace-settings": WorkspaceSettingsPage,
  definitions: DefinitionsPage,
  people: PeoplePage,
  machines: MachinesPage,
  "machines-resources": MachinesPage,
  "machine-resource": MachineResourcePage,
  worker: WorkerPage,
  device: DevicePage,
  project: ProjectPage,
  "project-sprints": ProjectSprintsPage,
  "project-backlog": ProjectBacklogPage,
  "project-findings": ProjectBacklogPage,
  "project-notes": ProjectNotesMoved,
  "project-activity": ProjectActivityPage,
  "project-resources": ProjectResourcesPage,
  "project-resource": ProjectResourcePage,
  "project-finished": ProjectSprintsPage,
  "project-settings": ProjectSettingsPage,
  "project-settings-workflow": ProjectSettingsPage,
  "project-settings-roles": ProjectSettingsPage,
  "project-settings-people": ProjectSettingsPage,
  "project-settings-notes": ProjectSettingsPage,
  sprint: SprintPage,
  "sprint-board": SprintPage,
  "sprint-activity": SprintPage,
  "sprint-checks": SprintPage,
  task: TaskPage,
  "task-timeline": TaskPage,
  "task-changes": TaskPage,
  "task-checks": TaskPage,
  "task-activity": TaskPage,
  key: KeyPage,
};

// Pages for someone who is not signed in (the routes marked `signedOut`).
// The application draws them outside its sign-in and its shell.
export const SIGNED_OUT_PAGES = {
  "set-password": SetPasswordPage,
};

// The page a route belongs to, where several routes are tabs of one page.
const TAB_OF = {
  "machines-resources": "machines",
  "project-findings": "project-backlog",
  "project-settings-workflow": "project-settings",
  "project-settings-roles": "project-settings",
  "project-settings-people": "project-settings",
  "project-settings-notes": "project-settings",
  "sprint-board": "sprint",
  "sprint-activity": "sprint",
  "sprint-checks": "sprint",
  "task-timeline": "task",
  "task-changes": "task",
  "task-checks": "task",
  "task-activity": "task",
};

/**
 * What identifies the page on screen: the same for every tab of one thing,
 * different for another thing or another kind of page. A page's state is
 * reset when this changes and kept when only the tab does.
 */
export function pageKey(routeName, params) {
  return `${TAB_OF[routeName] ?? routeName}:${JSON.stringify(params)}`;
}

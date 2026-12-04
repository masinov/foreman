import { getSession } from "../../api/access";
import { canChangeProject } from "../../api/people";
import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";

/** What every settings tab says to a member in place of the controls it holds back. */
export const OWNERS_ONLY = "Only an owner of this project or an administrator changes its settings.";

/** The same for the workspace's own workflows and roles, every project's defaults. */
export const ADMINISTRATORS_ONLY = "Only an administrator changes the workspace's workflows and roles.";

/**
 * Whether the person signed in may change this project's settings: its owners
 * and administrators may, a member may not (ADR-0050 section 2). The API
 * refuses a member either way; this is so the page does not offer what would
 * be refused. True until the project is read.
 */
export function useCanChangeProject(projectId) {
  const workspace = useResource(["workspace"], getWorkspace);
  const project = workspace.data?.projects.find((entry) => entry.id === projectId) ?? null;
  return canChangeProject(project);
}

/**
 * Whether the person may save or reset a workflow or a role: a project's are
 * its owners' and administrators', the workspace's (`projectId` null) are an
 * administrator's. The workspace's are not offered until the session is read.
 */
export function useCanEditDefinitions(projectId) {
  const ofProject = useCanChangeProject(projectId);
  const session = useResource(["session"], getSession, { enabled: !projectId });
  return projectId ? ofProject : Boolean(session.data?.is_administrator);
}

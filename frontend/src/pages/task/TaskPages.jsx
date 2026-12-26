import React from "react";

import { FOUND, readKey } from "../../api/find";
import { getTask } from "../../api/tasks";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { useRoute } from "../../app/router";
import { KeyPage } from "../find/KeyPage";
import { ActivityTab } from "./ActivityTab";
import { ChangesTab } from "./ChangesTab";
import { ChecksTab } from "./ChecksTab";
import { OverviewTab } from "./OverviewTab";
import { TaskLayout } from "./TaskLayout";
import { TimelineTab } from "./TimelineTab";

// The tab each of a task's addresses shows.
const TABS = {
  task: OverviewTab,
  "task-timeline": TimelineTab,
  "task-changes": ChangesTab,
  "task-checks": ChecksTab,
  "task-activity": ActivityTab,
};

// Where a task's own page has that tab.
const PLACES = {
  task: paths.task,
  "task-timeline": paths.taskTimeline,
  "task-changes": paths.taskChanges,
  "task-checks": paths.taskChecks,
  "task-activity": paths.taskActivity,
};

/**
 * /dashboard/tasks/{id} and its /timeline, /changes, /checks and /activity: one page.
 * The title, the decision and the tab bar stay as they are when the tab
 * changes; only what is under the tab bar is replaced.
 *
 * A key where the id goes (/dashboard/tasks/FOR-387/checks) leads to the same
 * tab at the task's own address, as /dashboard/{key} leads to its page: the
 * frame knows a task by its id. An id can look like a key ("task-1"), so the
 * server says which it is.
 */
export function TaskPage({ params, routeName }) {
  const { query } = useRoute();
  const likeKey = readKey(params.taskId)?.kind === FOUND.task;
  const named = useResource(["task", params.taskId], (client, options) => getTask(client, params.taskId, options), {
    enabled: likeKey,
  });
  const slow = useDelayedFlag(likeKey && !named.data && !named.error);
  if (likeKey && named.data?.id !== params.taskId) {
    if (!named.data && !named.error) return slow ? <p className="notice">Looking for {params.taskId}…</p> : null;
    const search = String(query) ? `?${query}` : "";
    return <KeyPage params={{ key: params.taskId }} placeOf={(found) => `${(PLACES[routeName] ?? paths.task)(found.id)}${search}`} />;
  }
  const Tab = TABS[routeName] ?? OverviewTab;
  return <TaskLayout taskId={params.taskId}>{(props) => <Tab {...props} />}</TaskLayout>;
}

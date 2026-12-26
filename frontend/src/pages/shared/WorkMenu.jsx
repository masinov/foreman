import React, { useEffect } from "react";

import { useDataRefresh } from "../../api/ApiProvider";
import { startWorker } from "../../api/engine";
import { pauseSprint, resumeSprint, stopSprint, unblockSprint } from "../../api/holds";
import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { usePhone } from "../../app/frame";
import { paths } from "../../app/paths";
import { useRoute } from "../../app/router";
import { Menu } from "../../ui/Menu";
import { Status } from "../../ui/Status";
import { useHoldAction } from "./useHoldAction";
import { changedSentence, workControls, workWords } from "./workWords";

/**
 * The project's work (ADR-0043) in the strip on every page of a project: the
 * active sprint's status line, as a menu of what applies (Resume, Pause, Stop,
 * Unblock, Start worker). Block takes a reason and is on the sprint's page. On
 * a phone the strip has room for the dot alone, so the menu begins with the
 * line.
 */
const SPRINT_ROUTES = new Set(["sprint", "sprint-board", "sprint-activity"]);

export function WorkMenu({ projectId, viewedSprintId = null }) {
  const { refresh } = useDataRefresh();
  const route = useRoute();
  const phone = usePhone();
  const workspace = useResource(["workspace"], getWorkspace);
  const { busy, notice, setNotice, act } = useHoldAction({
    onChanged: () => {
      workspace.reload();
      refresh();
    },
  });

  useEffect(() => {
    setNotice(null);
  }, [route.pathname, setNotice]);

  const project = workspace.data?.projects.find((item) => item.id === projectId) ?? null;
  if (!project) return null;
  const activeSprint = project.active_sprint ?? null;
  const sprintId = activeSprint?.id ?? null;
  const work = project.work ?? null;
  const { tone, text, detail } = workWords(work);
  const applies = sprintId ? workControls(work) : {};
  const keys = (result) => result?.task_keys ?? [];
  const routeName = route.route?.name;
  const pageSprintId = viewedSprintId ?? (SPRINT_ROUTES.has(routeName) ? route.params?.sprintId : null);
  const viewingOtherSprint = Boolean(pageSprintId && sprintId && pageSprintId !== sprintId);
  const workspaceBlocked = work?.state === "blocked" && work?.scope === "workspace";

  const actionItems = [
    applies.unblock
      ? { key: "unblock", label: "Unblock", onSelect: () => act("unblock", (c) => unblockSprint(c, sprintId), () => `Unblocked ${activeSprint.title || "the sprint"}.`) }
      : null,
    applies.resume
      ? { key: "resume", label: "Resume", onSelect: () => act("resume", (c) => resumeSprint(c, sprintId), (r) => changedSentence("Resumed", keys(r))) }
      : null,
    applies.pause
      ? { key: "pause", label: "Pause", onSelect: () => act("pause", (c) => pauseSprint(c, sprintId), (r) => changedSentence("Paused", keys(r))) }
      : null,
    applies.stop
      ? {
          key: "stop",
          label: "Stop",
          divider: Boolean(applies.unblock || applies.resume || applies.pause),
          onSelect: () => act("stop", (c) => stopSprint(c, sprintId), (r) => changedSentence("Stopped", keys(r))),
        }
      : null,
    work?.no_worker
      ? {
          key: "worker",
          label: "Start worker",
          divider: Boolean(applies.unblock || applies.resume || applies.pause || applies.stop),
          onSelect: () => act("worker", (c) => startWorker(c, projectId), () => "Starting a worker."),
        }
      : null,
  ].filter(Boolean);

  const items = [
    phone ? { key: "line", kind: "note", label: text } : null,
    viewingOtherSprint && actionItems.length
      ? { key: "scope-heading", kind: "heading", label: `Active sprint: ${activeSprint.title || sprintId}` }
      : null,
    workspaceBlocked && detail ? { key: "blocked-detail", kind: "note", label: detail } : null,
    workspaceBlocked ? { key: "open-workspace", label: "Unblock on Workspace", href: paths.workspace() } : null,
    ...actionItems,
  ].filter(Boolean);

  const selectableLabels = items
    .filter((item) => item.kind !== "heading" && item.kind !== "note")
    .map((item) => item.label);

  return (
    <div className="work-menu">
      {notice ? (
        <span className="work-menu__notice work-menu__notice--error" role="alert" title={notice}>
          {notice}
        </span>
      ) : null}
      <Menu
        label="Work"
        caret={false}
        triggerClassName="work-menu__trigger"
        triggerLabel={`Work: ${text}. ${selectableLabels.length ? selectableLabels.join(", ") : "Nothing to do"}`}
        disabled={busy || items.length === 0}
        trigger={<Status tone={tone} dot>{text}</Status>}
        items={items}
      />
    </div>
  );
}

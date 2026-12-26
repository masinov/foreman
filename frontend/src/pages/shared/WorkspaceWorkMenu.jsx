import React, { useState } from "react";

import { useDataRefresh } from "../../api/ApiProvider";
import { pauseAll, resumeAll, unblockAll } from "../../api/holds";
import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { usePhone } from "../../app/frame";
import { Menu } from "../../ui/Menu";
import { Status } from "../../ui/Status";
import { StopAllDialog, workspaceControls } from "../workspace/WorkspaceHoldControls";
import { useHoldAction } from "./useHoldAction";
import { changedSentence, workspaceWorkWords } from "./workWords";

/**
 * The work of every project (ADR-0043) in the strip on the workspace's pages:
 * "Working on 4 tasks in 2 projects", as a menu of what applies to all of it.
 * The controls are an administrator's (ADR-0050); anyone else reads the line.
 * Block all takes a reason and is on the workspace's home.
 */
export function WorkspaceWorkMenu() {
  const { refresh } = useDataRefresh();
  const phone = usePhone();
  const workspace = useResource(["workspace"], getWorkspace);
  const { busy, notice, act } = useHoldAction({ onChanged: refresh });
  const [stopping, setStopping] = useState(false);
  if (!workspace.data) return null;
  const { projects, block, canHoldAll } = workspace.data;
  if (projects.length === 0) return null;
  const { tone, text } = workspaceWorkWords(projects, block);
  const applies = canHoldAll ? workspaceControls(projects, block) : {};
  const keys = (result) => result?.task_keys ?? [];
  const actions = [
    applies.unblock
      ? { key: "unblock", label: "Unblock all", onSelect: () => act("unblock", unblockAll, () => "Unblocked the workspace.") }
      : null,
    applies.resume
      ? { key: "resume", label: "Resume all", onSelect: () => act("resume", resumeAll, (r) => changedSentence("Resumed", keys(r))) }
      : null,
    applies.pause
      ? { key: "pause", label: "Pause all", onSelect: () => act("pause", pauseAll, (r) => changedSentence("Paused", keys(r))) }
      : null,
    applies.stop
      ? { key: "stop", label: "Stop all", divider: applies.pause || applies.resume, onSelect: () => setStopping(true) }
      : null,
  ].filter(Boolean);
  const items = phone ? [{ key: "line", kind: "note", label: text }, ...actions] : actions;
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
        triggerLabel={`Work: ${text}. ${actions.length ? actions.map((item) => item.label).join(", ") : "Nothing to do"}`}
        disabled={busy || items.length === 0}
        trigger={<Status tone={tone} dot>{text}</Status>}
        items={items}
      />
      <StopAllDialog open={stopping} onClose={() => setStopping(false)} onStopped={refresh} />
    </div>
  );
}

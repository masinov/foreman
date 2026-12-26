import React, { useState } from "react";

import { blockAll, pauseAll, resumeAll, stopAll, unblockAll } from "../../api/holds";
import { Button } from "../../ui/Button";
import { MoreMenu } from "../../ui/Menu";
import { ReasonDialog } from "../shared/ReasonDialog";
import { useHoldAction } from "../shared/useHoldAction";
import { changedSentence } from "../shared/workWords";

/** What the workspace's controls can do, from every project's work and the workspace's block. */
export function workspaceControls(projects, block) {
  const works = (projects ?? []).map((project) => project.work).filter(Boolean);
  const unblocked = works.filter((work) => work.state !== "blocked");
  const paused = unblocked.reduce((sum, work) => sum + (work.paused ?? 0), 0);
  const unpaused = unblocked.reduce((sum, work) => sum + Math.max(0, (work.unfinished ?? 0) - (work.paused ?? 0)), 0);
  const running = works.some((work) => work.step_running && work.state !== "stopping" && !work.stopping);
  return {
    pause: !block && unpaused > 0,
    stop: running,
    resume: !block && paused > 0,
    block: !block && (projects ?? []).length > 0,
    unblock: Boolean(block),
  };
}

/** Stop every running step, asked first: it cuts work in every project. */
export function StopAllDialog({ open, onClose, onStopped }) {
  const { client, show } = useHoldAction();
  return (
    <ReasonDialog
      open={open}
      title="Stop every running step"
      effect="Cuts every step running across all projects right now and stops every unfinished task. Each cut step runs again from its start when resumed."
      confirm="Stop all"
      doing="Stopping…"
      run={() => stopAll(client)}
      onClose={onClose}
      onDone={(result) => {
        onClose();
        show(changedSentence("Stopped", result?.task_keys ?? []));
        onStopped?.();
      }}
    />
  );
}

/**
 * Pause all, Stop all, Resume all, and Block or Unblock the workspace
 * (ADR-0043). Pause, Stop and Resume act on each task of every planned or
 * active sprint; Block holds every project's work, with a reason. Stop all and
 * Block all are seldom wanted and are under More; `children` is the page's own
 * button, which stands before it. Without `allowed` that button is all there is.
 */
export function WorkspaceHoldControls({ allowed, projects, block, onChanged, children }) {
  const { pending, busy, notice, setNotice, act, client, show } = useHoldAction({ onChanged });
  const [blocking, setBlocking] = useState(false);
  const [stopping, setStopping] = useState(false);
  // The page's button keeps its place while the answer that says so comes, and with it the focus.
  const applies = allowed ? workspaceControls(projects, block) : {};
  const keys = (result) => result?.task_keys ?? [];
  const more = [
    applies.block ? { key: "block", label: "Block all", onSelect: () => setBlocking(true) } : null,
    applies.stop ? { key: "stop", label: "Stop all", danger: true, divider: applies.block, onSelect: () => setStopping(true) } : null,
  ].filter(Boolean);
  return (
    <>
      {applies.unblock ? (
        <Button
          icon="play"
          disabled={busy}
          title={block?.reason}
          onClick={() => act("unblock", (c) => unblockAll(c), () => "Unblocked the workspace.")}
        >
          {pending === "unblock" ? "Unblocking…" : "Unblock all"}
        </Button>
      ) : null}
      {applies.resume ? (
        <Button icon="play" disabled={busy} onClick={() => act("resume", (c) => resumeAll(c), (r) => changedSentence("Resumed", keys(r)))}>
          {pending === "resume" ? "Resuming…" : "Resume all"}
        </Button>
      ) : null}
      {applies.pause ? (
        <Button icon="pause" disabled={busy} onClick={() => act("pause", (c) => pauseAll(c), (r) => changedSentence("Paused", keys(r)))}>
          {pending === "pause" ? "Pausing…" : "Pause all"}
        </Button>
      ) : null}
      {children}
      {more.length ? <MoreMenu label="Every project" disabled={busy} items={more} /> : null}
      {notice ? (
        <p className="notice notice--error hold-controls__notice workspace__hold-notice" role="alert">
          {notice}
        </p>
      ) : null}
      <StopAllDialog
        open={stopping}
        onClose={() => setStopping(false)}
        onStopped={() => {
          setNotice(null);
          onChanged?.();
        }}
      />
      <ReasonDialog
        open={blocking}
        title="Block every project"
        effect="Nothing in any project runs until someone unblocks the workspace: running steps finish first. No sprint is finished or started meanwhile."
        ask="Why it is blocked"
        hint="Shown wherever it holds work."
        required
        confirm="Block all"
        doing="Blocking…"
        run={(text) => blockAll(client, text)}
        onClose={() => setBlocking(false)}
        onDone={() => {
          setBlocking(false);
          setNotice(null);
          show("Blocked the workspace.");
          onChanged?.();
        }}
      />
    </>
  );
}

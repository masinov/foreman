import React, { useState } from "react";

import { startWorker } from "../../api/engine";
import { blockSprint, pauseSprint, resumeSprint, stopSprint, unblockSprint } from "../../api/holds";
import { Button } from "../../ui/Button";
import { MoreMenu } from "../../ui/Menu";
import { HeadNotice } from "../../ui/PageHead";
import { ReasonDialog } from "./ReasonDialog";
import { useHoldAction } from "./useHoldAction";
import { changedSentence, workControls } from "./workWords";

/**
 * Pause, Resume and Unblock of one sprint's work (ADR-0043), in a page's head,
 * and under More what is seldom wanted: Stop, which cuts the running step, and
 * Block, which holds the whole sprint, with a reason, until Unblock. Pause and
 * Resume act on each task in it. Only the controls that would do something are
 * shown (`workControls`). `work` is the sprint's status line from the API.
 * `more` are the page's own items of that menu, and `children` its buttons
 * before it; `showBlock` false where one of the items is Block, and `menu` false
 * where a list has room for the buttons alone. With `startsWorkerOf`, a project's
 * id, Start worker is there while no worker runs the project.
 */
export function SprintHoldControls({ sprintId, sprintTitle, work, planned = false, showBlock = true, menu = true, startsWorkerOf = null, more = [], label = "The sprint's work", children = null, onChanged }) {
  const { pending, busy, notice, setNotice, act, client, show } = useHoldAction({ onChanged });
  const [blocking, setBlocking] = useState(false);
  const applies = sprintId && work ? workControls(work, { planned }) : {};
  const keys = (result) => result?.task_keys ?? [];
  const name = sprintTitle || "the sprint";

  const items = [
    startsWorkerOf && work?.no_worker
      ? {
          key: "worker",
          label: pending === "start" ? "Starting…" : "Start worker",
          onSelect: () => act("start", (client) => startWorker(client, startsWorkerOf), () => "Starting a worker."),
        }
      : null,
    applies.stop
      ? {
          key: "stop",
          label: pending === "stop" ? "Stopping…" : "Stop",
          onSelect: () => act("stop", (client) => stopSprint(client, sprintId), (result) => changedSentence("Stopped", keys(result))),
        }
      : null,
    showBlock && applies.block ? { key: "block", label: "Block", onSelect: () => setBlocking(true) } : null,
    ...more,
  ].filter(Boolean);

  return (
    <>
      {applies.unblock ? (
        <Button
          icon="play"
          disabled={busy}
          onClick={() => act("unblock", (client) => unblockSprint(client, sprintId), () => `Unblocked ${name}.`)}
        >
          {pending === "unblock" ? "Unblocking…" : "Unblock"}
        </Button>
      ) : null}
      {applies.resume ? (
        <Button
          icon="play"
          disabled={busy}
          onClick={() =>
            act("resume", (client) => resumeSprint(client, sprintId), (result) => changedSentence("Resumed", keys(result)))
          }
        >
          {pending === "resume" ? "Resuming…" : "Resume"}
        </Button>
      ) : null}
      {applies.pause ? (
        <Button
          icon="pause"
          disabled={busy}
          onClick={() =>
            act("pause", (client) => pauseSprint(client, sprintId), (result) => changedSentence("Paused", keys(result)))
          }
        >
          {pending === "pause" ? "Pausing…" : "Pause"}
        </Button>
      ) : null}
      {children}
      {menu && items.length ? <MoreMenu label={label} disabled={busy} items={items} /> : null}
      {notice ? <HeadNotice>{notice}</HeadNotice> : null}
      <ReasonDialog
        open={blocking}
        title="Block this sprint"
        effect="Nothing in the sprint runs until someone unblocks it, and the next sprint does not start. A running step finishes first."
        ask="Why it is blocked"
        required
        confirm="Block sprint"
        doing="Blocking…"
        run={(text) => blockSprint(client, sprintId, text)}
        onClose={() => setBlocking(false)}
        onDone={() => {
          setBlocking(false);
          setNotice(null);
          show(`Blocked ${name}.`);
          onChanged?.();
        }}
      />
    </>
  );
}

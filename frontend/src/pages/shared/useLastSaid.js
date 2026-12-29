import { useCallback, useEffect, useState } from "react";

import { onProjectEvent } from "../../app/projectEvents";

const at = (said) => new Date(said?.at ?? NaN).getTime() || 0;

/**
 * `saidBy(task)`: the last message of the agent that runs a task's step,
 * `{ text, at }`, or null. What the page read with the task is followed on the
 * project's stream, so a new message is there as it is said. The stream begins
 * with what was said lately, which may be an earlier step's: a message from
 * before the running one began is not its own.
 */
export function useLastSaid() {
  const [heard, setHeard] = useState({});
  useEffect(
    () =>
      onProjectEvent((event) => {
        const text = event.event_type === "agent.message" ? String(event.payload?.text ?? "").trim() : "";
        if (!text || !event.task_id) return;
        const said = { text, at: event.timestamp };
        setHeard((all) => (at(said) >= at(all[event.task_id]) ? { ...all, [event.task_id]: said } : all));
      }),
    [],
  );
  return useCallback(
    (task) => {
      const read = task.running?.said ?? null;
      const last = heard[task.id];
      if (!task.running || !last || at(last) < at({ at: task.running.started_at })) return read;
      return at(last) >= at(read) ? last : read;
    },
    [heard],
  );
}

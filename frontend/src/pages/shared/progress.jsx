import React from "react";

import { describeTaskCounts } from "./words";

/** How far a sprint is: "3 of 10 done", of the tasks that are not cancelled; null for a sprint with none. */
export function doneWords(counts) {
  const total = ["triage", "todo", "in_progress", "blocked", "done"].reduce((sum, status) => sum + (counts?.[status] || 0), 0);
  return total ? `${counts.done || 0} of ${total} done` : null;
}

/**
 * How far a sprint is and what moves: "3 of 10 done, 2 running, 1 waiting", with
 * what waits for a person in the strong text. `running` is how many of its tasks have a
 * step running now; where that is not known, nothing is said of either.
 */
export function SprintProgress({ counts, running = null }) {
  const done = doneWords(counts);
  if (!done) return describeTaskCounts(counts);
  const needYou = (counts.blocked || 0) + (counts.triage || 0);
  const waiting = running === null ? 0 : Math.max(0, (counts.in_progress || 0) - running);
  return (
    <>
      {done}
      {running ? `, ${running} running` : ""}
      {waiting ? `, ${waiting} waiting` : ""}
      {needYou ? (
        <>
          , <span className="attention">{`${needYou} ${needYou === 1 ? "needs" : "need"} you`}</span>
        </>
      ) : null}
    </>
  );
}

import React from "react";

import { describeTaskCounts } from "./words";

/**
 * A sprint's task counts in words. The part that waits for a person is amber,
 * wherever the counts appear.
 */
export function TaskCounts({ counts }) {
  const needYou = (counts?.blocked || 0) + (counts?.triage || 0);
  const [first, ...rest] = describeTaskCounts(counts)
    .split(", ")
    // A line breaks between two counts, never inside one.
    .map((words) => words.replaceAll(" ", "\u00a0"));
  if (needYou === 0) return [first, ...rest].join(", ");
  return (
    <>
      <span className="attention">{first}</span>
      {rest.map((words) => `, ${words}`).join("")}
    </>
  );
}

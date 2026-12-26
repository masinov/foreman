import React from "react";

import { Mono } from "../../ui/Mono";
import { shortSha } from "../../ui/format";
import { checksOf } from "./taskStage";

/** Tests, review and commit, beside each other, from the task's completion evidence. */
export function TaskChecks({ task }) {
  const { parts, commit } = checksOf(task);
  const sha = shortSha(commit);
  if (parts.length === 0 && !sha) {
    return task.status === "cancelled" ? null : <span className="quiet">Not checked yet</span>;
  }
  return (
    <span className="checks task-checks">
      {parts.map((part) => (
        <span key={part.key} className={`checks__${part.tone}`}>
          {part.text}
        </span>
      ))}
      {sha ? <Mono quiet>{sha}</Mono> : null}
    </span>
  );
}

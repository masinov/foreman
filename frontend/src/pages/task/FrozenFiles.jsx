import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { acceptFrozenFiles } from "../../api/tasks";
import { FactRow } from "../../ui/FactRow";
import { Mono } from "../../ui/Mono";
import { humanize, plural } from "../../ui/format";
import { shortCommit } from "../shared/restsOn";

/**
 * The files a step froze for this task, as a muted list inside the criteria
 * area (no section of its own, dashboard v7): the step and the commit, and a
 * frozen file whose content changed since marked as such, with a control for
 * a person to accept the change (the files' content now is what is frozen).
 * Nothing when no step froze anything.
 */
export function FrozenFiles({ task, onChanged }) {
  const client = useApiClient();
  const [accepting, setAccepting] = useState(null);
  const [error, setError] = useState(null);
  const frozen = task.frozen;
  const files = frozen?.files ?? [];
  if (!files.length) return null;
  const touchedBy = new Map();
  for (const touch of frozen.touched ?? []) {
    touchedBy.set(touch.path, [...(touchedBy.get(touch.path) ?? []), touch.step].filter(Boolean));
  }
  const finished = task.status === "done" || task.status === "cancelled";
  const canAccept = touchedBy.size > 0 && !finished && !task.step_running;

  // Accepting names the files it accepts, all of them included: the ones this
  // page shows as changed, never a file changed since that nobody was shown.
  async function accept(paths, all = false) {
    setAccepting(all ? "all" : paths[0]);
    setError(null);
    try {
      await acceptFrozenFiles(client, task.id, paths, frozen.head);
      onChanged?.(`Accepted the change to ${plural(paths.length, "frozen file")}.`);
    } catch (failure) {
      setError(errorSentence(failure));
    } finally {
      setAccepting(null);
    }
  }

  return (
    <div className="task-frozen quiet" aria-label="Frozen files">
      <p className="secondary">
        {plural(files.length, "file")} frozen by {humanize(frozen.step)} at <Mono quiet>{shortCommit(frozen.commit)}</Mono>.
        {/* What accepting does, where there is a change to accept. */}
        {canAccept ? ` The task does not merge until you accept the change or ${humanize(frozen.step)} freezes it again.` : ""}
      </p>
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      <ul className="task-details__list quiet">
        {files.map((path) => {
          const touched = touchedBy.has(path);
          const steps = touchedBy.get(path) ?? [];
          return (
            <li key={path}>
              <FactRow
                title={<Mono quiet>{path}</Mono>}
                detail={touched ? <span className="tone-attention">changed{steps.length ? `, noticed after ${steps.map(humanize).join(", ")}` : ""}</span> : null}
                actions={
                  touched && canAccept
                    ? [
                        <button key="accept" type="button" className="row-link" disabled={accepting !== null} onClick={() => accept([path])}>
                          {accepting === path ? "Accepting…" : "Accept"}
                        </button>,
                      ]
                    : []
                }
              />
            </li>
          );
        })}
      </ul>
      {canAccept && touchedBy.size > 1 ? (
        <p>
          <button type="button" className="row-link" disabled={accepting !== null} onClick={() => accept([...touchedBy.keys()], true)}>
            {accepting === "all" ? "Accepting…" : `Accept all ${touchedBy.size} changes`}
          </button>
        </p>
      ) : null}
    </div>
  );
}

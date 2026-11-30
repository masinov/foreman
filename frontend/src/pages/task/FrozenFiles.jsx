import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { acceptFrozenFiles } from "../../api/tasks";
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
        {plural(files.length, "file")} frozen by {humanize(frozen.step)} at <Mono quiet>{shortCommit(frozen.commit)}</Mono>. A change to one keeps
        the task from merging until the step that froze it freezes it again, or you accept the change.
      </p>
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      <ul className="task-details__list quiet">
        {files.map((path) => (
          <li key={path}>
            <Mono quiet>{path}</Mono>
            {touchedBy.has(path) ? (
              <>
                <span className="tone-attention">
                  {" "}
                  changed{touchedBy.get(path).length ? `, noticed after ${touchedBy.get(path).map(humanize).join(", ")}` : ""}
                </span>
                {canAccept ? (
                  <>
                    {" "}
                    <button type="button" className="row-link" disabled={accepting !== null} onClick={() => accept([path])}>
                      {accepting === path ? "Accepting…" : "Accept"}
                    </button>
                  </>
                ) : null}
              </>
            ) : null}
          </li>
        ))}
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

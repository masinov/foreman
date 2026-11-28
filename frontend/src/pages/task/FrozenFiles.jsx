import React from "react";

import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { humanize, plural } from "../../ui/format";
import { shortCommit } from "../shared/restsOn";

/**
 * The files a step froze for this task: a muted list with the commit and the
 * step, and a frozen file a later step changed marked as such. Nothing when
 * no step froze anything.
 */
export function FrozenFiles({ task }) {
  const frozen = task.frozen;
  const files = frozen?.files ?? [];
  if (!files.length) return null;
  const touchedBy = new Map();
  for (const touch of frozen.touched ?? []) {
    touchedBy.set(touch.path, [...(touchedBy.get(touch.path) ?? []), touch.step]);
  }
  return (
    <section className="task-section" aria-labelledby="task-frozen">
      <SectionHeading id="task-frozen" title="Frozen files" />
      <p className="secondary">
        {plural(files.length, "file")} frozen by {humanize(frozen.step)} at <Mono quiet>{shortCommit(frozen.commit)}</Mono>. A later step that
        changes one is flagged.
      </p>
      <ul className="task-details__list quiet">
        {files.map((path) => (
          <li key={path}>
            <Mono quiet>{path}</Mono>
            {touchedBy.has(path) ? (
              <span className="tone-attention"> changed by {touchedBy.get(path).map(humanize).join(", ")}</span>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}

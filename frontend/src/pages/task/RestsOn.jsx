import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { getTaskDocument, getTaskDocumentChange, restampTaskDocument } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { Dialog } from "../../ui/Dialog";
import { FactRow } from "../../ui/FactRow";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { shortCommit } from "../shared/restsOn";
import { DiffLines } from "./ChangesTab";
import { parseDiff } from "./diff";

/** A document as it was at the commit it was named at, in a dialog. */
function DocumentDialog({ task, document, onClose }) {
  const file = useResource(["task-document", task.id, document.path, document.heading, document.commit], (client, options) =>
    getTaskDocument(client, task.id, document, options),
  );
  return (
    <Dialog open title={document.path} description={`As it was at ${shortCommit(document.commit)}.`} onClose={onClose}>
      <div className="dialog__body">
        {file.error ? (
          <p className="notice notice--error" role="alert">
            {file.error}
          </p>
        ) : null}
        {file.data?.truncated ? (
          <p className="notice" role="status">
            The first {file.data.cap_chars.toLocaleString("en-US")} of {file.data.total_chars.toLocaleString("en-US")} characters are shown.
          </p>
        ) : null}
        {file.data ? <pre className="rests-on__text">{file.data.text}</pre> : null}
      </div>
    </Dialog>
  );
}

/** What changed in a document since the task named it: the diff between the two commits. */
function ChangeDialog({ task, document, onClose }) {
  const change = useResource(
    ["task-document-change", task.id, document.path, document.heading, document.commit, document.changed.commit],
    (client, options) => getTaskDocumentChange(client, task.id, document, options),
  );
  const rows = change.data ? parseDiff(change.data.diff) : [];
  return (
    <Dialog
      open
      title={`${document.path} changed`}
      description={`From ${shortCommit(document.commit)}, where this task named it, to ${shortCommit(document.changed.commit)}.`}
      onClose={onClose}
    >
      <div className="dialog__body">
        {change.error ? (
          <p className="notice notice--error" role="alert">
            {change.error}
          </p>
        ) : null}
        {change.data?.truncated ? (
          <p className="notice" role="status">
            The first {change.data.cap_chars.toLocaleString("en-US")} of {change.data.total_chars.toLocaleString("en-US")} characters are shown.
          </p>
        ) : null}
        {change.data ? <DiffLines rows={rows} /> : null}
      </div>
    </Dialog>
  );
}

/**
 * The documents the task rests on, each with the commit it was named at and
 * a link that opens the file as it was then. Nothing when none is named.
 * A document a merge changed since says so, opens the change, and can be
 * marked as read at the default branch's commit now, which ends the notice.
 */
export function RestsOn({ task, onChanged }) {
  const client = useApiClient();
  const [open, setOpen] = useState(null);
  const [diff, setDiff] = useState(null);
  const [marking, setMarking] = useState(null);
  const [error, setError] = useState(null);
  const documents = task.rests_on ?? [];
  if (!documents.length) return null;

  async function markRead(item) {
    const key = `${item.path}#${item.heading}`;
    setMarking(key);
    setError(null);
    try {
      const updated = await restampTaskDocument(client, task.id, item);
      const entry = (updated?.rests_on ?? []).find((other) => other.path === item.path && other.heading === item.heading);
      onChanged?.(`Marked ${item.path} as read at ${shortCommit(entry?.commit ?? item.changed.default_commit)}.`);
    } catch (failure) {
      setError(errorSentence(failure));
    } finally {
      setMarking(null);
    }
  }

  return (
    <section className="task-section" aria-labelledby="task-rests-on">
      <SectionHeading id="task-rests-on" title="Rests on" />
      <ul className="task-details__list">
        {documents.map((item) => {
          const key = `${item.path}#${item.heading}`;
          const changed = item.changed;
          return (
            <li key={key}>
              <FactRow
                title={
                  // The heading is part of what opens: one button, so the whole name wraps as text.
                  <button type="button" className="row-link rests-on__open" onClick={() => setOpen(item)}>
                    {item.path}
                    {item.heading ? <span className="secondary"> · {item.heading}</span> : null}
                  </button>
                }
                detail={
                  <>
                    Named at <Mono quiet>{shortCommit(item.commit)}</Mono>
                    {changed ? (
                      <>
                        {" · "}
                        <span className="tone-attention">
                          changed in {changed.task_key ? `${changed.task_key}'s` : "a"} merge (<Mono quiet>{shortCommit(changed.commit)}</Mono>)
                        </span>
                      </>
                    ) : null}
                  </>
                }
                actions={
                  changed
                    ? [
                        <button key="diff" type="button" className="row-link rests-on__diff" onClick={() => setDiff(item)}>
                          See what changed
                        </button>,
                        <button
                          key="read"
                          type="button"
                          className="row-link rests-on__read"
                          title={changed.default_commit ? `Marks it read at ${shortCommit(changed.default_commit)}, the default branch now` : undefined}
                          disabled={marking === key}
                          onClick={() => markRead(item)}
                        >
                          Mark as read
                        </button>,
                      ]
                    : []
                }
              />
            </li>
          );
        })}
      </ul>
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {diff ? <ChangeDialog task={task} document={diff} onClose={() => setDiff(null)} /> : null}
      {open ? <DocumentDialog task={task} document={open} onClose={() => setOpen(null)} /> : null}
    </section>
  );
}

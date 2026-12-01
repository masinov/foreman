import React, { useLayoutEffect, useMemo, useRef, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { getTaskDocument, getTaskDocumentChange, restampTaskDocument } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { FactRow } from "../../ui/FactRow";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { shortCommit } from "../shared/restsOn";
import { DiffLines } from "./ChangesTab";
import { parseDiff } from "./diff";
import { findDocumentSection } from "./documentSection";

/** A document as it was at the commit it was named at, in a dialog. */
function DocumentDialog({ task, document, onClose }) {
  const file = useResource(["task-document", task.id, document.path, document.heading, document.commit], (client, options) =>
    getTaskDocument(client, task.id, document, options),
  );
  const textRef = useRef(null);
  const sectionRef = useRef(null);
  const section = useMemo(() => (file.data ? findDocumentSection(file.data.text, document.heading) : null), [file.data, document.heading]);

  useLayoutEffect(() => {
    const container = textRef.current;
    if (!container) return;
    const target = sectionRef.current;
    if (!target) {
      container.scrollTop = 0;
      return;
    }
    const top =
      target.offsetParent === container
        ? target.offsetTop
        : target.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop;
    container.scrollTop = Math.max(0, top);
  }, [file.data, section]);

  return (
    <Dialog
      open
      title={document.path}
      description={
        document.heading
          ? `${document.heading} · As it was at ${shortCommit(document.commit)}.`
          : `As it was at ${shortCommit(document.commit)}.`
      }
      onClose={onClose}
      className="dialog--wide"
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {file.error ? (
        <p className="notice notice--error" role="alert">
          {file.error}
        </p>
      ) : null}
      {file.loading && !file.data ? <p className="notice">Loading document…</p> : null}
      {file.data?.truncated ? (
        <p className="notice" role="status">
          {(file.data.window_start ?? 0) > 0
            ? `Showing characters ${(file.data.window_start + 1).toLocaleString("en-US")}–${(file.data.window_start + file.data.text.length).toLocaleString("en-US")} of ${file.data.total_chars.toLocaleString("en-US")}, centered on this section.`
            : `The first ${file.data.cap_chars.toLocaleString("en-US")} of ${file.data.total_chars.toLocaleString("en-US")} characters are shown.`}
        </p>
      ) : null}
      {file.data ? (
        <div ref={textRef} className="rests-on__text">
          {section ? (
            <>
              {section.before ? <pre className="rests-on__chunk">{section.before}</pre> : null}
              <pre ref={sectionRef} className="rests-on__chunk rests-on__section" data-linked-section="true">
                {section.text}
              </pre>
              {section.after ? <pre className="rests-on__chunk">{section.after}</pre> : null}
            </>
          ) : (
            <pre className="rests-on__chunk">{file.data.text}</pre>
          )}
        </div>
      ) : null}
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
      className="dialog--wide"
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {change.error ? (
        <p className="notice notice--error" role="alert">
          {change.error}
        </p>
      ) : null}
      {change.loading && !change.data ? <p className="notice">Loading changes…</p> : null}
      {change.data?.truncated ? (
        <p className="notice" role="status">
          The first {change.data.cap_chars.toLocaleString("en-US")} of {change.data.total_chars.toLocaleString("en-US")} characters are shown.
        </p>
      ) : null}
      {change.data && rows.length === 0 ? <p className="empty">No line changes to show.</p> : null}
      {change.data && rows.length > 0 ? <DiffLines rows={rows} /> : null}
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

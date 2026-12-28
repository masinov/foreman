import React from "react";

import { usePhone } from "../../app/frame";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Spend } from "../../ui/Spend";
import { Table } from "../../ui/Table";
import { formatDayTime, formatTime } from "../../ui/format";

import "../../styles/activity.css";

/**
 * A duration. `short` is for a phone's row that also has a key: from one minute
 * on its seconds are left out, so that the facts are one line ("6 min" beside
 * "Code reviewer", "$2.62" and "Approved"). The whole of it is on hover, and on
 * the task's own Activity, which the row leads to.
 */
function Took({ words, short }) {
  const said = short ? String(words).replace(/^(\d+ min) \d+ s$/, "$1") : words;
  return said === words ? words : <span title={words}>{said}</span>;
}

/**
 * The activity of a sprint and of a task, one shape (owner, 2026-11-21); a
 * project's and the workspace's is ActivityFeed:
 *
 *   When, (Key), Subject, What happened, By, (numbers)
 *
 * One line per row, the same column widths on every page. The subject is
 * what the level lists (a task on a sprint, a step on a task). A task's key has its own column, as in the task
 * list, and the subject is the title, cut with "…" at the column's width, all of
 * it on hover. What happened is a short phrase in its colour; why (a reviewer's
 * reason, a failure, a person's reason) is on hover and on the page the row
 * leads to, never under the row. At phone width the subject is a row's first
 * line, and the rest its second.
 *
 * `steps` is a task's own: a step's name is short, so what happened has the room
 * and is read whole, and on a phone it stands beside the step.
 *
 * `describe(item)` returns `{ at, subject: { key, title, note },
 * event: { word, tone, why, short }, by, byTitle, commit, took, spend, href }`. By names
 * a role, and `byTitle` (the model) is on hover. `keyHeader`, when given, puts
 * the key in a column of its own; `subjectHeader` names the subject column.
 * `numbers` lists which of commit, took and spend this level shows. A row leads to `href`, or `onRowClick` picks it, with
 * `selected` marking the picked one. `ofOneDay` is a day's rows under its
 * name: When is the time alone, the day on hover; `hideHeader` keeps the
 * column labels for assistive technology.
 */
export function ActivityTable({
  caption,
  items,
  describe,
  subjectHeader,
  keyHeader = null,
  steps = false,
  numbers = [],
  rowKey,
  onRowClick = null,
  selected = null,
  arrived = null,
  placeholderRows = null,
  ofOneDay = false,
  hideHeader = false,
}) {
  const rows = (items ?? []).map((item) => ({ item, row: describe(item) }));
  // On a phone the facts are a row's second line: with a key among them they are the most, and said short.
  const phone = usePhone();
  const short = phone && Boolean(keyHeader);
  // A list a day at a time is a table for each day, and their columns stand under one another.
  const track = (words) => (ofOneDay ? words : undefined);
  const event = {
    key: "event",
    track: track(steps ? "minmax(var(--column-min-width), 2fr)" : "minmax(var(--activity-event-first-width), 1fr)"),
    phone: steps ? "beside" : "end",
    header: "What happened",
    className: "activity-table__event",
    render: ({ row }) => (
      <span className={`tone-${row.event.tone ?? "idle"}`} title={row.event.why || row.event.word || undefined}>
        {(short && row.event.short) || row.event.word}
      </span>
    ),
  };
  const columns = [
    {
      key: "when",
      header: "When",
      track: track("var(--activity-time-width)"),
      render: ({ row }) =>
        ofOneDay ? (
          <Figures quiet title={formatDayTime(row.at)}>
            {formatTime(row.at)}
          </Figures>
        ) : (
          <Figures quiet>{formatDayTime(row.at)}</Figures>
        ),
    },
    keyHeader
      ? {
          key: "key",
          header: keyHeader,
          track: track("var(--activity-key-width)"),
          className: "activity-table__key",
          render: ({ row }) => (
            <Figures quiet title={row.subject.key || undefined}>
              {row.subject.key || ""}
            </Figures>
          ),
        }
      : null,
    {
      key: "subject",
      phone: "main",
      header: subjectHeader,
      fill: !steps,
      track: track("minmax(var(--column-min-width), 4fr)"),
      className: "activity-table__subject",
      render: ({ item, row }) => (
        <Subject row={row} pick={onRowClick ? () => onRowClick(item) : null} pressed={selected ? selected(item) : false} />
      ),
    },
    event,
    {
      key: "by",
      header: "By",
      track: track("minmax(var(--activity-by-width), 1fr)"),
      className: "activity-table__by",
      render: ({ row }) => (row.byTitle ? <span title={row.byTitle}>{row.by}</span> : row.by || ""),
    },
    numbers.includes("commit")
      ? { key: "commit", header: "Commit", track: track("var(--activity-commit-width)"), render: ({ row }) => (row.commit ? <Mono quiet>{row.commit}</Mono> : "") }
      : null,
    numbers.includes("took")
      ? { key: "took", header: "Took", numeric: true, track: track("var(--activity-took-width)"), className: "activity-table__took", render: ({ row }) => <Figures quiet>{row.took ? <Took words={row.took} short={short} /> : ""}</Figures> }
      : null,
    numbers.includes("spend")
      ? { key: "spend", header: "Spend", numeric: true, track: track("var(--activity-spend-width)"), render: ({ row }) => <Spend amount={row.spend} where="row" quiet /> }
      : null,
  ].filter(Boolean);
  return (
    <Table
      caption={caption}
      columns={columns}
      rows={rows}
      rowKey={({ item }) => rowKey(item)}
      rowHref={onRowClick ? null : ({ row }) => row.href ?? null}
      onRowClick={onRowClick ? ({ item }) => onRowClick(item) : null}
      selected={selected ? ({ item }) => selected(item) : null}
      arrived={arrived ? ({ item }) => arrived(item) : null}
      placeholderRows={placeholderRows}
      hideHeader={hideHeader}
      className={["activity-table", steps ? "activity-table--steps" : "", keyHeader ? "activity-table--keyed" : ""].filter(Boolean).join(" ")}
    />
  );
}

/**
 * The subject in one line, all of it on hover. In a list whose rows pick (a
 * task's runs), it is the row's button.
 */
function Subject({ row, pick, pressed }) {
  const { key, title, note } = row.subject;
  const full = [[key, title].filter(Boolean).join(" "), note].filter(Boolean).join(", ");
  // A note (a step's attempt) follows the title, quieter.
  const text = (
    <>
      {title || null}
      {note ? <span className="activity-table__note">{note}</span> : null}
    </>
  );
  if (pick) {
    return (
      <button type="button" className="file-pick activity-table__subject-text" aria-pressed={pressed} title={full} onClick={pick}>
        {text}
      </button>
    );
  }
  return row.href ? (
    <Link className="row-link activity-table__subject-text" href={row.href} title={full}>
      {text}
    </Link>
  ) : (
    <span className="activity-table__subject-text" title={full}>
      {text}
    </span>
  );
}

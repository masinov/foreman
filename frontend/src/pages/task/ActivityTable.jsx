import React from "react";

import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Spend } from "../../ui/Spend";
import { Table } from "../../ui/Table";
import { formatDayTime } from "../../ui/format";

import "../../styles/activity.css";

/**
 * A task's steps, newest first, one line each: when, the step, what happened, by
 * whom, the commit, how long and what it cost. A step's name is short, so what
 * happened has the room and is read whole, and on a phone it stands after the
 * step on its line. Why (a reviewer's reason, a failure, a person's reason) is on hover, and
 * under the list for the step that is picked. A sprint's, a project's and the
 * workspace's activity is ActivityFeed.
 *
 * `describe(item)` returns `{ at, subject: { title, note }, event: { word, tone,
 * why }, by, byTitle, commit, took, spend }`. By names a role, and `byTitle` (the
 * model) is on hover. `onPick(item)` picks a row, `selected` marks the picked one
 * `running` one that runs now
 * and `arrived` one that was not in the list a moment ago.
 */
export function ActivityTable({ caption, items, describe, rowKey, onPick, selected, running, arrived }) {
  const rows = items.map((item) => ({ item, row: describe(item) }));
  const columns = [
    { key: "when", header: "When", track: "max-content", render: ({ row }) => <Figures quiet>{formatDayTime(row.at)}</Figures> },
    {
      key: "subject",
      phone: "main",
      header: "Step",
      track: "minmax(var(--column-min-width), 0.97fr)",
      className: "activity-table__subject",
      render: ({ item, row }) => <Subject subject={row.subject} pick={() => onPick(item)} pressed={selected(item)} />,
    },
    {
      key: "event",
      phone: "after",
      header: "What happened",
      track: "minmax(var(--column-list-width), 1.05fr)",
      className: "activity-table__event",
      render: ({ row }) => (
        <span className={`tone-${row.event.tone ?? "idle"}`} title={row.event.why || row.event.word || undefined}>
          {row.event.word}
        </span>
      ),
    },
    {
      key: "by",
      header: "By",
      track: "minmax(max-content, 1fr)",
      className: "activity-table__by",
      render: ({ row }) => (row.byTitle ? <span title={row.byTitle}>{row.by}</span> : row.by || ""),
    },
    { key: "commit", header: "Commit", track: "minmax(max-content, 0.95fr)", render: ({ row }) => (row.commit ? <Mono quiet>{row.commit}</Mono> : "") },
    // As wide as their words: what is left is shared by the texts before them (docs/design/look/README.md, "Distance and shape").
    { key: "took", header: "Took", numeric: true, track: "max-content", className: "activity-table__took", render: ({ row }) => <Figures quiet>{row.took || ""}</Figures> },
    { key: "spend", header: "Spend", numeric: true, track: "max-content", render: ({ row }) => <Spend amount={row.spend} where="row" quiet /> },
  ];
  return (
    <Table
      caption={caption}
      columns={columns}
      rows={rows}
      rowKey={({ item }) => rowKey(item)}
      onRowClick={({ item }) => onPick(item)}
      selected={({ item }) => selected(item)}
      running={({ item }) => running(item)}
      arrived={({ item }) => arrived(item)}
      className="activity-table"
    />
  );
}

/** The step and, quieter, its attempt: the row's button. */
function Subject({ subject: { title, note }, pick, pressed }) {
  return (
    <button
      type="button"
      className="file-pick activity-table__subject-text"
      aria-pressed={pressed}
      title={[title, note].filter(Boolean).join(", ")}
      onClick={pick}
    >
      {title}
      {note ? " " : null}
      {note ? <span className="activity-table__note">{note}</span> : null}
    </button>
  );
}

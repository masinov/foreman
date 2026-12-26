import React from "react";

import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Spend } from "../../ui/Spend";
import { Table } from "../../ui/Table";
import { formatDayTime, formatTime } from "../../ui/format";

import "../../styles/activity.css";

/** A duration; its seconds after minutes are left out on a phone, where the row is two lines. */
function Took({ words }) {
  const [, minutes, seconds] = String(words).match(/^(\d+ min)( \d+ s)$/) ?? [];
  if (!seconds) return words;
  return (
    <>
      {minutes}
      <span className="activity-table__seconds">{seconds}</span>
    </>
  );
}

/**
 * Every activity list on the dashboard, one shape (owner, 2026-11-21):
 *
 *   When · (Project) · (Key) · Subject · What happened · By · (numbers)
 *
 * One line per row, the same column widths on every page. The subject is
 * what the level lists (a sprint or the engine on a project, a task on a
 * sprint, a step on a task). Where the level has keys (a task's, a sprint's
 * name) they have their own column, as in the task list, and the subject is
 * the title, cut with "…" at the column's width, all of it on hover. What happened is a short phrase in its
 * colour; why (a reviewer's reason, a failure, a person's reason) is on hover
 * and on the page the row leads to, never under the row. At phone width the
 * subject is a row's first line, and the rest its second.
 *
 * `describe(item)` returns `{ at, project, subject: { key, title, note }, event:
 * { word, tone, why }, by, byTitle, commit, took, spend, href }`; By names
 * a role, and `byTitle` (the model) is on hover. `keyHeader`, when
 * given, puts the key in a column of its own (a task's key, as narrow as
 * the task list's; `wideKey` for a sprint's name); `subjectHeader` names
 * the subject column. `numbers` lists which of commit, took and spend
 * this level shows. A row leads to `href`, or `onRowClick` picks it, with
 * `selected` marking the picked one. `ofOneDay` is a day's rows under its
 * name: When is the time alone, the day on hover; `hideHeader` keeps the
 * column labels for assistive technology, where the day above has them.
 */
export function ActivityTable({
  caption,
  items,
  describe,
  subjectHeader,
  keyHeader = null,
  wideKey = false,
  showProject = false,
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
  const columns = [
    {
      key: "when",
      header: "When",
      className: ofOneDay ? "activity-table__when activity-table__when--time" : "activity-table__when",
      render: ({ row }) =>
        ofOneDay ? (
          <Figures quiet title={formatDayTime(row.at)}>
            {formatTime(row.at)}
          </Figures>
        ) : (
          <Figures quiet>{formatDayTime(row.at)}</Figures>
        ),
    },
    showProject
      ? { key: "project", header: "Project", className: "activity-table__project", render: ({ row }) => row.project }
      : null,
    keyHeader
      ? {
          key: "key",
          // A sprint's name is what the row is about.
          phone: wideKey ? "main" : undefined,
          header: keyHeader,
          className: wideKey ? "activity-table__key activity-table__key--wide" : "activity-table__key",
          render: ({ row }) =>
            leadsByKey(row) ? null : (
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
      className: keyHeader ? "activity-table__subject activity-table__subject--titled" : "activity-table__subject",
      render: ({ item, row }) => (
        <Subject
          row={keyHeader && leadsByKey(row) ? { ...row, subject: { title: row.subject.key } } : row}
          withKey={!keyHeader}
          pick={onRowClick ? () => onRowClick(item) : null}
          pressed={selected ? selected(item) : false}
        />
      ),
    },
    {
      key: "event",
      phone: "end",
      header: "What happened",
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
      className: "activity-table__by",
      render: ({ row }) => (row.byTitle ? <span title={row.byTitle}>{row.by}</span> : row.by || ""),
    },
    numbers.includes("commit")
      ? { key: "commit", header: "Commit", className: "activity-table__commit", render: ({ row }) => (row.commit ? <Mono quiet>{row.commit}</Mono> : "") }
      : null,
    numbers.includes("took")
      ? { key: "took", header: "Took", numeric: true, className: "activity-table__took", render: ({ row }) => <Figures quiet>{row.took ? <Took words={row.took} /> : ""}</Figures> }
      : null,
    numbers.includes("spend")
      ? { key: "spend", header: "Spend", numeric: true, className: "activity-table__spend", render: ({ row }) => <Spend amount={row.spend} where="row" quiet /> }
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
      className="activity-table"
    />
  );
}

/**
 * Whether a row that leads somewhere has only its key to say what it is about (a
 * sprint whose name has no number): then the key is its subject, read whole and
 * linked, and not cut in the key's column beside an empty one.
 */
const leadsByKey = ({ subject, href }) => Boolean(href && subject.key && !subject.title && !subject.note);

/**
 * The subject in one line: its key, then its title, all of it on hover. In a
 * list whose rows pick (a task's runs), it is the row's button.
 */
function Subject({ row, withKey, pick, pressed }) {
  const { title, note } = row.subject;
  const key = withKey ? row.subject.key : null;
  const full = [row.subject.key, title, note].filter(Boolean).join(" · ");
  // A note (a step's attempt) follows the title, quieter.
  const text = (
    <>
      {key ? <Figures quiet>{key}</Figures> : null}
      {key && title ? " · " : null}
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

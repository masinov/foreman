import React from "react";

import { usePhone } from "../../app/frame";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Spend } from "../../ui/Spend";
import { CellLine, Table } from "../../ui/Table";
import { formatDayTime, formatTime } from "../../ui/format";
import { byDay } from "./activityDays";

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
 * Every activity list on the dashboard, one shape (owner, 2026-11-21):
 *
 *   When, (Project), (Key), Subject, What happened, By, (numbers)
 *
 * One line per row, the same column widths on every page. The subject is
 * what the level lists (a sprint or the worker on a project, a task on a
 * sprint, a step on a task). A task's key has its own column, as in the task
 * list, and the subject is the title, cut with "…" at the column's width, all of
 * it on hover. What happened is a short phrase in its colour; why (a reviewer's
 * reason, a failure, a person's reason) is on hover and on the page the row
 * leads to, never under the row. At phone width the subject is a row's first
 * line, and the rest its second.
 *
 * `eventFirst` is the order of a project's and the workspace's
 * (docs/design/look/11-activity.html): what happened stands before what it
 * happened to, and By ends the row.
 *
 * `steps` is a task's own: a step's name is short, so what happened has the room
 * and is read whole, and on a phone it stands beside the step.
 *
 * `describe(item)` returns `{ at, project, subject: { key, title, note, said },
 * event: { word, tone, why, short }, by, byTitle, commit, took, spend, href }`; `said`
 * is what follows the title in the rest of its line, outside its link. By names
 * a role, and `byTitle` (the model) is on hover. `keyHeader`, when given, puts
 * the key in a column of its own; `subjectHeader` names the subject column.
 * `numbers` lists which of commit, took and spend this level shows. `when`
 * writes the time. A row leads to `href`, or `onRowClick` picks it, with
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
  showProject = false,
  eventFirst = false,
  steps = false,
  when = formatDayTime,
  numbers = [],
  rowKey,
  onRowClick = null,
  selected = null,
  arrived = null,
  placeholderRows = null,
  ofOneDay = false,
  hideHeader = false,
  className = "",
}) {
  const rows = (items ?? []).map((item) => ({ item, row: describe(item) }));
  // On a phone the facts are a row's second line: with a key among them they are the most, and said short.
  const phone = usePhone();
  const short = phone && Boolean(keyHeader);
  // A list a day at a time is a table for each day, and their columns stand under one another.
  const track = (words) => (ofOneDay ? words : undefined);
  const event = {
    key: "event",
    track: track(steps ? "minmax(var(--column-min-width), 2fr)" : eventFirst ? "var(--activity-event-first-width)" : "minmax(var(--activity-event-first-width), 1fr)"),
    phone: steps ? "beside" : "end",
    header: "What happened",
    className: "activity-table__event",
    render: ({ row }) => (
      <span className={`tone-${row.event.tone ?? "idle"}`} title={row.event.why || row.event.word || undefined}>
        {(short && row.event.short) || row.event.word}
      </span>
    ),
  };
  // On a phone it stands with the facts, on the second line.
  const saidApart = phone && rows.some(({ row }) => row.subject.said);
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
          <Figures quiet>{when(row.at)}</Figures>
        ),
    },
    showProject
      ? { key: "project", header: "Project", track: track("var(--activity-project-width)"), className: "activity-table__project", render: ({ row }) => row.project }
      : null,
    eventFirst ? event : null,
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
        <Subject row={row} saidApart={saidApart} pick={onRowClick ? () => onRowClick(item) : null} pressed={selected ? selected(item) : false} />
      ),
    },
    saidApart
      ? {
          key: "said",
          phone: "rest",
          header: "More about it",
          render: ({ row }) => (
            <CellLine cutOnPhone className="quiet">
              <span className="cell-line__text" title={row.event.why || undefined}>
                {row.subject.said}
              </span>
            </CellLine>
          ),
        }
      : null,
    eventFirst ? null : event,
    {
      key: "by",
      header: "By",
      track: track(eventFirst ? "var(--activity-by-width)" : "minmax(var(--activity-by-width), 1fr)"),
      numeric: eventFirst,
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
      className={["activity-table", eventFirst ? "activity-table--event-first" : "", steps ? "activity-table--steps" : "", keyHeader ? "activity-table--keyed" : "", className].filter(Boolean).join(" ")}
    />
  );
}

/**
 * The same items a day at a time, where the reader is: a section of the page for
 * each day, named "Today", "Yesterday" or "Monday 21 December", its rows with the
 * time alone at their left. The groups are made from every item there is, so a
 * page of older ones goes on with the day the last one stopped in. Takes what
 * ActivityTable takes; the sections are the page's, so it is a child of a Page.
 */
export function ActivityDays({ items, caption, describe, ...table }) {
  return byDay(items, (item) => describe(item).at).map((day) => (
    <Section key={day.key} className="activity-day" title={day.label}>
      <ActivityTable
        {...table}
        caption={`${caption}, ${day.label}`}
        items={day.items}
        describe={describe}
        ofOneDay
        hideHeader
        className="activity-table--day"
      />
    </Section>
  ));
}

/**
 * The subject in one line, all of it on hover. In a list whose rows pick (a
 * task's runs), it is the row's button.
 */
function Subject({ row, saidApart, pick, pressed }) {
  const { key, title, note, said } = row.subject;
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
  const subject = row.href ? (
    <Link className="row-link activity-table__subject-text" href={row.href} title={full}>
      {text}
    </Link>
  ) : (
    <span className="activity-table__subject-text" title={full}>
      {text}
    </span>
  );
  if (!said || saidApart) return subject;
  return (
    <span className="activity-table__line">
      {subject}
      <span className="activity-table__said" title={row.event.why || undefined}>
        {said}
      </span>
    </span>
  );
}

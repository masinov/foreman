import React, { useState } from "react";

import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Section } from "../../ui/Section";
import { CellLine, Table } from "../../ui/Table";
import { formatDayTime, formatNear, formatTime } from "../../ui/format";
import { byDay } from "./activityDays";
import { describeActivity } from "./feedWords";

import "../../styles/activity.css";

/**
 * What happened, why, and what it happened to: one line, cut where the row ends
 * and whole on hover. On a phone the reason has two lines and the title all it
 * needs. The rest of the reason is on the page the row leads to; a row that leads
 * nowhere opens to it.
 */
function Happened({ row }) {
  const [open, setOpen] = useState(false);
  const line = (
    <>
      <span className={`feed__event tone-${row.tone}${row.why && !open ? " feed__event--why" : ""}`}>
        {row.words}
        {row.why ? `: ${row.why}` : ""}
      </span>{" "}
      {row.title ? <span className="feed__about">{row.title}</span> : null}
    </>
  );
  const whole = [row.why, row.title].filter(Boolean).join("\n") || undefined;
  return (
    <CellLine whole={open}>
      {row.href ? (
        <Link className="row-link" href={row.href} title={whole}>
          {line}
        </Link>
      ) : row.why ? (
        <button type="button" className="row-link cell-line__text" title={whole} aria-expanded={open} onClick={() => setOpen(!open)}>
          {line}
        </button>
      ) : (
        <span className="cell-line__text" title={whole}>
          {line}
        </span>
      )}
    </CellLine>
  );
}

/**
 * What happened in a project or in all of them, newest first
 * (docs/design/look/11-activity.html): when, the thing's key, what happened, a
 * few figures and, at the row's end, who did it. `showProject` names the project
 * of each; `ofOneDay` is the rows of one day, with the time alone.
 */
export function ActivityFeed({ caption, items = [], showProject = false, ofOneDay = false, placeholderRows = null }) {
  const rows = items.map((item) => ({ id: `${item.source}:${item.id}`, ...describeActivity(item) }));
  // Each day is a table of its own, and their columns stand under one another.
  const columns = [
    {
      key: "when",
      header: "When",
      track: ofOneDay ? "var(--activity-time-width)" : "max-content",
      render: (row) => (
        <Figures quiet title={formatDayTime(row.at)}>
          {ofOneDay ? formatTime(row.at) : formatNear(row.at)}
        </Figures>
      ),
    },
    showProject ? { key: "project", header: "Project", track: "max-content", className: "feed__project", render: (row) => row.project } : null,
    { key: "key", header: "Key", track: ofOneDay ? "minmax(var(--activity-key-width), max-content)" : "max-content", render: (row) => (row.key ? <Figures quiet>{row.key}</Figures> : "") },
    {
      key: "happened",
      phone: "main",
      header: "What happened",
      track: ofOneDay ? "minmax(var(--column-min-width), var(--activity-line-width))" : "minmax(var(--column-min-width), 1fr)",
      // Where there are no figures the line has their room too.
      span: (row) => (row.detail ? 1 : 2),
      render: (row) => <Happened row={row} />,
    },
    {
      key: "detail",
      header: "Took and spent",
      track: ofOneDay ? "minmax(var(--activity-detail-width), 1fr)" : "max-content",
      render: (row) => (row.detail ? <Figures quiet>{row.detail}</Figures> : ""),
    },
    {
      key: "by",
      phone: "end",
      header: "By",
      numeric: true,
      track: ofOneDay ? "minmax(var(--activity-by-width), max-content)" : "max-content",
      className: "feed__by",
      render: (row) => <span title={row.byTitle || undefined}>{row.by}</span>,
    },
  ].filter(Boolean);
  return (
    <Table caption={caption} columns={columns} rows={rows} rowHref={(row) => row.href} hideHeader placeholderRows={placeholderRows} className="feed" />
  );
}

/**
 * The same a day at a time, where the reader is: a section for each day, named
 * "Today", "Yesterday" or "Monday 21 December". The days are made from every item
 * there is, so a page of older ones goes on with the day the last one stopped in.
 */
export function ActivityDays({ items, caption }) {
  return byDay(items, (item) => item.at).map((day) => (
    <Section key={day.key} title={day.label}>
      <ActivityFeed caption={`${caption}, ${day.label}`} items={day.items} ofOneDay />
    </Section>
  ));
}

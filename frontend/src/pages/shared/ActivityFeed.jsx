import React, { useState } from "react";

import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Group } from "../../ui/Group";
import { CellLine, Table } from "../../ui/Table";
import { formatDayTime, formatNear, formatTime } from "../../ui/format";
import { byDay } from "./activityDays";
import { describeActivity } from "./feedWords";

import "../../styles/activity.css";

/**
 * What happened and what it happened to, on a second line before it is cut. With a
 * reason, which may be a whole review, that has two lines and what it happened to
 * stands under it. The rest of the reason is on the page the row leads to; a row that
 * leads nowhere opens to it.
 */
function Happened({ row }) {
  const [open, setOpen] = useState(false);
  const line = (
    <>
      <span className={`feed__event tone-${row.tone}${row.why && !open ? " feed__event--why" : ""}`}>
        {row.words}
        {row.why ? `: ${row.why}` : ""}
      </span>{" "}
      {row.title ? <span className={row.why ? "feed__about feed__about--under" : "feed__about"}>{row.title}</span> : null}
    </>
  );
  const whole = [row.why, row.title].filter(Boolean).join("\n") || undefined;
  return (
    <CellLine title={!row.why} whole={Boolean(row.why)}>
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
 * What happened in a project or in a sprint, newest first
 * (docs/design/look/11-activity.html): when, the thing's key, what happened with all
 * the room there is and, together at the row's end, a few figures and who did it.
 * `ofOneDay` is the rows of one day, with the time alone.
 */
export function ActivityFeed({ caption, items = [], ofOneDay = false, placeholderRows = null }) {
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
    { key: "key", header: "Key", track: ofOneDay ? "minmax(var(--activity-key-width), max-content)" : "max-content", render: (row) => (row.key ? <Figures quiet>{row.key}</Figures> : "") },
    {
      key: "happened",
      phone: "main",
      header: "What happened",
      track: "minmax(var(--column-min-width), 1fr)",
      // Where there are no figures the line has their room too.
      span: (row) => (row.detail ? 1 : 2),
      render: (row) => <Happened row={row} />,
    },
    {
      key: "detail",
      header: "Took and spent",
      numeric: true,
      track: ofOneDay ? "minmax(var(--activity-detail-width), max-content)" : "max-content",
      render: (row) => (row.detail ? <Figures quiet>{row.detail}</Figures> : ""),
    },
    {
      key: "by",
      header: "By",
      numeric: true,
      track: ofOneDay ? "minmax(var(--activity-by-width), max-content)" : "max-content",
      className: "feed__by",
      render: (row) => <span title={row.byTitle || undefined}>{row.by}</span>,
    },
  ];
  return (
    <Table caption={caption} columns={columns} rows={rows} rowHref={(row) => row.href} hideHeader placeholderRows={placeholderRows} className="feed" />
  );
}

/**
 * The same a day at a time, where the reader is, for the block of that list: a group for each day, named
 * "Today", "Yesterday" or "Monday 21 December". The days are made from every item
 * there is, so a page of older ones goes on with the day the last one stopped in.
 */
export function ActivityDays({ items, caption }) {
  return byDay(items, (item) => item.at).map((day) => (
    <Group key={day.key} title={day.label}>
      <ActivityFeed caption={`${caption}, ${day.label}`} items={day.items} ofOneDay />
    </Group>
  ));
}

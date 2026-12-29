import React, { useState } from "react";

import { listActivity, RECENT_PARTS } from "../../api/activity";
import { useResource } from "../../api/useResource";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Figures } from "../../ui/Figures";
import { DetailsGroup } from "../../ui/WithDetails";
import { formatDayTime, formatNear } from "../../ui/format";
import { describeActivity } from "../shared/feedWords";

// How much of what happened is shown at first, and in all. Each project's
// Activity has the rest.
const RECENT_FIRST = 5;
const RECENT_SHOWN = 10;

/**
 * One thing that happened: what and when, to which task or sprint, where and by
 * whom. What happened has two lines. The rest of its reason is on the page the
 * row leads to; one that leads nowhere opens to it.
 */
function RecentItem({ item }) {
  const [open, setOpen] = useState(false);
  const row = describeActivity(item);
  const about = [row.key, row.title].filter(Boolean).join(" ");
  const event = (
    <span className={`tone-${row.tone} recent__event${open ? " recent__event--open" : ""}`} title={row.why || undefined}>
      {row.words}
      {row.why ? `: ${row.why}` : ""}
    </span>
  );
  return (
    <li className="aside-list__item">
      <div className="aside-list__line recent__line">
        {row.why && !row.href ? (
          <button type="button" className="row-link" aria-expanded={open} onClick={() => setOpen(!open)}>
            {event}
          </button>
        ) : (
          event
        )}
        <Figures quiet title={formatDayTime(row.at)}>
          {formatNear(row.at)}
        </Figures>
      </div>
      {about ? (
        <p className="cell-under recent__about">
          {row.href ? (
            <Link className="row-link" href={row.href} title={about}>
              {about}
            </Link>
          ) : (
            about
          )}
        </p>
      ) : null}
      <p className="cell-under" title={row.byTitle || undefined}>
        {[row.project, row.by, row.detail].filter(Boolean).join(", ")}
      </p>
    </li>
  );
}

/** What happened last in every project. */
export function RecentGroup() {
  const { data, error } = useResource(["activity", "workspace"], (client, options) =>
    listActivity(client, { parts: RECENT_PARTS, limit: RECENT_SHOWN, count: false, ...options }),
  );
  const [all, setAll] = useState(false);
  if (!data && !error) return null;
  const items = data?.items ?? [];
  return (
    <DetailsGroup id="recent-title" title="Recent">
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {data && !items.length ? <p className="empty">Nothing has happened yet.</p> : null}
      {items.length ? (
        <ul className="aside-list" aria-label="Recent">
          {items.slice(0, all ? RECENT_SHOWN : RECENT_FIRST).map((item) => (
            <RecentItem key={`${item.source}:${item.id}`} item={item} />
          ))}
        </ul>
      ) : null}
      {items.length > RECENT_FIRST ? (
        <Button variant="ghost" className="list-more expander" onClick={() => setAll(!all)}>
          <Caret direction={all ? "up" : "down"} />
          {all ? "Show fewer" : `Show ${items.length - RECENT_FIRST} more`}
        </Button>
      ) : null}
    </DetailsGroup>
  );
}

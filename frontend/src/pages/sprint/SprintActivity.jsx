import React, { useId, useState } from "react";

import { ACTIVITY_KINDS as K } from "../../api/activity";
import { listSprintActivity } from "../../api/sprints";
import { useDelayedFlag } from "../../api/useResource";
import { usePagedList } from "../../api/usePagedList";
import { Button } from "../../ui/Button";
import { ListPager } from "../../ui/ListPager";
import { Section } from "../../ui/Section";
import { Select } from "../../ui/Select";
import { ActivityDays, ActivityFeed } from "../shared/ActivityFeed";
import { userName, whoWord } from "../shared/activityWords";

// Design README: activity 25 at a time.
export const STEPS_PAGE = 25;

const FILTERS = [
  { key: "all", label: "All", problems: false },
  { key: "problems", label: "Problems", problems: true },
];

// The roles come first, then the engine, then people.
const LAST = ["foreman", "user"];

const EMPTY = {
  all: "Nothing has happened to this sprint's tasks yet.",
  problems: "Nothing was sent back, failed or was blocked in this sprint.",
};
const EMPTY_BY = "Nothing in this sprint matches these filters.";

// What a person did to a task by hand, as the project's Activity names it.
const BY_HAND = {
  closed: K.taskCompleted,
  cancelled: K.taskCancelled,
  blocked: K.taskBlocked,
  unblocked: K.taskUnblocked,
  reopened: K.taskReopened,
  "merge corrected": K.mergeCorrected,
  "accepted a frozen change": K.frozenAccepted,
  "released from its gate": K.gateReleased,
};

/** A row of the sprint's activity as the project's has it, so that both say one thing in one way. */
function asActivity(item) {
  const run = item.source === "run";
  return {
    ...item,
    kind: run ? item.source : BY_HAND[item.outcome],
    detail: item.outcome_detail,
    // Its own is the commit the run ran on; the feed names the one a merge landed as.
    commit_sha: item.merged_sha,
    // A person by name where the record has it; an agent by its role.
    actor: run && item.who && !LAST.includes(item.who) ? `agent:${item.who}` : item.who === "foreman" ? item.who : userName(item.actor),
  };
}

/** Everyone, then each role, Foreman and users that appear in the sprint's activity. */
function byOptions(who, chosen) {
  const present = [...new Set([...(who ?? []), ...(chosen ? [chosen] : [])])];
  const roles = present.filter((value) => !LAST.includes(value));
  return [...roles, ...LAST.filter((value) => present.includes(value))];
}

/**
 * The sprint's Activity tab: what happened to its tasks, by day, newest first
 * (docs/design/look/11-activity.html): the
 * work of an agent, tests, a review, a user's decision, a merge, a block,
 * and what a user did by hand. Steps that only keep a record are left out
 * (the API says which). By keeps what one role, Foreman or users did;
 * Problems keeps what sent a task back or stopped it. Both are on the tab
 * line (`tabLine(controls)`). The list reads again whenever the project
 * changes.
 */
export function SprintActivity({ sprintId, tabLine, withDetails = (content) => content }) {
  const byId = useId();
  const [filterKey, setFilterKey] = useState("all");
  const [by, setBy] = useState("");
  const filter = FILTERS.find((entry) => entry.key === filterKey);
  const list = usePagedList(
    ["sprint-activity", sprintId, filterKey, by],
    (client, options) => listSprintActivity(client, sprintId, { problems: filter.problems, by, ...options }),
    { pageSize: STEPS_PAGE },
  );
  const placeholder = useDelayedFlag(list.loading && !list.items);
  const filtered = Boolean(by) || filter.problems;

  return (
    <>
      {tabLine(
        <>
          <label className="tabs__label" htmlFor={byId}>
            By
          </label>
          <Select id={byId} className="tabs__select" value={by} onChange={(event) => setBy(event.target.value)}>
            <option value="">Everybody</option>
            {byOptions(list.meta?.who, by).map((value) => (
              <option key={value} value={value}>
                {whoWord(value)}
              </option>
            ))}
          </Select>
          <div className="filter-group" role="group" aria-label="Show">
            {FILTERS.map((entry) => (
              <Button
                key={entry.key}
                variant="ghost"
                small
                className="filter-group__option"
                aria-pressed={entry.key === filterKey}
                onClick={() => setFilterKey(entry.key)}
              >
                {entry.label}
              </Button>
            ))}
          </div>
        </>,
      )}
      {withDetails(
        <>
          {list.error ? (
            <p className="notice notice--error" role="alert">
              {list.error}
            </p>
          ) : null}
          {placeholder ? (
            <Section label="Activity">
              <ActivityFeed caption="Activity" placeholderRows={3} ofOneDay />
            </Section>
          ) : null}
          {list.items?.length === 0 ? <p className="empty">{by ? EMPTY_BY : EMPTY[filterKey]}</p> : null}
          {list.items ? <ActivityDays caption={filtered ? "Activity, filtered" : "Activity"} items={list.items.map(asActivity)} /> : null}
          <ListPager
            more="Earlier"
            loading={list.loadingMore}
            hasMore={list.hasMore}
            expanded={list.expanded}
            onMore={() => list.loadMore()}
            onFewer={list.collapse}
          />
        </>,
      )}
    </>
  );
}

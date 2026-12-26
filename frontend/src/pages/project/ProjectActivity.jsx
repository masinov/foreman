import React, { useState } from "react";

import { listMilestones, MILESTONE_FILTERS } from "../../api/milestones";
import { useDelayedFlag } from "../../api/useResource";
import { usePagedList } from "../../api/usePagedList";
import { Button } from "../../ui/Button";
import { ControlLine } from "../../ui/ControlLine";
import { ListPager } from "../../ui/ListPager";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { TitleBlock } from "../../ui/TitleBlock";
import { MilestoneDays, MilestoneTable } from "../shared/milestones";

// Design README: activity 25 at a time.
export const ACTIVITY_PAGE = 25;

// What is true when a filter finds nothing, and what would appear.
const EMPTY = {
  all: "Nothing has happened yet. Sprints being planned, starting and finishing, pauses and blocks, appear here.",
  sprints: "No sprint has been planned, started or finished yet.",
  holds: "Nothing has been paused or blocked yet.",
  worker: "No worker has run yet.",
};

/**
 * The project's Activity: what happened to the project's sprints, the pauses and
 * blocks put on its work (ADR-0043), and its worker, newest first, a day at a
 * time (docs/design/look/11-activity.html). What happened to a task is on its
 * sprint's page.
 */
export function ProjectActivity({ projectId }) {
  const [filterKey, setFilterKey] = useState("all");
  const filter = MILESTONE_FILTERS.find((entry) => entry.key === filterKey);
  const list = usePagedList(
    ["milestones", projectId, filterKey],
    (client, options) => listMilestones(client, { projectId, kinds: filter.kinds, ...options }),
    { pageSize: ACTIVITY_PAGE },
  );
  const placeholder = useDelayedFlag(list.loading && !list.items);

  return (
    <Page>
      <TitleBlock title="Activity" sub="What happened to the project’s sprints, its work and its worker." />
      <ControlLine>
        <div className="filter-group" role="group" aria-label="Show">
          {MILESTONE_FILTERS.map((entry) => (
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
      </ControlLine>
      {list.error ? (
        <p className="notice notice--error" role="alert">
          {list.error}
        </p>
      ) : null}
      {placeholder ? (
        <Section label="Activity">
          <MilestoneTable caption="Activity" placeholderRows={3} hideHeader />
        </Section>
      ) : null}
      {list.items && list.items.length === 0 ? <p className="empty">{EMPTY[filterKey]}</p> : null}
      {list.items ? <MilestoneDays caption="Activity" items={list.items} /> : null}
      <ListPager
        more="Earlier"
        loading={list.loadingMore}
        hasMore={list.hasMore}
        expanded={list.expanded}
        onMore={() => list.loadMore()}
        onFewer={list.collapse}
      />
    </Page>
  );
}

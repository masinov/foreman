import React, { useState } from "react";

import { ACTIVITY_FILTERS, listActivity, listActors } from "../../api/activity";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { usePagedList } from "../../api/usePagedList";
import { ControlLine } from "../../ui/ControlLine";
import { Field } from "../../ui/Field";
import { ListPager } from "../../ui/ListPager";
import { Menu } from "../../ui/Menu";
import { Page } from "../../ui/Page";
import { PageHead } from "../../ui/PageHead";
import { Section } from "../../ui/Section";
import { ActivityDays, ActivityFeed } from "../shared/ActivityFeed";
import { actorWords } from "../shared/feedWords";
import { useSettled } from "../shared/useSettled";

// Design README: activity 25 at a time.
export const ACTIVITY_PAGE = 25;

const EVERYBODY = "Everybody";

/**
 * The project's Activity (docs/design/look/11-activity.html): what happened to
 * its sprints, tasks and findings, the pauses and blocks put on its work
 * (ADR-0043) and its worker, newest first, a day at a time, each with who did
 * it. It is filtered by a key or a title, by part and by who.
 */
export function ProjectActivity({ projectId }) {
  const [filter, setFilter] = useState("");
  const q = useSettled(filter.trim());
  const [part, setPart] = useState(ACTIVITY_FILTERS[0]);
  const [by, setBy] = useState(null);
  const list = usePagedList(
    ["activity", projectId, part.key, by, q],
    (client, options) => listActivity(client, { projectId, parts: part.parts, by, q, ...options }),
    { pageSize: ACTIVITY_PAGE },
  );
  const placeholder = useDelayedFlag(list.loading && !list.items);
  // Everyone the project's activity names, whatever the filters: read once, and not with each page.
  const who = useResource(["activity-who", projectId], (client, options) => listActors(client, projectId, options));
  const people = (who.data ?? []).map((actor) => ({ actor, label: actorWords(actor) })).sort((a, b) => a.label.localeCompare(b.label));
  const filtered = Boolean(q || by || part.parts.length);

  return (
    <Page>
      <PageHead title="Activity" />
      <Section label="Activity">
        <ControlLine label="Filter activity">
          <Field
            label="Filter activity"
            hideLabel
            type="search"
            placeholder="Filter activity"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            className="control-line__filter"
          />
          <Menu
            label="What to show"
            trigger={part.label}
            triggerLabel={`What to show: ${part.label}`}
            triggerClassName="menu__trigger--button"
            items={ACTIVITY_FILTERS.map((entry) => ({ key: entry.key, label: entry.label, current: entry === part, onSelect: () => setPart(entry) }))}
          />
          <Menu
            label="Whose"
            trigger={by ? actorWords(by) : EVERYBODY}
            triggerLabel={`Whose: ${by ? actorWords(by) : EVERYBODY}`}
            triggerClassName="menu__trigger--button"
            items={[
              { key: "everybody", label: EVERYBODY, current: by === null, onSelect: () => setBy(null) },
              ...people.map(({ actor, label }) => ({ key: actor, label, current: actor === by, onSelect: () => setBy(actor) })),
            ]}
          />
        </ControlLine>
        {list.error ? (
          <p className="notice notice--error" role="alert">
            {list.error}
          </p>
        ) : null}
        {placeholder ? <ActivityFeed caption="Activity" placeholderRows={3} ofOneDay /> : null}
        {list.items?.length === 0 ? <p className="empty">{filtered ? "Nothing matches." : "Nothing has happened yet."}</p> : null}
        {list.items ? <ActivityDays caption="Activity" items={list.items} /> : null}
        <ListPager
          more="Earlier"
          loading={list.loadingMore}
          hasMore={list.hasMore}
          expanded={list.expanded}
          onMore={() => list.loadMore()}
          onFewer={list.collapse}
        />
      </Section>
    </Page>
  );
}

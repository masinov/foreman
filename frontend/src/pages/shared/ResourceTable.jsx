import React, { useState } from "react";

import { DECIDERS } from "../../api/resources";
import { paths } from "../../app/paths";
import { sprintStep } from "../../app/Path";
import { Link } from "../../app/router";
import { Caret } from "../../ui/Caret";
import { formatDuration } from "../../ui/format";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { useFocusKept } from "../../ui/useFocusKept";
import { aboutWords, atOnce, decidedWords, freeWords, isNamed, resourceTitle, stepWords, turnWords, upperFirst, waitedWords, whereWords } from "./resourceWords";
import { whenSet } from "./workWords";

/**
 * Who holds a resource or waits for it: a task or a sprint, as a link. Of
 * another project's the API says only that it is one. `projectNames` (by id) is
 * given on the workspace's pages, where whose task it is must be said.
 */
function Who({ entry, titled = false, projectNames = null }) {
  if (entry.another_project) return <span className="secondary">Another project</span>;
  const project = projectNames ? <span className="quiet"> · {projectNames[entry.project_id] ?? entry.project_id}</span> : null;
  if (entry.task_id && !entry.task_key) return <span className="secondary">A task no longer there</span>;
  if (entry.task_id) {
    return (
      <span>
        <Link className="row-link" href={paths.task(entry.task_id)} title={entry.task_title || undefined}>
          <Figures>{entry.task_key}</Figures>
          {titled && entry.task_title ? ` ${entry.task_title}` : null}
        </Link>
        {project}
      </span>
    );
  }
  if (entry.sprint_id) {
    return (
      <span>
        <Link className="row-link" href={paths.sprint(entry.sprint_id)} title={entry.sprint_title}>
          {titled ? entry.sprint_title : sprintStep(entry.sprint_title)}
        </Link>
        {project}
      </span>
    );
  }
  return <span className="secondary">A step that is ending</span>;
}

/** One line for each that holds it, or each that waits: who, the step, since when. */
export function WhoList({ entries, since, running = false, empty, projectNames = null }) {
  if (!entries.length) return <span className="quiet">{empty}</span>;
  return (
    <ul className="resource-who">
      {entries.map((entry, index) => {
        const project = projectNames && !entry.another_project ? projectNames[entry.project_id] ?? entry.project_id : "";
        const words = [stepWords(entry), project, entry[since] ? `since ${whenSet(entry[since])}` : ""].filter(Boolean).join(" · ");
        const who = <Who entry={entry} />;
        return (
          <li key={`${entry.task_id ?? entry.instance_id ?? "other"}-${index}`}>
            {running ? <Status tone="running">{who}</Status> : who} <span className="secondary">{words}</span>
          </li>
        );
      })}
    </ul>
  );
}

/** Until when it is held; of another project's hold the API does not say whether a step or a command has it. */
function untilWords(entry) {
  if (entry.another_project) return "it is given back";
  return entry.kind === "command" ? "the command ends" : "the step ends";
}

/** Who holds a resource and then who waits, in the order they take it. */
export function OrderTable({ resource, projectNames = null }) {
  const rows = [
    ...resource.held_by.map((entry) => ({ entry, order: "Holds", at: entry.acquired_at, until: untilWords(entry) })),
    ...resource.waiting.map((entry, index) => ({ entry, order: turnWords(index), at: entry.asked_at, until: "keeps its place" })),
  ].map((row, index) => ({ ...row, id: index }));
  if (!rows.length) return null;
  return (
    <Table
      caption={`Who holds ${resourceTitle(resource)} and who waits, in order`}
      className="resource-order"
      stacked
      rows={rows}
      columns={[
        { key: "order", header: "In order", className: "resources__nowrap", render: (row) => <span className="secondary">{row.order}</span> },
        { key: "who", header: "Task", render: (row) => <Who entry={row.entry} titled projectNames={projectNames} /> },
        { key: "step", header: "Step", render: (row) => stepWords(row.entry) },
        { key: "since", header: "Since", className: "resources__nowrap", render: (row) => <Figures quiet>{whenSet(row.at)}</Figures> },
        { key: "until", header: "Until", className: "resources__nowrap", render: (row) => <span className="secondary">{row.until}</span> },
      ]}
    />
  );
}

function AtOnce({ resource }) {
  const { counted, text } = atOnce(resource);
  return <Figures quiet={!counted}>{text}</Figures>;
}

/** That an agent reported a resource and no owner has confirmed it yet. */
export function Unconfirmed({ resource }) {
  if (!resource.waits_confirmation) return null;
  return (
    <Status tone="attention">
      Not confirmed
    </Status>
  );
}

/** The task or person that made a resource; a task of another project is not named. */
function Maker({ madeBy, projectNames }) {
  // A person's login, as it is written.
  if (madeBy.kind === "person") return madeBy.words;
  if (madeBy.kind !== "task" || madeBy.another_project || !madeBy.task_exists) return upperFirst(madeBy.words);
  return <Who entry={madeBy} titled projectNames={projectNames} />;
}

/** Who made a resource and how to remove it, which a person does: Foreman only keeps the text. */
export function ResourceOrigin({ resource, projectNames = null }) {
  return (
    <dl className="details-list resource-origin">
      <div className="details-list__row">
        <dt>Made by</dt>
        <dd>
          <Maker madeBy={resource.made_by} projectNames={projectNames} />
        </dd>
      </div>
      <div className="details-list__row">
        <dt>How to remove it</dt>
        <dd className="resource-origin__how">
          {resource.remove_how ?? upperFirst(resource.remove_how_words)}
        </dd>
      </div>
      {resource.reported_by ? (
        <div className="details-list__row">
          <dt>Reported by</dt>
          <dd>
            {resource.waits_confirmation ? (
              <>
                An agent, and not yet confirmed. No step may name it until an owner confirms it at the terminal, with{" "}
                <Mono>
                  foreman resource confirm {resource.name} --project {resource.project_id}
                </Mono>
              </>
            ) : (
              `An agent, confirmed by ${resource.confirmed_by ?? "the server"}`
            )}
          </dd>
        </div>
      ) : null}
    </dl>
  );
}

function Opened({ resource, projectNames }) {
  const about = aboutWords(resource);
  return (
    <div className="resources__opened" id={`resource-${resource.id}`} data-place-of={resource.id}>
      <OrderTable resource={resource} projectNames={projectNames} />
      {resource.held_by.length + resource.waiting.length === 0 ? (
        <p className="quiet">
          {resource.decided_by === "foreman" ? "Nothing holds it now and nothing waits for it." : "Foreman does not count it, so who uses it is not recorded."}
        </p>
      ) : null}
      {about ? <p className="quiet resources__about">{about}</p> : null}
      <ResourceOrigin resource={resource} projectNames={projectNames} />
    </div>
  );
}

/**
 * Resources, one a row: where each lives, who decides its use, how many may
 * hold it, who does and who waits. A row opens in place to show the order;
 * its name leads to its page (`href(resource)`). With `projectNames` the table
 * is the workspace's, which names each project that holds or uses one.
 */
export function ResourceTable({ caption, resources, href, projectNames = null, placeholder = false }) {
  const [opened, setOpened] = useState(() => new Set());
  const root = useFocusKept();
  function toggle(id) {
    setOpened((before) => {
      const next = new Set(before);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }
  const columns = [
    {
      key: "name",
      header: "Resource",
      className: "resources__name-cell",
      render: (resource) => {
        const open = opened.has(resource.id);
        const title = resourceTitle(resource);
        return (
          <span className="resources__name">
            <button
              type="button"
              className="resources__toggle"
              aria-expanded={open}
              aria-controls={open ? `resource-${resource.id}` : undefined}
              aria-label={`Who holds ${title} and who waits, in order`}
              onClick={() => toggle(resource.id)}
            >
              <Caret direction={open ? "down" : "right"} />
            </button>
            <span className="resources__title">
              <Link className="row-link" href={href(resource)} data-place={resource.id}>
                {isNamed(resource) ? <span>{title}</span> : title}
              </Link>
              <Unconfirmed resource={resource} />
            </span>
          </span>
        );
      },
    },
    { key: "where", header: "Where", className: "resources__nowrap", render: (resource) => <span className="secondary">{whereWords(resource)}</span> },
    { key: "decides", header: "Who decides", render: (resource) => <span className="secondary">{decidedWords(resource)}</span> },
    { key: "at-once", header: "At once", numeric: true, render: (resource) => <AtOnce resource={resource} /> },
    {
      key: "held",
      header: "Held by",
      render: (resource) => (
        <WhoList entries={resource.held_by} since="acquired_at" running empty={freeWords(resource)} projectNames={projectNames} />
      ),
    },
    {
      key: "waiting",
      header: "Waiting",
      render: (resource) => <WhoList entries={resource.waiting} since="asked_at" empty="Nobody" projectNames={projectNames} />,
    },
    projectNames
      ? {
          key: "used-by",
          header: "Used by",
          render: (resource) => <span className="secondary">{usedByWords(resource, projectNames)}</span>,
        }
      : null,
    // Only a project's listing says it, and only while a sprint is active.
    resources?.some((resource) => resource.waited_this_sprint)
      ? {
          key: "waited",
          header: "Waited this sprint",
          numeric: true,
          render: (resource) => (waitedWords(resource) ? <Figures className="secondary">{waitedWords(resource)}</Figures> : null),
        }
      : null,
  ].filter(Boolean);
  return (
    <div className="resources" ref={root} tabIndex={-1} role="group" aria-label={caption}>
      <Table
        caption={caption}
        columns={columns}
        stacked
        rows={resources ?? []}
        placeholderRows={placeholder ? 3 : null}
        isExpanded={(resource) => opened.has(resource.id)}
        renderExpanded={(resource) => <Opened resource={resource} projectNames={projectNames} />}
      />
    </div>
  );
}

/** The resources that kept the project's steps waiting in the active sprint, the longest first. */
export function WaitsTable({ resources, href }) {
  const rows = resources
    .filter((resource) => resource.waited_this_sprint?.waits)
    .sort((a, b) => b.waited_this_sprint.seconds - a.waited_this_sprint.seconds || b.waited_this_sprint.waits - a.waited_this_sprint.waits);
  if (!rows.length) return null;
  return (
    <Table
      caption="How long each resource kept steps waiting this sprint"
      stacked
      rows={rows}
      columns={[
        {
          key: "name",
          header: "Resource",
          render: (resource) => (
            <Link className="row-link" href={href(resource)}>
              {isNamed(resource) ? <span>{resourceTitle(resource)}</span> : resourceTitle(resource)}
            </Link>
          ),
        },
        { key: "where", header: "Where", render: (resource) => <span className="secondary">{whereWords(resource)}</span> },
        { key: "at-once", header: "At once", numeric: true, render: (resource) => <AtOnce resource={resource} /> },
        { key: "waits", header: "Waits", numeric: true, render: (resource) => <Figures>{resource.waited_this_sprint.waits}</Figures> },
        {
          key: "waited",
          header: "Waited this sprint",
          numeric: true,
          render: (resource) => <Figures>{formatDuration(resource.waited_this_sprint.seconds)}</Figures>,
        },
      ]}
    />
  );
}

/** The projects that name a server's resource; a cap and a worker's are not named. */
export function usedByWords(resource, projectNames) {
  if (resource.caps_backend) return "Every project";
  if (!resource.used_by_projects) return "Projects it may serve";
  if (!resource.used_by_projects.length) return "No project";
  return resource.used_by_projects.map((id) => projectNames[id] ?? id).join(", ");
}

/** The facts at the head of a resource's page (docs/design/navigation-draft/14). */
export function ResourceFacts({ resource, projectNames = null }) {
  return (
    <dl className="summary resource-facts">
      <div className="summary__item">
        <dt>At once</dt>
        <dd>
          <AtOnce resource={resource} />
        </dd>
      </div>
      <div className="summary__item">
        <dt>Held by</dt>
        <dd>
          <WhoList entries={resource.held_by} since="acquired_at" running empty={freeWords(resource)} projectNames={projectNames} />
        </dd>
      </div>
      <div className="summary__item">
        <dt>Waiting</dt>
        <dd>
          <WhoList entries={resource.waiting} since="asked_at" empty="Nobody" projectNames={projectNames} />
        </dd>
      </div>
      {resource.waited_this_sprint && resource.decided_by === DECIDERS.foreman ? (
        <div className="summary__item">
          <dt>Waited this sprint</dt>
          <dd>{waitedWords(resource) ? <Figures className="secondary">{waitedWords(resource)}</Figures> : <span className="quiet">No waits</span>}</dd>
        </div>
      ) : null}
      {projectNames ? (
        <div className="summary__item">
          <dt>Used by</dt>
          <dd className="secondary">{usedByWords(resource, projectNames)}</dd>
        </div>
      ) : null}
    </dl>
  );
}

/** "Recorded at the server; Foreman decides its use.", after what was written of it. */
export function ResourceSub({ resource, projectName = "the project" }) {
  const where = {
    project: `Recorded at ${projectName}`,
    server: "Recorded at the server",
    worker: `Recorded at the worker ${resource.worker_name}`,
  }[resource.place];
  const who = {
    foreman: "Foreman decides its use",
    manager: `a manager outside decides its use (${resource.manager})`,
    nobody: "nobody decides its use, so it is not counted",
  }[resource.decided_by];
  const about = aboutWords(resource);
  return (
    <p className="page-sub">
      {about ? `${/[.!?]$/.test(about) ? about : `${about}.`} ` : ""}
      {where}; {who}.
    </p>
  );
}

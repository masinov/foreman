import React, { useState } from "react";

import { DECIDERS } from "../../api/resources";
import { paths } from "../../app/paths";
import { sprintStep } from "../../app/Path";
import { useNarrow } from "../../app/frame";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { formatDuration } from "../../ui/format";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { useFocusKept } from "../../ui/useFocusKept";
import { DetailsGroup, DetailsList } from "../../ui/WithDetails";
import { aboutWords, atOnce, decidedWords, freeWords, resourceTitle, stepWords, turnWords, upperFirst, waitedWords, whereWords } from "./resourceWords";
import { whenSet } from "./workWords";

/**
 * Who holds a resource or waits for it: a task or a sprint, as a link. Of
 * another project's the API says only that it is one. `projectNames` (by id) is
 * given on the workspace's pages, where whose task it is must be said.
 */
function Who({ entry, titled = false, projectNames = null }) {
  if (entry.another_project) return <span className="secondary">Another project</span>;
  const project = projectNames ? <span className="quiet"> in {projectNames[entry.project_id] ?? entry.project_id}</span> : null;
  if (entry.task_id && !entry.task_key) return <span className="secondary">A task no longer there</span>;
  if (entry.task_id) {
    return (
      <span>
        <Link className="row-link" href={paths.task(entry.task_id)} title={entry.task_title || undefined}>
          <Figures quiet={!titled}>{entry.task_key}</Figures>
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
export function WhoList({ entries, since, empty, projectNames = null }) {
  if (!entries.length) return <span className="quiet">{empty}</span>;
  return (
    <ul className="resource-who">
      {entries.map((entry, index) => {
        const project = projectNames && !entry.another_project ? `in ${projectNames[entry.project_id] ?? entry.project_id}` : "";
        const what = [stepWords(entry), project].filter(Boolean).join(" ");
        return (
          <li key={`${entry.task_id ?? entry.instance_id ?? "other"}-${index}`}>
            <Who entry={entry} />
            <span className="secondary">
              {what ? ` ${what}` : ""}
              {entry[since] ? `, since ${whenSet(entry[since])}` : ""}
            </span>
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
      rows={rows}
      columns={[
        { key: "order", header: "In order", phone: "beside", className: "resources__nowrap secondary", render: (row) => row.order },
        { key: "who", header: "Task", phone: "main", render: (row) => <Who entry={row.entry} titled projectNames={projectNames} /> },
        { key: "step", header: "Step", className: "secondary", render: (row) => stepWords(row.entry) },
        { key: "since", header: "Since", phone: "labelled", className: "resources__nowrap", render: (row) => <Figures quiet>{whenSet(row.at)}</Figures> },
        { key: "until", header: "Until", phone: "labelled", className: "resources__nowrap secondary", render: (row) => row.until },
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
function originRows(resource, projectNames) {
  return [
    { key: "made", term: "Made by", value: <Maker madeBy={resource.made_by} projectNames={projectNames} /> },
    {
      key: "remove",
      term: "How to remove it",
      value: <span className="resource-origin__how">{resource.remove_how ?? upperFirst(resource.remove_how_words)}</span>,
    },
    resource.reported_by
      ? {
          key: "reported",
          term: "Reported by",
          value: resource.waits_confirmation ? (
            <>
              An agent, and not yet confirmed. No step may name it until an owner confirms it at the terminal, with{" "}
              <Mono>
                foreman resource confirm {resource.name} --project {resource.project_id}
              </Mono>
            </>
          ) : (
            `An agent, confirmed by ${resource.confirmed_by ?? "the server"}`
          ),
        }
      : null,
  ];
}

const waited = (resource) => (waitedWords(resource) ? <Figures className="secondary">{waitedWords(resource)}</Figures> : null);

/** What a phone's row has no room for, said where the row opens. */
function countRows(resource, projectNames) {
  return [
    { key: "decides", term: "Who decides", value: decidedWords(resource) },
    { key: "at-once", term: "At once", value: <AtOnce resource={resource} /> },
    projectNames ? { key: "used-by", term: "Used by", value: usedByWords(resource, projectNames) } : null,
    waited(resource) ? { key: "waited", term: "Waited this sprint", value: waited(resource) } : null,
  ];
}

function Opened({ resource, projectNames, narrow }) {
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
      <DetailsList rows={[...(narrow ? countRows(resource, projectNames) : []), ...originRows(resource, projectNames)]} />
    </div>
  );
}

/**
 * Resources, one a row: where each lives, who decides its use, how many may
 * hold it, who does and who waits. A row opens in place to show the order;
 * its name leads to its page (`href(resource)`). With `projectNames` the table
 * is the workspace's, which names each project that holds or uses one;
 * `placed` false leaves out where each is, on the page of the one place.
 */
export function ResourceTable({ caption, resources, href, projectNames = null, placed = true, placeholder = false }) {
  const narrow = useNarrow();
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
      render: (resource) => (
        <span className="resources__title">
          <Link className="row-link" href={href(resource)} data-place={resource.id}>
            {resourceTitle(resource)}
          </Link>
          <Unconfirmed resource={resource} />
        </span>
      ),
    },
    placed ? { key: "where", header: "Where", className: "resources__nowrap secondary", render: whereWords } : null,
    narrow ? null : { key: "decides", header: "Who decides", className: "secondary", render: decidedWords },
    narrow ? null : { key: "at-once", header: "At once", numeric: true, render: (resource) => <AtOnce resource={resource} /> },
    {
      key: "held",
      header: "Held by",
      className: "resources__held",
      render: (resource) => <WhoList entries={resource.held_by} since="acquired_at" empty={freeWords(resource)} projectNames={projectNames} />,
    },
    {
      key: "waiting",
      header: "Waiting",
      phone: "labelled",
      render: (resource) => <WhoList entries={resource.waiting} since="asked_at" empty="Nobody" projectNames={projectNames} />,
    },
    projectNames && !narrow
      ? {
          key: "used-by",
          header: "Used by",
          className: "secondary",
          render: (resource) => usedByWords(resource, projectNames),
        }
      : null,
    // Only a project's listing says it, and only while a sprint is active.
    !narrow && resources?.some((resource) => resource.waited_this_sprint)
      ? {
          key: "waited",
          header: "Waited this sprint",
          numeric: true,
          render: waited,
        }
      : null,
    {
      key: "opens",
      header: <span className="visually-hidden">The order</span>,
      phone: "opens",
      className: "resources__opens",
      render: (resource) => {
        const open = opened.has(resource.id);
        return (
          <Button
            small
            iconOnly
            variant="ghost"
            icon={open ? "chevron-up" : "chevron-down"}
            aria-expanded={open}
            aria-controls={open ? `resource-${resource.id}` : undefined}
            aria-label={`Who holds ${resourceTitle(resource)} and who waits, in order`}
            onClick={() => toggle(resource.id)}
          />
        );
      },
    },
  ].filter(Boolean);
  return (
    <div className="resources" ref={root} tabIndex={-1} role="group" aria-label={caption}>
      <Table
        caption={caption}
        columns={columns}
        rows={resources ?? []}
        onRowClick={(resource) => toggle(resource.id)}
        placeholderRows={placeholder ? 3 : null}
        isExpanded={(resource) => opened.has(resource.id)}
        renderExpanded={(resource) => <Opened resource={resource} projectNames={projectNames} narrow={narrow} />}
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
      rows={rows}
      columns={[
        {
          key: "name",
          header: "Resource",
          render: (resource) => (
            <Link className="row-link" href={href(resource)}>
              {resourceTitle(resource)}
            </Link>
          ),
        },
        { key: "where", header: "Where", className: "secondary", render: whereWords },
        { key: "at-once", header: "At once", phone: "labelled", numeric: true, render: (resource) => <AtOnce resource={resource} /> },
        { key: "waits", header: "Waits", phone: "labelled", numeric: true, render: (resource) => <Figures>{resource.waited_this_sprint.waits}</Figures> },
        {
          key: "waited",
          header: "Waited this sprint",
          phone: "beside",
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

/** The details column of a resource's page (docs/design/navigation-draft/14): how many may hold it, who does, who made it. */
export function ResourceDetails({ resource, projectNames = null }) {
  return (
    <DetailsGroup label="Details">
      <DetailsList
        rows={[
          { key: "at-once", term: "At once", value: <AtOnce resource={resource} /> },
          {
            key: "held",
            term: "Held by",
            value: <WhoList entries={resource.held_by} since="acquired_at" empty={freeWords(resource)} projectNames={projectNames} />,
          },
          {
            key: "waiting",
            term: "Waiting",
            value: <WhoList entries={resource.waiting} since="asked_at" empty="Nobody" projectNames={projectNames} />,
          },
          resource.waited_this_sprint && resource.decided_by === DECIDERS.foreman
            ? { key: "waited", term: "Waited this sprint", value: waited(resource) ?? <span className="quiet">No waits</span> }
            : null,
          projectNames ? { key: "used-by", term: "Used by", value: usedByWords(resource, projectNames) } : null,
          ...originRows(resource, projectNames),
        ]}
      />
    </DetailsGroup>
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
    <>
      {about ? `${/[.!?]$/.test(about) ? about : `${about}.`} ` : ""}
      {where}; {who}.
    </>
  );
}

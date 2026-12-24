import React, { useState } from "react";

import { getSession } from "../../api/access";
import { ABOUT } from "../../api/notes";
import { listProjectResources, PLACES } from "../../api/resources";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Tabs } from "../../ui/Tabs";
import { Notes } from "../shared/Notes";
import { isNamed, resourceTitle } from "../shared/resourceWords";
import { OrderTable, ResourceFacts, ResourceOrigin, ResourceSub, ResourceTable, Unconfirmed, WaitsTable } from "../shared/ResourceTable";

import "../../styles/resources.css";

const FILTERS = [
  { key: "all", label: "All" },
  { key: PLACES.project, label: "Project" },
  { key: PLACES.server, label: "Server" },
  { key: PLACES.worker, label: "Workers" },
];

const EMPTY = {
  [PLACES.project]: "The project has no resources of its own.",
  [PLACES.server]: (
    <>
      The project uses none of the server’s resources yet. One is here once it is recorded at the server’s terminal and
      the project names it, with <Mono>foreman resource use</Mono>.
    </>
  ),
  [PLACES.worker]: (
    <>
      No worker that may serve the project offers a resource yet. One is here once it is added at the server’s terminal
      with <Mono>foreman worker change --resource</Mono>.
    </>
  ),
};

function useProjectResources(projectId) {
  return useResource(["project-resources", projectId], (client, options) => listProjectResources(client, projectId, options));
}

/**
 * The project's Resources (docs/design/navigation-draft/06): its own, and the
 * server's and the workers' its steps may hold, so that what a project waits
 * for is read in one place. Read only (ADR-0017).
 */
export function ProjectResources({ projectId }) {
  const [filter, setFilter] = useState("all");
  const resources = useProjectResources(projectId);
  const placeholder = useDelayedFlag(resources.loading && !resources.data);
  const shown = (resources.data ?? []).filter((resource) => filter === "all" || resource.place === filter);
  const onWaits = useRoute().query.get("tab") === "waits";
  const href = (resource) => paths.projectResource(projectId, resource);
  const filters = (
    <div className="filter-group" role="group" aria-label="Where">
      {FILTERS.map((entry) => (
        <Button
          key={entry.key}
          variant="quiet"
          inRow
          className="filter-group__option"
          aria-pressed={entry.key === filter}
          onClick={() => setFilter(entry.key)}
        >
          {entry.label}
        </Button>
      ))}
    </div>
  );

  return (
    <div className="project-page">
      <div className="page-head">
        <h1 className="page-title">Resources</h1>
        <p className="page-sub">
          What the project’s steps use that is not unlimited, who decides its use, who holds it now and who waits for it.
        </p>
      </div>
      <Tabs
        label="Resources"
        controls={filters}
        items={[
          { href: paths.projectResources(projectId), label: "Now", current: !onWaits },
          { href: paths.projectResourceWaits(projectId), label: "Waits", current: onWaits },
        ]}
      />
      {resources.error ? (
        <p className="notice notice--error" role="alert">
          {resources.error}
        </p>
      ) : null}
      {onWaits ? (
        resources.data && <Waits resources={resources.data} shown={shown} href={href} />
      ) : (
        <Now resources={resources.data} shown={shown} filter={filter} placeholder={placeholder} href={href} />
      )}
    </div>
  );
}

/** The tab Now: each resource with who holds it and who waits. */
function Now({ resources, shown, filter, placeholder, href }) {
  const unconfirmed = (resources ?? []).filter((resource) => resource.waits_confirmation).length;
  // The merge is every project's; until something else is recorded, the page says how that comes.
  const onlyMerge = resources?.every((resource) => resource.built_in);
  return (
    <>
      {unconfirmed ? (
        <p className="notice" role="status">
          {unconfirmed === 1 ? "1 resource an agent reported waits" : `${unconfirmed} resources agents reported wait`} for an owner
          to confirm, correct or remove the record at the terminal. Open its row to see how. No task waits for this.
        </p>
      ) : null}
      {shown.length || placeholder ? (
        <ResourceTable
          caption="Resources"
          resources={shown}
          placeholder={placeholder}
          href={href}
        />
      ) : null}
      {resources && !shown.length ? <p className="empty">{EMPTY[filter] ?? "No resources yet."}</p> : null}
      {onlyMerge ? (
        <p className="empty">
          Nothing else is recorded yet: a device, a test environment or a licence that tasks share would be here, once it
          is added at the server’s terminal with <Mono>foreman resource add</Mono> and a workflow step names it in what it needs.
        </p>
      ) : null}
      {shown.length ? (
        <p className="quiet resources__note">
          A hold is given back when its step ends, however it ends. A waiting task keeps its place in the order.
          Waits shows how long each resource kept steps waiting, so you can see which one bounds the project.
        </p>
      ) : null}
    </>
  );
}

/** The tab Waits: which resource bounds the project, by the time its steps waited in the active sprint. */
function Waits({ resources, shown, href }) {
  // The API says it of every resource, or of none while no sprint is active.
  if (!resources.some((resource) => resource.waited_this_sprint)) {
    return <p className="empty">No sprint is active. While one is, this shows how long each resource kept its steps waiting.</p>;
  }
  if (!shown.some((resource) => resource.waited_this_sprint?.waits)) {
    const all = shown.length === resources.length;
    return <p className="empty">No step has waited for {all ? "a resource" : "one of these"} this sprint.</p>;
  }
  return (
    <>
      <WaitsTable resources={shown} href={href} />
      <p className="quiet resources__note">
        How long this project’s steps waited since the sprint started, the longest first. A step that waits for two
        resources at once counts for both.
      </p>
    </>
  );
}

/**
 * One resource, as the project uses it, with the project's notes about it
 * (docs/design/navigation-draft/14). A worker's is named with its worker
 * (`?worker=`): two workers may each have one of the same name.
 */
export function ProjectResource({ projectId, name }) {
  const { query } = useRoute();
  const worker = query.get("worker");
  const resources = useProjectResources(projectId);
  const workspace = useResource(["workspace"], getWorkspace);
  const session = useResource(["session"], getSession);
  const project = workspace.data?.projects.find((entry) => entry.id === projectId) ?? null;
  const named = (resources.data ?? []).filter((entry) => entry.name === name);
  const resource = worker ? named.find((entry) => entry.worker_name === worker) : named.find((entry) => entry.place !== PLACES.worker);

  if (resources.error && !resources.data) {
    return (
      <p className="notice notice--error" role="alert">
        {resources.error}
      </p>
    );
  }
  if (!resources.data) return null;
  if (!resource) {
    return (
      <div className="project-page">
        <h1 className="page-title">There is no resource {name} here</h1>
        <p className="empty">
          It may have been removed, or the project does not use it.{" "}
          <Link className="row-link" href={paths.projectResources(projectId)}>
            Go to the project’s resources
          </Link>
        </p>
      </div>
    );
  }
  const title = resourceTitle(resource);
  // A note is written about a resource the project names: a worker's, or a
  // cap on a backend's steps, the API does not take from a person.
  const writable = resource.place !== PLACES.worker && !resource.caps_backend;
  return (
    <div className="project-page">
      <div className="page-head">
        <div className="resources__title">
          <h1 className="page-title">{title}</h1>
          <Unconfirmed resource={resource} />
        </div>
        <ResourceSub resource={resource} projectName={project?.name} />
        <ResourceFacts resource={resource} />
        <ResourceOrigin resource={resource} />
      </div>
      {resource.held_by.length + resource.waiting.length ? (
        <section className="page-section" aria-labelledby="order-title">
          <SectionHeading id="order-title" title="Holds and waits" />
          <OrderTable resource={resource} />
        </section>
      ) : null}
      <Notes
        about={{ kind: ABOUT.resource, id: resource.id }}
        title="Notes about this resource"
        note="given to every step that holds it, where the project has notes on"
        empty={`No notes yet. An agent leaves one when whoever holds ${isNamed(resource) ? title : "it"} next should know something${writable ? ", or you write one" : ""}.`}
        projects={[{ id: projectId, name: project?.name ?? projectId }]}
        projectNames={{ [projectId]: project?.name ?? projectId }}
        writeAbout={writable ? `resource:${resource.name}` : null}
        mayKeepForAll={Boolean(session.data?.is_administrator) && resource.place === PLACES.server}
      />
    </div>
  );
}

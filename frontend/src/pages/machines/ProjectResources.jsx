import React from "react";

import { getSession } from "../../api/access";
import { ABOUT } from "../../api/notes";
import { listProjectResources, PLACES } from "../../api/resources";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { PageHead } from "../../ui/PageHead";
import { WithDetails } from "../../ui/WithDetails";
import { Notes } from "../shared/Notes";
import { resourceTitle } from "../shared/resourceWords";
import { OrderTable, ResourceDetails, ResourceTable, Unconfirmed, WaitsTable } from "../shared/ResourceTable";

import "../../styles/resources.css";

const FILTERS = [
  { key: "all", label: "All" },
  { key: PLACES.project, label: "Project" },
  { key: PLACES.server, label: "Server" },
  { key: PLACES.worker, label: "Workers" },
];

const EMPTY = {
  [PLACES.project]: "The project has no resources of its own.",
  [PLACES.server]: "The project uses none of the server’s resources.",
  [PLACES.worker]: "No worker that may serve the project offers a resource.",
};

function useProjectResources(projectId) {
  return useResource(["project-resources", projectId], (client, options) => listProjectResources(client, projectId, options));
}

/** Which of a project's resources are listed, by where they are: `[filter, setFilter]` is the page's. */
export function PlaceFilter({ filter, onChange }) {
  return (
    <div className="filter-group" role="group" aria-label="Where">
      {FILTERS.map((entry) => (
        <Button
          key={entry.key}
          variant="ghost"
          small
          className="filter-group__option"
          aria-pressed={entry.key === filter}
          onClick={() => onChange(entry.key)}
        >
          {entry.label}
        </Button>
      ))}
    </div>
  );
}

/**
 * The workspace's Resources narrowed to one project: its own, and the server's
 * and the workers' its steps may hold, so that what it waits for is read in
 * one place. Read only (ADR-0017). `waits` shows how long each kept its steps
 * waiting instead of who holds it now.
 */
export function ProjectResources({ projectId, filter, waits }) {
  const resources = useProjectResources(projectId);
  const placeholder = useDelayedFlag(resources.loading && !resources.data);
  const shown = (resources.data ?? []).filter((resource) => filter === "all" || resource.place === filter);
  const href = (resource) => paths.projectResource(projectId, resource);
  if (resources.error && !resources.data) {
    return (
      <p className="notice notice--error" role="alert">
        {resources.error}
      </p>
    );
  }
  return (
    <Section>
      {waits ? (
        resources.data && <Waits resources={resources.data} shown={shown} href={href} />
      ) : (
        <Now resources={resources.data} shown={shown} filter={filter} placeholder={placeholder} href={href} />
      )}
    </Section>
  );
}

/** The tab Resources: each resource with who holds it and who waits. */
function Now({ resources, shown, filter, placeholder, href }) {
  const unconfirmed = (resources ?? []).filter((resource) => resource.waits_confirmation).length;
  return (
    <>
      {unconfirmed ? (
        <p className="notice" role="status">
          {unconfirmed === 1 ? "1 resource an agent reported waits" : `${unconfirmed} resources agents reported wait`} for an owner
          to confirm.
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
    </>
  );
}

/** The tab Waits: which resource bounds the project, by the time its steps waited in the active sprint. */
function Waits({ resources, shown, href }) {
  // The API says it of every resource, or of none while no sprint is active.
  if (!resources.some((resource) => resource.waited_this_sprint)) {
    return <p className="empty">No sprint is active.</p>;
  }
  if (!shown.some((resource) => resource.waited_this_sprint?.waits)) {
    const all = shown.length === resources.length;
    return <p className="empty">No step has waited for {all ? "a resource" : "one of these"} this sprint.</p>;
  }
  return <WaitsTable resources={shown} href={href} />;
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
      <Page>
        <p className="notice notice--error" role="alert">
          {resources.error}
        </p>
      </Page>
    );
  }
  if (!resources.data) return null;
  if (!resource) {
    return (
      <Page>
        <PageHead title={`There is no resource ${name} here`} />
        <p className="notice">
          It may have been removed, or the project does not use it.{" "}
          <Link className="row-link" href={paths.projectResources(projectId)}>
            Go to the project’s resources
          </Link>
        </p>
      </Page>
    );
  }
  const title = resourceTitle(resource);
  // A note is written about a resource the project names: a worker's, or a
  // cap on a backend's steps, the API does not take from a person.
  const writable = resource.place !== PLACES.worker && !resource.caps_backend;
  return (
    <Page>
      <PageHead title={title} state={resource.waits_confirmation ? <Unconfirmed resource={resource} /> : null} />
      <WithDetails details={<ResourceDetails resource={resource} />}>
        {resource.held_by.length + resource.waiting.length ? (
          <Section id="order-title" title="Holds and waits">
            <OrderTable resource={resource} />
          </Section>
        ) : null}
        <Notes
          about={{ kind: ABOUT.resource, id: resource.id }}
          title="Notes about this resource"
empty="No notes yet."
          projects={[{ id: projectId, name: project?.name ?? projectId }]}
          projectNames={{ [projectId]: project?.name ?? projectId }}
          writeAbout={writable ? `resource:${resource.name}` : null}
          mayKeepForAll={Boolean(session.data?.is_administrator) && resource.place === PLACES.server}
        />
      </WithDetails>
    </Page>
  );
}

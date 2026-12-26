import React from "react";

import { getSession } from "../../api/access";
import { ABOUT } from "../../api/notes";
import { listSharedResources, listWorkerResources, PLACES } from "../../api/resources";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { listWorkers } from "../../api/workers";
import { getWorkspace } from "../../api/workspace";
import { sprintStep } from "../../app/Path";
import { paths } from "../../app/paths";
import { Link, useRoute } from "../../app/router";
import { formatDayTime, humanize } from "../../ui/format";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { Tabs } from "../../ui/Tabs";
import { useFocusKept } from "../../ui/useFocusKept";
import { Notes } from "../shared/Notes";
import { OrderTable, ResourceFacts, ResourceOrigin, ResourceSub, ResourceTable } from "../shared/ResourceTable";
import { isNamed, resourceTitle } from "../shared/resourceWords";
import { whenSet } from "../shared/workWords";
import { seenWords, servesWords, updateWords, WORKER_STATES, workerState } from "./workerWords";

import "../../styles/lists.css";
import "../../styles/resources.css";

const namesOf = (projects) => Object.fromEntries((projects ?? []).map((project) => [project.id, project.name]));

/** What a worker runs: the task or the sprint, the step, whose it is and since when. */
function Step({ step, projectNames }) {
  return (
    <>
      {step.task_id ? (
        <Link className="row-link" href={paths.task(step.task_id)} title={step.task_title}>
          <Figures>{step.task_key || step.task_title}</Figures>
        </Link>
      ) : step.sprint_id ? (
        <Link className="row-link" href={paths.sprint(step.sprint_id)} title={step.sprint_title ?? undefined}>
          {step.sprint_title ? sprintStep(step.sprint_title) : "a sprint"}
        </Link>
      ) : null}
      {step.step ? ` ${humanize(step.step)}` : ""}
      <span className="quiet">
        {" · "}
        {projectNames[step.project_id] ?? step.project_id}
        {step.acquired_at ? ` · since ${whenSet(step.acquired_at)}` : ""}
      </span>
    </>
  );
}

function Doing({ worker, projectNames }) {
  const state = workerState(worker);
  if (state === WORKER_STATES.running) {
    return (
      <Status tone="running">
        Running · <Step step={worker.step} projectNames={projectNames} />
      </Status>
    );
  }
  if (state === WORKER_STATES.notSeen) {
    return (
      <Status tone="attention">
        {worker.last_seen_at ? "Not seen" : "Not seen yet"}
        {worker.step ? (
          <>
            {" · was running "}
            <Step step={worker.step} projectNames={projectNames} />
          </>
        ) : null}
      </Status>
    );
  }
  return <Status>{{ idle: "Idle", not_enrolled: "Not enrolled yet", removed: "Removed" }[state]}</Status>;
}

/** What it has: its labels, then the resources recorded on its machine with their number. */
function Offers({ worker }) {
  const offered = [
    ...worker.labels.map((label) => <span key={`label-${label}`}>{label}</span>),
    ...worker.resources.map((resource) => (
      <React.Fragment key={`resource-${resource.name}`}>
        <Link className="row-link" href={paths.machineResource({ name: resource.name, worker_name: worker.name })}>
          <span>{resource.name}</span>
        </Link>
        {resource.holders ? ` (${resource.holders})` : ""}
      </React.Fragment>
    )),
  ];
  if (!offered.length) return <span className="quiet">Nothing named</span>;
  return (
    <span className="secondary">
      {offered.map((item, index) => (
        <React.Fragment key={item.key}>
          {index ? ", " : null}
          {item}
        </React.Fragment>
      ))}
    </span>
  );
}

function WorkersTab({ workers, projectNames, placeholder }) {
  const root = useFocusKept();
  if (workers?.length === 0) {
    return (
      <p className="empty">
        No workers yet: every step runs on the server itself. A worker is a program on another machine that takes steps
        from this server; it is here once it is added at the server’s terminal with <Mono>foreman worker add</Mono> and
        enrolled on its machine.
      </p>
    );
  }
  const states = (workers ?? []).map((worker) => workerState(worker));
  const count = (state) => states.filter((entry) => entry === state).length;
  return (
    <div className="machines__tab" ref={root} tabIndex={-1} role="group" aria-label="Workers">
      {workers ? (
        <dl className="summary">
          <div className="summary__item">
            <dt>Workers</dt>
            <dd>
              {workers.length} · <span className={count("running") ? "tone-running" : undefined}>{count("running")} on a step</span> · {count("idle")} idle ·{" "}
              <span className={count("not_seen") ? "attention" : undefined}>{count("not_seen")} not seen</span>
              {count("not_enrolled") ? ` · ${count("not_enrolled")} not enrolled yet` : ""}
            </dd>
          </div>
        </dl>
      ) : null}
      <Table
        caption="Workers"
        className="workers"
        stacked
        rows={workers ?? []}
        placeholderRows={placeholder ? 3 : null}
        columns={[
          {
            key: "name",
            header: "Worker",
            render: (worker) => (
              <Link className="row-link" href={paths.worker(worker.name)} data-place={worker.id}>
                <span>{worker.name}</span>
              </Link>
            ),
          },
          { key: "doing", header: "Doing", className: "workers__doing", render: (worker) => <Doing worker={worker} projectNames={projectNames} /> },
          { key: "projects", header: "Projects", render: (worker) => <span className="secondary">{servesWords(worker, projectNames)}</span> },
          { key: "offers", header: "Offers", render: (worker) => <Offers worker={worker} /> },
          {
            key: "seen",
            header: "Seen",
            numeric: true,
            render: (worker) => (
              <span className="secondary" title={formatDayTime(worker.last_seen_at) || undefined}>
                {seenWords(worker)}
              </span>
            ),
          },
        ]}
      />
      <p className="quiet resources__note">
        A worker runs one step at a time. “Offers” is what it has: its labels, and the resources recorded on its machine
        with their number.
      </p>
    </div>
  );
}

function ResourcesTab({ resources, projectNames, placeholder }) {
  if (resources?.length === 0) {
    return (
      <p className="empty">
        No resources of the server or the workers yet. A device, a test environment or a licence that projects share is
        here once it is added at the server’s terminal with <Mono>foreman resource add</Mono>; a project’s own are on its
        Resources page.
      </p>
    );
  }
  return (
    <ResourceTable
      caption="Resources of the server and workers"
      resources={resources}
      placeholder={placeholder}
      projectNames={projectNames}
      href={paths.machineResource}
    />
  );
}

/**
 * The workspace's machines are an administrator's to see. Anyone else has no
 * node for them in the bar; at an address of theirs they are told so, and
 * nothing is asked for.
 */
function AdministratorOnly({ title, children }) {
  const session = useResource(["session"], getSession);
  if (session.data?.is_administrator) return children;
  return (
    <div className="machines">
      <h1 className="page-title">{title}</h1>
      {session.data ? (
        <p className="empty">
          Only an administrator sees the server’s workers and resources. Those a project uses are on its Resources page.
        </p>
      ) : null}
      {session.error ? (
        <p className="notice notice--error" role="alert">
          {session.error}
        </p>
      ) : null}
    </div>
  );
}

const LISTS = "Machines and workers";

/** /dashboard/machines and /dashboard/machines/resources (docs/design/navigation-draft/07). */
export function MachinesPage({ routeName }) {
  return (
    <AdministratorOnly title={LISTS}>
      <Machines tab={routeName} />
    </AdministratorOnly>
  );
}

function Machines({ tab }) {
  const workers = useResource(["workers"], listWorkers);
  const resources = useResource(["shared-resources"], listSharedResources);
  const projectNames = namesOf(useResource(["workspace"], getWorkspace).data?.projects);
  const onResources = tab === "machines-resources";
  const shown = onResources ? resources : workers;
  const placeholder = useDelayedFlag(shown.loading && !shown.data);
  // A removed worker is on record only: its page says so, and no list has it.
  const present = workers.data?.filter((worker) => !worker.revoked_at) ?? null;
  return (
    <div className="machines">
      <div className="page-head">
        <h1 className="page-title">{LISTS}</h1>
        <p className="page-sub">Where steps run: each worker, what it is doing, and what it offers.</p>
      </div>
      <Tabs
        label={LISTS}
        items={[
          { href: paths.machines(), label: "Workers", count: present?.length },
          { href: paths.machinesResources(), label: "Resources of the server and workers", count: resources.data?.length },
        ]}
      />
      {shown.error ? (
        <p className="notice notice--error" role="alert">
          {shown.error}
        </p>
      ) : null}
      {onResources ? (
        <ResourcesTab resources={resources.data} projectNames={projectNames} placeholder={placeholder} />
      ) : (
        <WorkersTab workers={present} projectNames={projectNames} placeholder={placeholder} />
      )}
    </div>
  );
}

function Missing({ what, back, href, error, loaded }) {
  if (error && !loaded) {
    return (
      <p className="notice notice--error" role="alert">
        {error}
      </p>
    );
  }
  if (!loaded) return null;
  return (
    <div className="machines">
      <h1 className="page-title">There is no {what}</h1>
      <p className="empty">
        It may have been removed, or the address is wrong.{" "}
        <Link className="row-link" href={href}>
          {back}
        </Link>
      </p>
    </div>
  );
}

/** /dashboard/machines/workers/{name}: one worker (docs/design/navigation-draft/13). */
export function WorkerPage({ params }) {
  return (
    <AdministratorOnly title={params.workerName}>
      <OneWorker name={params.workerName} />
    </AdministratorOnly>
  );
}

function OneWorker({ name }) {
  const workers = useResource(["workers"], listWorkers);
  const projects = useResource(["workspace"], getWorkspace).data?.projects ?? [];
  const projectNames = namesOf(projects);
  const worker = workers.data?.find((entry) => entry.name === name) ?? null;
  // Its resources go with it: a removed worker has none to ask for.
  const has = Boolean(worker?.resources.length);
  const resources = useResource(["worker-resources", name], (client, options) => listWorkerResources(client, name, options), {
    enabled: has,
  });
  if (!worker) {
    return <Missing what={`worker ${name}`} back="Go to the workers" href={paths.machines()} error={workers.error} loaded={Boolean(workers.data)} />;
  }
  const served = worker.project_ids.length ? projects.filter((project) => worker.project_ids.includes(project.id)) : projects;
  const update = updateWords(worker);
  return (
    <div className="machines">
      <div className="page-head">
        <h1 className="page-title">{worker.name}</h1>
        <p className="page-sub">
          {worker.revoked_at
            ? `A worker removed ${formatDayTime(worker.revoked_at)}. It takes no more steps, and its resources went with it.`
            : "A worker: a program on a machine of its own that takes steps from this server, one at a time."}
        </p>
        <dl className="summary resource-facts">
          <div className="summary__item">
            <dt>Doing</dt>
            <dd>
              <Doing worker={worker} projectNames={projectNames} />
            </dd>
          </div>
          <div className="summary__item">
            <dt>Offers</dt>
            <dd>
              <Offers worker={worker} />
            </dd>
          </div>
          <div className="summary__item">
            <dt>Projects</dt>
            <dd className="secondary">{servesWords(worker, projectNames)}</dd>
          </div>
          <div className="summary__item">
            <dt>Seen</dt>
            <dd className="secondary" title={formatDayTime(worker.last_seen_at) || undefined}>
              {seenWords(worker)}
            </dd>
          </div>
          {update ? (
            <div className="summary__item">
              <dt>Self-update</dt>
              <dd className="secondary" title={worker.self_update.message || undefined}>
                {update}
              </dd>
            </div>
          ) : null}
        </dl>
      </div>
      <Notes
        about={{ kind: ABOUT.worker, id: worker.id }}
        title="Notes about this machine"
        note="given to the steps that run here, kept first, where the project has notes on"
        empty={`No notes yet. An agent leaves one when whoever works on ${worker.name} next should know something${worker.revoked_at ? "" : ", or you write one"}.`}
        projects={served}
        projectNames={projectNames}
        writeAbout={worker.revoked_at ? null : `worker:${worker.name}`}
        mayKeepForAll
      />
      <section className="page-section" aria-labelledby="its-resources-title">
        <SectionHeading id="its-resources-title" title="Its resources" />
        {resources.error ? (
          <p className="notice notice--error" role="alert">
            {resources.error}
          </p>
        ) : null}
        {has && resources.data ? (
          <ResourceTable caption="Its resources" resources={resources.data} projectNames={projectNames} href={paths.machineResource} />
        ) : null}
        {has ? null : (
          <p className="empty">
            {worker.revoked_at ? "None: they went with the worker." : (
              <>
                None recorded. A screen or a GPU of its machine is here once it is added at the server’s terminal with{" "}
                <Mono>foreman worker change {worker.name} --resource</Mono>.
              </>
            )}
          </p>
        )}
      </section>
    </div>
  );
}

/** /dashboard/machines/resources/{name}: one of the server's, or with `?worker=` a worker's (14). */
export function MachineResourcePage({ params }) {
  return (
    <AdministratorOnly title={params.resourceName}>
      <OneResource name={params.resourceName} />
    </AdministratorOnly>
  );
}

function OneResource({ name }) {
  const { query } = useRoute();
  const worker = query.get("worker");
  const resources = useResource(["shared-resources"], listSharedResources);
  const projects = useResource(["workspace"], getWorkspace).data?.projects ?? [];
  const projectNames = namesOf(projects);
  const resource =
    resources.data?.find((entry) => entry.name === name && (worker ? entry.worker_name === worker : entry.place === PLACES.server)) ?? null;
  if (!resource) {
    return (
      <Missing
        what={worker ? `resource ${name} at ${worker}` : `resource ${name} at the server`}
        back="Go to the resources"
        href={paths.machinesResources()}
        error={resources.error}
        loaded={Boolean(resources.data)}
      />
    );
  }
  // Notes about it are of the projects that use it; the API takes one from a person for a resource the project names.
  const using = resource.used_by_projects ? projects.filter((project) => resource.used_by_projects.includes(project.id)) : projects;
  const writable = resource.place === PLACES.server && !resource.caps_backend && using.length > 0;
  const title = resourceTitle(resource);
  return (
    <div className="machines">
      <div className="page-head">
        <h1 className="page-title">{title}</h1>
        <ResourceSub resource={resource} />
        <ResourceFacts resource={resource} projectNames={projectNames} />
        <ResourceOrigin resource={resource} projectNames={projectNames} />
      </div>
      {resource.held_by.length + resource.waiting.length ? (
        <section className="page-section" aria-labelledby="order-title">
          <SectionHeading id="order-title" title="Holds and waits" />
          <OrderTable resource={resource} projectNames={projectNames} />
        </section>
      ) : null}
      <Notes
        about={{ kind: ABOUT.resource, id: resource.id }}
        title="Notes about this resource"
        note="given to every step that holds it, where the project has notes on"
        empty={`No notes yet. An agent leaves one when whoever holds ${isNamed(resource) ? title : "it"} next should know something${writable ? ", or you write one" : ""}.`}
        projects={using}
        projectNames={projectNames}
        writeAbout={writable ? `resource:${resource.name}` : null}
        mayKeepForAll
      />
    </div>
  );
}

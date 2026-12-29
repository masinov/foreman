import React, { useEffect, useId, useState } from "react";

import { getSession } from "../../api/access";
import { ABOUT } from "../../api/notes";
import { listSharedResources, listWorkerResources, PLACES } from "../../api/resources";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { listWorkers } from "../../api/workers";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link, useNavigate, useRoute } from "../../app/router";
import { formatDayTime, humanize, plural, upperFirst } from "../../ui/format";
import { ControlLine } from "../../ui/ControlLine";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Select } from "../../ui/Select";
import { Status } from "../../ui/Status";
import { NEAR, Table } from "../../ui/Table";
import { Tabs } from "../../ui/Tabs";
import { Facts } from "../../ui/Facts";
import { PageHead } from "../../ui/PageHead";
import { DetailsGroup, DetailsList, WithDetails } from "../../ui/WithDetails";
import { useFocusKept } from "../../ui/useFocusKept";
import { Notes } from "../shared/Notes";
import { OrderTable, ResourceDetails, ResourceTable } from "../shared/ResourceTable";
import { resourceTitle } from "../shared/resourceWords";
import { sprintStep } from "../shared/words";
import { whenSet } from "../shared/workWords";
import { CouldNotShow } from "../status/CouldNotShow";
import { NothingHere } from "../status/NothingHere";
import { NoProjectPage } from "../status/NoProjectPage";
import { EVERYWHERE, PlaceFilter, ProjectResource, ProjectResources } from "./ProjectResources";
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
      {` in ${projectNames[step.project_id] ?? step.project_id}`}
      {step.acquired_at ? `, since ${whenSet(step.acquired_at)}` : ""}
    </>
  );
}

function Doing({ worker, projectNames }) {
  const state = workerState(worker);
  if (state === WORKER_STATES.running) {
    return (
      <span className="secondary">
        <Status tone="running">Running</Status> <Step step={worker.step} projectNames={projectNames} />
      </span>
    );
  }
  if (state === WORKER_STATES.notSeen) {
    return (
      <span className="secondary">
        {worker.last_seen_at ? <Status tone="failed">Not seen</Status> : <Status tone="attention">Not seen yet</Status>}
        {worker.step ? (
          <>
            , was running <Step step={worker.step} projectNames={projectNames} />
          </>
        ) : null}
      </span>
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

/** The workers' list; `choice` is what narrows it to a project, and how many do what is at that row's right. */
function WorkersTab({ workers, projectNames, placeholder, choice }) {
  const root = useFocusKept();
  const states = (workers ?? []).map((worker) => workerState(worker));
  const count = (state) => states.filter((entry) => entry === state).length;
  return (
    <Section label="Workers" className="machines-tab" ref={root} tabIndex={-1}>
      <ControlLine
        label="Filter workers"
        actions={
          workers?.length ? (
            <Facts
              items={[
                { key: "workers", value: plural(workers.length, "worker") },
                { key: "running", value: <span className={count("running") ? "tone-running" : undefined}>{count("running")} on a step</span> },
                { key: "idle", value: `${count("idle")} idle` },
                { key: "not-seen", value: <span className={count("not_seen") ? "tone-failed" : undefined}>{count("not_seen")} not seen</span> },
                count("not_enrolled") ? { key: "not-enrolled", value: `${count("not_enrolled")} not enrolled yet` } : null,
              ]}
            />
          ) : null
        }
      >
        {choice}
      </ControlLine>
      {workers?.length === 0 ? (
        <p className="empty">
          No workers yet: add one at the server’s terminal with <Mono>foreman worker add</Mono>.
        </p>
      ) : (
        <Table
          caption="Workers"
          className="workers"
          rows={workers ?? []}
          placeholderRows={placeholder ? 3 : null}
          columns={[
            {
              key: "name",
              header: "Worker",
              track: NEAR,
              render: (worker) => (
                <Link className="row-link" href={paths.worker(worker.name)} data-place={worker.id}>
                  {worker.name}
                </Link>
              ),
            },
            { key: "doing", header: "Doing", render: (worker) => <Doing worker={worker} projectNames={projectNames} /> },
            { key: "projects", header: "Projects", phone: "opened", className: "secondary", render: (worker) => servesWords(worker, projectNames) },
            { key: "offers", header: "Offers", phone: "opened", render: (worker) => <Offers worker={worker} /> },
            {
              key: "seen",
              header: "Seen",
              phone: "labelled",
              numeric: true,
              render: (worker) => (
                <span className="secondary" title={formatDayTime(worker.last_seen_at) || undefined}>
                  {seenWords(worker)}
                </span>
              ),
            },
          ]}
        />
      )}
    </Section>
  );
}

function SharedResources({ resources, projectNames, placeholder }) {
  return resources?.length === 0 ? (
    <p className="empty">
      No shared resources yet: add one at the server’s terminal with <Mono>foreman resource add</Mono>.
    </p>
  ) : (
    <ResourceTable
      caption="Shared resources"
      resources={resources}
      placeholder={placeholder}
      projectNames={projectNames}
      href={paths.machineResource}
    />
  );
}

const ADMINISTRATORS = "Only an administrator sees the server’s workers and shared resources.";

/**
 * A worker's page and a shared resource's are an administrator's to see. At an
 * address of theirs anyone else is told so, and nothing is asked for.
 */
function AdministratorOnly({ title, children }) {
  const session = useResource(["session"], getSession);
  if (session.data?.is_administrator) return children;
  return (
    <Page>
      <PageHead title={title} />
      {session.data ? (
        <Section label={title}>
          <p className="empty">
            {ADMINISTRATORS}{" "}
            <Link className="row-link" href={paths.machinesResources()}>
              Those a project uses
            </Link>
          </p>
        </Section>
      ) : null}
      {session.error ? (
        <p className="notice notice--error" role="alert">
          {session.error}
        </p>
      ) : null}
    </Page>
  );
}

const LISTS = "Resources";

/** Which project the page is narrowed to, as its address says. An administrator may leave it open. */
function ProjectChoice({ projects, projectId, mayLeaveOpen, hrefOf }) {
  const id = useId();
  const navigate = useNavigate();
  return (
    <>
      <label className="visually-hidden" htmlFor={id}>
        Project
      </label>
      <Select id={id} fitted value={projectId ?? ""} onChange={(event) => navigate(hrefOf(event.target.value || null), { keepPlace: true })}>
        {mayLeaveOpen || !projectId ? <option value="">{mayLeaveOpen ? "Every project" : "Choose a project"}</option> : null}
        {projects.map((project) => (
          <option key={project.id} value={project.id}>
            {project.name}
          </option>
        ))}
      </Select>
    </>
  );
}

/**
 * /dashboard/machines and /dashboard/machines/resources: the workspace's
 * Resources, as Machines and workers was until compute is built (12-resources).
 * With `?project=` they are narrowed to that project: the workers that may
 * serve it, everything its steps may hold, and how long they waited for each
 * (`?tab=waits`). The workers and the shared resources are an administrator's
 * to see; anyone else sees those of a project of theirs.
 */
export function MachinesPage({ routeName }) {
  const { query } = useRoute();
  const projectId = query.get("project");
  const session = useResource(["session"], getSession);
  const workspace = useResource(["workspace"], getWorkspace);
  const [where, setWhere] = useState(EVERYWHERE);
  const administrator = Boolean(session.data?.is_administrator);
  const projects = workspace.data?.projects ?? [];
  const projectNames = namesOf(projects);
  const workers = useResource(["workers"], listWorkers, { enabled: administrator });
  const shared = useResource(["shared-resources"], listSharedResources, { enabled: administrator && !projectId });

  const onWorkers = routeName === "machines" && administrator;
  const onWaits = !onWorkers && Boolean(projectId) && query.get("tab") === "waits";
  const read = onWorkers ? workers : shared;
  const placeholder = useDelayedFlag(read.loading && !read.data);
  if (projectId && workspace.data && !projectNames[projectId]) return <NoProjectPage projectId={projectId} />;

  // A removed worker is on record only: its page says so, and no list has it.
  const present =
    workers.data?.filter((worker) => !worker.revoked_at && (!projectId || !worker.project_ids.length || worker.project_ids.includes(projectId))) ??
    null;
  let hrefOf = (project) => paths.machinesResources({ project, tab: onWaits && project ? "waits" : null });
  if (onWorkers) hrefOf = paths.machines;
  const choice = <ProjectChoice projects={projects} projectId={projectId} mayLeaveOpen={administrator} hrefOf={hrefOf} />;
  // The resources are one block whatever project is chosen, so the choice stays where it is, with the focus.
  let content = null;
  let label = LISTS;
  if (onWorkers) content = <WorkersTab workers={present} projectNames={projectNames} placeholder={placeholder} choice={choice} />;
  else if (session.data) {
    let list = <p className="empty">{ADMINISTRATORS}</p>;
    if (projectId) {
      label = onWaits ? "Waits" : LISTS;
      list = <ProjectResources projectId={projectId} filter={where} waits={onWaits} />;
    } else if (administrator) {
      label = "Shared resources";
      list = <SharedResources resources={shared.data} projectNames={projectNames} placeholder={placeholder} />;
    }
    content = (
      <Section label={label}>
        <ControlLine label="Filter resources">
          {choice}
          {projectId ? <PlaceFilter chosen={where} onChoose={setWhere} /> : null}
        </ControlLine>
        {list}
      </Section>
    );
  }
  const error = session.error || (administrator && (onWorkers || !projectId) ? read.error : null);
  return (
    <Page>
      <PageHead title={LISTS} />
      <Tabs
        label={LISTS}
        items={[
          administrator ? { href: paths.machines(projectId), label: "Workers", count: present?.length, current: onWorkers } : null,
          administrator || projectId
            ? {
                href: paths.machinesResources({ project: projectId }),
                label: projectId ? "Resources" : "Shared resources",
                count: projectId ? undefined : shared.data?.length,
                current: !onWorkers && !onWaits,
              }
            : null,
          projectId ? { href: paths.machinesResources({ project: projectId, tab: "waits" }), label: "Waits", current: onWaits } : null,
        ].filter(Boolean)}
      />
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {content}
    </Page>
  );
}

/** /dashboard/projects/{id}/resources, and one resource of it: where they were. The workspace's Resources, narrowed to the project, take their place. */
export function ProjectResourcesMoved({ params }) {
  const navigate = useNavigate();
  const { query } = useRoute();
  const { projectId, resourceName: name } = params;
  const place = name
    ? paths.projectResource(projectId, { name, worker_name: query.get("worker") })
    : paths.machinesResources({ project: projectId, tab: query.get("tab") });
  useEffect(() => navigate(place, { replace: true }), [navigate, place]);
  return null;
}

function Missing({ what, back, href, error, loaded, onRetry }) {
  if (loaded) return <NothingHere title={`There is no ${what}`} href={href} back={back} />;
  return error ? <CouldNotShow what="This page" error={error} onRetry={onRetry} /> : null;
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
    return <Missing what={`worker ${name}`} back="Go to the workers" href={paths.machines()} error={workers.error} onRetry={workers.reload} loaded={Boolean(workers.data)} />;
  }
  const served = worker.project_ids.length ? projects.filter((project) => worker.project_ids.includes(project.id)) : projects;
  const update = updateWords(worker);
  return (
    <Page>
      <PageHead title={worker.name} />
      {worker.revoked_at ? (
        <p className="notice">Removed {formatDayTime(worker.revoked_at)}.</p>
      ) : null}
      <WithDetails
        details={
          <DetailsGroup title="Worker">
            <DetailsList
              rows={[
                { key: "doing", term: "Doing", value: <Doing worker={worker} projectNames={projectNames} /> },
                { key: "offers", term: "Offers", value: <Offers worker={worker} /> },
                { key: "projects", term: "Projects", value: servesWords(worker, projectNames) },
                {
                  key: "seen",
                  term: "Seen",
                  value: <span title={formatDayTime(worker.last_seen_at) || undefined}>{upperFirst(seenWords(worker))}</span>,
                },
                update
                  ? { key: "update", term: "Self-update", value: <span title={worker.self_update.message || undefined}>{upperFirst(update)}</span> }
                  : null,
              ]}
            />
          </DetailsGroup>
        }
      >
        <Notes
          about={{ kind: ABOUT.worker, id: worker.id }}
          title="Notes about this machine"
          empty="No notes yet."
          projects={served}
          projectNames={projectNames}
          writeAbout={worker.revoked_at ? null : `worker:${worker.name}`}
          mayKeepForAll
        />
        <Section id="its-resources-title" title="Its resources">
          {resources.error ? (
            <p className="notice notice--error" role="alert">
              {resources.error}
            </p>
          ) : null}
          {has && resources.data ? (
            <ResourceTable placed={false} caption="Its resources" resources={resources.data} projectNames={projectNames} href={paths.machineResource} />
          ) : null}
          {has ? null : (
            <p className="empty">
              {worker.revoked_at ? (
                "None: they went with the worker."
              ) : (
                <>
                  None yet: add one at the server’s terminal with <Mono>foreman worker change {worker.name} --resource</Mono>.
                </>
              )}
            </p>
          )}
        </Section>
      </WithDetails>
    </Page>
  );
}

/**
 * /dashboard/machines/resources/{name}: one of the server's, or with `?worker=`
 * a worker's (14). With `?project=` it is one a project uses, as whoever works
 * in the project sees it.
 */
export function MachineResourcePage({ params }) {
  const projectId = useRoute().query.get("project");
  if (projectId) return <ProjectResource projectId={projectId} name={params.resourceName} />;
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
        onRetry={resources.reload}
        loaded={Boolean(resources.data)}
      />
    );
  }
  // Notes about it are of the projects that use it; the API takes one from a person for a resource the project names.
  const using = resource.used_by_projects ? projects.filter((project) => resource.used_by_projects.includes(project.id)) : projects;
  const writable = resource.place === PLACES.server && !resource.caps_backend && using.length > 0;
  const title = resourceTitle(resource);
  return (
    <Page>
      <PageHead title={title} />
      <WithDetails details={<ResourceDetails resource={resource} projectNames={projectNames} />}>
        {resource.held_by.length + resource.waiting.length ? (
          <Section id="order-title" title="Holds and waits">
            <OrderTable resource={resource} projectNames={projectNames} />
          </Section>
        ) : null}
        <Notes
          about={{ kind: ABOUT.resource, id: resource.id }}
          title="Notes about this resource"
          empty="No notes yet."
          projects={using}
          projectNames={projectNames}
          writeAbout={writable ? `resource:${resource.name}` : null}
          mayKeepForAll
        />
      </WithDetails>
    </Page>
  );
}

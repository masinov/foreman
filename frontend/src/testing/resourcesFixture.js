// API answers for resources, workers and notes, shaped like
// foreman/services/resources.py, workers.py and notes.py.
import { projectRoutes } from "./projectFixture";

export const PROJECT_RESOURCES_URL = "GET /api/v1/projects/foreman/resources";
export const RESOURCE_NOTES_URL = "GET /api/v1/projects/foreman/notes?about=resource";
export const WORKER_NOTES_URL = (projectId) => `GET /api/v1/projects/${projectId}/notes?about=worker`;

/** Now, less some minutes, as the API writes a time. */
export const minutesAgo = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString();

const NOBODY = {
  project_id: null, task_id: null, task_key: null, task_title: null, instance_id: null, sprint_id: null,
  sprint_title: null, step: null, holder_id: null, run_id: null, kind: null,
}; // prettier-ignore

/** A task that holds a resource (`acquired_at`) or waits for one (`asked_at`). */
export function by(key, fields = {}) {
  return {
    ...NOBODY,
    project_id: "foreman",
    task_id: `t-${key}`,
    task_key: key,
    task_title: `Title of ${key}`,
    step: "test",
    kind: "step",
    another_project: false,
    acquired_at: minutesAgo(5),
    asked_at: minutesAgo(3),
    ...fields,
  };
}

/** The same of another project, which the API does not name to this one's people. */
export const ANOTHER = { ...NOBODY, another_project: true, acquired_at: minutesAgo(9), asked_at: minutesAgo(9) };

/** The task that made a resource, as the API names it to the task's own project. */
export function madeByTask(key, fields = {}) {
  return {
    kind: "task", task_id: `t-${key}`, task_key: key, task_title: `Title of ${key}`, project_id: "foreman",
    task_exists: true, another_project: false, words: `task ${key}`, ...fields,
  }; // prettier-ignore
}

export const NOT_KNOWN = madeByTask(null, {
  kind: "unknown", task_id: null, task_title: null, project_id: null, task_exists: false, words: "not known",
}); // prettier-ignore

export function resource(name, fields = {}) {
  return {
    id: `resource-${name}`,
    name,
    place: "server",
    project_id: null,
    worker_id: null,
    worker_name: null,
    decided_by: "foreman",
    holders: 1,
    manager: null,
    description: "",
    location: "",
    made_by: NOT_KNOWN,
    remove_how: null,
    remove_how_words: "not recorded",
    reported_by: null,
    waits_confirmation: false,
    confirmed_by: null,
    confirmed_at: null,
    held_by: [],
    waiting: [],
    built_in: false,
    caps_backend: null,
    waited_this_sprint: { seconds: 0, waits: 0 },
    ...fields,
  };
}

export const MERGE = resource("merge", { place: "project", project_id: "foreman", built_in: true, waited_this_sprint: { seconds: 480, waits: 3 } });
export const STAGING = resource("staging", {
  description: "The staging environment",
  held_by: [by("FOR-13")],
  waiting: [ANOTHER, by("FOR-14", { step: "review" })],
  waited_this_sprint: { seconds: 2520.4, waits: 6 },
});
export const CLUSTER = resource("cluster", { decided_by: "manager", manager: "slurm at hpc-1", holders: null });
export const CAP = resource("steps.claude_code", { caps_backend: "claude_code", holders: 4, held_by: [ANOTHER] });
export const GPU = resource("gpu", { id: "resource-gpu-box", place: "worker", worker_id: "w-box", worker_name: "box", holders: 2 });

export function projectResources(fields = {}) {
  return { project_id: "foreman", resources: [MERGE], uses: [CLUSTER, STAGING], of_workers: [GPU], caps: [CAP], ...fields };
}

export function note(key, fields = {}) {
  return {
    id: `note-${key}`,
    project_id: "foreman",
    note_key: key,
    text: `Text of ${key}`,
    about: { kind: "resource", id: STAGING.id, name: "staging" },
    written_by: { kind: "agent", run_id: "r", role_id: "developer", task_key: "FOR-13", task_id: "t-FOR-13", person: null, words: "" },
    state: "reported",
    finding: null,
    ends_at: null,
    kept_by: null,
    kept_for: [],
    kept_for_all: false,
    reported_wrong: null,
    given_to: { count: 0, last: null },
    created_at: minutesAgo(60),
    ...fields,
  };
}

export function worker(name, fields = {}) {
  return {
    id: `w-${name}`,
    name,
    labels: [],
    project_ids: [],
    enrolled: true,
    created_at: minutesAgo(9000),
    enrolled_at: minutesAgo(8990),
    last_seen_at: minutesAgo(0),
    revoked_at: null,
    self_update: null,
    step: null,
    resources: [],
    ...fields,
  };
}

export const WORKERS = [
  worker("box", {
    labels: ["windows"],
    project_ids: ["foreman"],
    resources: [{ name: "gpu", decided_by: "foreman", holders: 2 }],
    step: {
      id: "step-1", project_id: "foreman", task_id: "t-FOR-13", instance_id: null, sprint_id: null, sprint_title: null,
      step: "develop", task_key: "FOR-13", task_title: "Title of FOR-13", backend: "codex", acquired_at: minutesAgo(12),
    }, // prettier-ignore
  }),
  worker("idler", { last_seen_at: minutesAgo(2) }),
  worker("lost", { last_seen_at: minutesAgo(30) }),
  worker("new", { enrolled: false, enrolled_at: null, last_seen_at: null }),
  worker("old", { revoked_at: minutesAgo(600) }),
];

export function resourceRoutes({ resources = projectResources(), notes = [], shared, workers = WORKERS } = {}) {
  // The server's own listing is of no one project, so it has no project's waits.
  const ofNoProject = (entry) => ({ ...entry, waited_this_sprint: undefined });
  const registry = (shared ?? [MERGE, CLUSTER, { ...STAGING, used_by_projects: ["foreman", "other"] }, CAP, GPU]).map(ofNoProject);
  return {
    ...projectRoutes(),
    [PROJECT_RESOURCES_URL]: resources,
    [RESOURCE_NOTES_URL]: { project_id: "foreman", notes },
    "GET /api/v1/projects/other/notes?about=resource": { project_id: "other", notes: [] },
    [WORKER_NOTES_URL("foreman")]: { project_id: "foreman", notes: [] },
    [WORKER_NOTES_URL("other")]: { project_id: "other", notes: [] },
    "GET /api/v1/workers": { workers },
    "GET /api/v1/resources": { resources: registry },
    "GET /api/v1/resources?worker=box": { resources: [ofNoProject(GPU)] },
  };
}

// API answers shaped like foreman/dashboard_overview.py and
// foreman/dashboard_service.py, for page tests.

// Dates in this year, so they print without a year whenever the tests run.
export const YEAR = new Date().getFullYear();
export const on = (monthDay) => `${YEAR}-${monthDay}T12:00:00Z`;

export function counts(overrides = {}) {
  return { triage: 0, todo: 0, in_progress: 0, blocked: 0, done: 0, cancelled: 0, ...overrides };
}

export function engine(state = "not_running", task = null) {
  return {
    state,
    task_id: task?.id ?? null,
    task_key: task?.task_key ?? null,
    task_title: task?.title ?? null,
    step: task?.step ?? null,
  };
}

/** A sprint's work, as the status line reports it (ADR-0043). */
export function work(state = "not_started", fields = {}) {
  return { state, paused: 0, unfinished: 0, step_running: false, no_worker: false, ...fields };
}

export function milestone(kind, fields = {}) {
  return {
    kind,
    at: on("11-11"),
    project_id: "foreman",
    project_name: "Foreman",
    sprint_id: null,
    sprint_title: null,
    actor: null,
    merged_count: null,
    detail: null,
    ...fields,
  };
}

export const MERGE_ITEM = {
  kind: "approve_merge",
  project_id: "foreman",
  project_name: "Foreman",
  sprint_id: "sprint-56",
  sprint_title: "Sprint 56: engine truthfulness",
  task_id: "task-merge",
  task_key: "FOR-14",
  task_title: "Make the test step report what happened",
  since: on("11-11"),
  evidence: {
    tests_status: "passed",
    tested_sha: "b232eb1aa0c0ffee",
    review_outcome: "approved",
    reviewed_sha: "b232eb1aa0c0ffee",
    head_sha: "b232eb1aa0c0ffee",
    proof_status: null,
  },
};

export const UNBLOCK_ITEM = {
  kind: "unblock",
  project_id: "foreman",
  project_name: "Foreman",
  sprint_id: "sprint-56",
  sprint_title: "Sprint 56: engine truthfulness",
  task_id: "task-stuck",
  task_key: "FOR-15",
  task_title: "Send triage events through the dispatcher",
  since: on("11-10"),
  blocked: { reason: "Tests failed three times", step: "test" },
};

export const ORDER_ITEM = {
  kind: "settle_order",
  project_id: "foreman",
  project_name: "Foreman",
  sprint_id: "sprint-56",
  sprint_title: "Sprint 56: engine truthfulness",
  task_id: null,
  task_key: null,
  task_title: null,
  since: on("11-09"),
  gate: {
    id: "gate-1",
    conflict_description: "Sprint 57 builds on the schema Sprint 56 adds.",
    suggested_reason: "Schema first.",
    suggested_order: [
      { sprint_id: "sprint-56", title: "Sprint 56: engine truthfulness" },
      { sprint_id: "sprint-57", title: "Sprint 57: panels" },
    ],
  },
};

export function needsYouPage(items) {
  return { items, total: items.length, limit: 5, offset: 0 };
}

export function workspacePayload({ withGateTask = true } = {}) {
  const waiting = withGateTask ? 2 : 0;
  return {
    projects: [
      {
        id: "foreman",
        name: "Foreman",
        repo_path: "/srv/foreman",
        default_branch: "main",
        workflow_id: "development",
        your_role: "administrator",
        engine: engine("running", { id: "task-x", task_key: "FOR-13", title: "x", step: "develop" }),
        active_sprint: {
          id: "sprint-56",
          title: "Sprint 56: engine truthfulness",
          task_counts: withGateTask ? counts({ blocked: 2, todo: 1, done: 1 }) : counts({ todo: 1, done: 1 }),
          needs_you: waiting,
          spend_usd: 1.314,
        },
        work: work("working", { task_id: "task-x", task_key: "FOR-13", step: "develop", unfinished: 3, step_running: true }),
        planned_sprints: 0,
        needs_you: waiting,
        backlog: 4,
        latest_milestone: milestone("sprint_started", {
          sprint_id: "sprint-56",
          sprint_title: "Sprint 56: engine truthfulness",
        }),
      },
      {
        id: "other",
        name: "Other project",
        repo_path: "/srv/other",
        default_branch: "trunk",
        workflow_id: "development",
        your_role: "administrator",
        engine: engine("not_running"),
        active_sprint: null,
        work: work("not_started"),
        planned_sprints: 0,
        needs_you: 0,
        backlog: 0,
        latest_milestone: null,
      },
    ],
    block: null,
    can_hold_all: true,
  };
}

export const RECENT = [
  milestone("sprint_started", { sprint_id: "sprint-56", sprint_title: "Sprint 56: engine truthfulness" }),
  milestone("sprint_finished", {
    at: on("11-10"),
    sprint_id: "sprint-55",
    sprint_title: "Sprint 55: baseline and host safety",
  }),
  milestone("engine_paused", { at: on("11-09"), project_id: "other", project_name: "Other project", actor: "ana" }),
];

/** What the server reports for the person signed in. */
export const SESSION = {
  authentication: "account",
  person_id: "person-ada",
  login: "ada",
  name: "Ada Lovelace",
  is_administrator: true,
  can_sign_out: true,
  identity_provider: null,
};

/** The session of someone who is not an administrator. */
export const MEMBER_SESSION = {
  ...SESSION,
  person_id: "person-ana",
  login: "ana",
  name: "Ana Example",
  is_administrator: false,
};

/** The workspace as someone who is `role` ("owner" or "member") in each of its projects sees it. */
export function workspacePayloadAs(role, options) {
  const payload = workspacePayload(options);
  return {
    ...payload,
    can_hold_all: false,
    projects: payload.projects.map((project) => ({ ...project, your_role: role })),
  };
}

export function workspaceRoutes({ withGateTask = true } = {}) {
  const items = withGateTask ? [MERGE_ITEM, UNBLOCK_ITEM] : [];
  return {
    "GET /api/v1/session": SESSION,
    "GET /api/v1/workspace": workspacePayload({ withGateTask }),
    "GET /api/v1/needs-you?limit=5&offset=0": needsYouPage(items),
    "GET /api/v1/milestones?limit=10": { milestones: RECENT, total: RECENT.length, limit: 10, offset: 0 },
  };
}

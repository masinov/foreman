// API answers for project settings, on top of the workspace's.
import { workspaceRoutes } from "./workspaceFixture";

export const SETTINGS_URL = "GET /api/v1/projects/foreman/settings";
export const SAVE_URL = "PATCH /api/v1/projects/foreman/settings";
export const WORKFLOW_URL = "GET /api/v1/projects/foreman/workflow";
export const WORKFLOWS_URL = "GET /api/v1/workflows";
export const DEFINITIONS_URL = "GET /api/v1/projects/foreman/definitions";

export const EFFECTIVE = {
  triage: "human",
  plan_approval: "human",
  merge_approval: "auto",
  sprint_completion: "human",
  policy_rules: {},
  labels: {},
  path_groups: {},
  task_selection_mode: "directed",
  max_autonomous_tasks: 5,
  cost_limit_per_task_usd: 0,
  cost_limit_per_sprint_usd: 12.5,
  time_limit_per_task_ms: 0,
  max_step_visits: 5,
  max_live_worktrees: 4,
  default_model: "",
  meta_agent_model: "claude-opus-5-5",
  test_command: "./venv/bin/python -m unittest",
  chosen_tests_command: "",
  test_timeout_seconds: 1800,
  notification: "attention",
  event_retention_days: null,
  run_retention_days: 30,
  prompt_retention_days: null,
  worktree_root: "",
  worktree_setup_command: "ln -s ../node_modules frontend/node_modules",
  worktree_link_paths: ["venv"],
  context_dir: "",
  review_diff_max_chars: 16000,
  write_checkpoint_notes: false,
  generate_changelog: false,
  generate_copies: false,
  read_ci: true,
  adr_dir: "docs/adr",
};

export const COPIES_URL = "GET /api/v1/projects/foreman/worktrees";
export const PRUNE_URL = "POST /api/v1/projects/foreman/worktrees/prune";

export function copy(slug, fields = {}) {
  return {
    slug,
    path: `/srv/foreman/.foreman/worktrees/${slug}`,
    branch: `feat/${slug.toLowerCase()}`,
    exists: true,
    is_integration: false,
    owned: true,
    task_id: `task-${slug.toLowerCase()}`,
    task_key: slug,
    task_status: "in_progress",
    ...fields,
  };
}

export const COPIES = {
  project_id: "foreman",
  root: "/srv/foreman/.foreman/worktrees",
  max_live_worktrees: 4,
  worktrees: [
    copy("FOR-13"),
    copy("FOR-10", { task_status: "done" }),
    copy("_integration", { is_integration: true, branch: "main", task_id: null, task_key: null, task_status: null }),
  ],
};

export function settingsPayload(effective = {}) {
  return {
    project_id: "foreman",
    workflow_id: "development",
    default_branch: "main",
    spec_path: "",
    autonomy_level: "supervised",
    settings: {},
    effective: { ...EFFECTIVE, ...effective },
    host_level_settings: [
      "context_dir",
      "worktree_link_paths",
      "worktree_root",
      "worktree_setup_command",
    ],
  };
}

const DEVELOPER = {
  id: "developer",
  name: "Developer",
  description: "Writes code, tests, and documentation for assigned tasks",
  backend: "claude_code",
  model: "",
};
const REVIEWER = {
  id: "code_reviewer",
  name: "Code Reviewer",
  description: "Reviews completed work and returns APPROVE, DENY, or STEER",
  backend: "claude_code",
  model: "claude-sonnet-5-5",
};

const edge = (from, outcome, to, carry = false, when = []) => ({
  from,
  trigger: `completion:${outcome}`,
  outcome,
  to,
  carry_output: carry,
  when,
});

export const DEVELOPMENT = {
  id: "development",
  name: "Standard Development",
  methodology: "development",
  source_path: "/srv/foreman/foreman/data/workflows/development.toml",
  steps: [
    { id: "develop", role: "developer", policy: null },
    { id: "test", role: "_builtin:run_tests", policy: null },
    { id: "review", role: "code_reviewer", policy: null },
    { id: "merge_approval", role: "_builtin:human_gate", policy: "merge_approval" },
    { id: "merge", role: "_builtin:merge", policy: null },
    { id: "done", role: "_builtin:mark_done", policy: null },
  ],
  transitions: [
    edge("develop", "done", "test"),
    edge("test", "success", "review"),
    edge("test", "failure", "develop", true),
    edge("review", "approve", "merge_approval"),
    edge("review", "deny", "develop", true),
    edge("review", "steer", "develop", true),
    edge("merge_approval", "approve", "merge"),
    edge("merge_approval", "deny", "develop", true),
    edge("merge_approval", "steer", "develop", true),
    edge("merge", "success", "done"),
    edge("merge", "conflict", "develop", true),
    edge("merge", "failure", "develop", true),
  ],
  roles: [DEVELOPER, REVIEWER],
  requirements: [
    { id: "tests", kind: "fact", text: "Tests pass at the commit being merged", steps: ["test"] },
    { id: "code-review", kind: "claim", text: "Code review approves that same commit", steps: ["review"] },
    { id: "acceptance-criteria", kind: "claim", text: "Acceptance criteria marked met", steps: ["review"] },
  ],
  requirements_enforced: true,
};

/** The planned workflow: a routing step first, routes chosen by the task's facts (ADR-0041). */
export const PLANNED = {
  id: "development_planned",
  name: "Planned Development",
  methodology: "development",
  source_path: "/srv/foreman/foreman/data/workflows/development_planned.toml",
  steps: [
    { id: "route", role: "_builtin:route", policy: null },
    { id: "plan", role: "planner", policy: null, freeze: true, max_visits: 3 },
    { id: "develop", role: "developer", policy: null, freeze: false, max_visits: null },
    { id: "test", role: "_builtin:run_tests", policy: null },
    { id: "done", role: "_builtin:mark_done", policy: null },
  ],
  transitions: [
    edge("route", "go", "plan", false, ["no_criteria"]),
    edge("route", "go", "plan", false, ["label:unclear", "not:planned"]),
    edge("route", "go", "develop"),
    edge("plan", "done", "develop", true),
    edge("develop", "done", "plan", false, ["frozen_touched"]),
    edge("develop", "done", "test"),
    edge("test", "success", "done"),
    edge("test", "failure", "develop", true),
  ],
  roles: [{ ...DEVELOPER, id: "planner", name: "Planner" }, DEVELOPER],
  requirements: [{ id: "tests", kind: "fact", text: "Tests pass at the commit being merged", steps: ["test"] }],
  requirements_enforced: true,
};

/** A different workflow: a plan gate, no tests, and one reviewer who may only approve or deny. */
export const LIGHT = {
  id: "light",
  name: "Light Review",
  methodology: "development",
  source_path: "/srv/foreman/foreman/data/workflows/light.toml",
  steps: [
    { id: "draft", role: "developer", policy: null },
    { id: "plan_approval", role: "_builtin:human_gate", policy: "plan_approval" },
    { id: "ship", role: "_builtin:merge", policy: null },
  ],
  transitions: [
    edge("draft", "done", "plan_approval"),
    edge("plan_approval", "approve", "ship"),
    edge("plan_approval", "deny", "draft"),
  ],
  roles: [DEVELOPER],
  requirements: [],
  requirements_enforced: true,
};

/** A workflow as the editor is given it: each step with what follows each way it can end. */
function editable(workflow, fields = {}) {
  return {
    id: workflow.id,
    name: workflow.name,
    origin: "shipped",
    used: false,
    steps: workflow.steps.map((step) => ({
      ...step,
      then: Object.fromEntries(
        workflow.transitions
          .filter((edge) => edge.from === step.id)
          .map((edge) => [edge.outcome, { to: edge.to, carry_output: edge.carry_output }]),
      ),
      routes: workflow.transitions
        .filter((edge) => edge.from === step.id)
        .map((edge) => ({ outcome: edge.outcome, to: edge.to, when: edge.when ?? [], carry_output: edge.carry_output })),
    })),
    routes_on_facts: workflow.transitions.some((edge) => (edge.when ?? []).length),
    text: `[workflow]\nid = "${workflow.id}"\n`,
    ...fields,
  };
}

export function editableRole(fields = {}) {
  return {
    id: "code_reviewer",
    name: "Code Reviewer",
    description: "Reviews completed work and returns APPROVE, DENY, or STEER",
    backend: "claude_code",
    model: "claude-sonnet-5-5",
    models: ["claude-sonnet-5-5"],
    escalate_after: 2,
    tools: { every: false, chosen: ["Read", "Grep", "Glob"] },
    ends: "decides",
    decisions: ["approve", "deny", "steer"],
    marker: "",
    timeout_minutes: 10,
    max_cost_usd: 5,
    prompt: "Review the change.\nAPPROVE\nDENY: <reason>\nSTEER: <what to do>",
    origin: "shipped",
    used_by: ["Standard Development"],
    text: '[role]\nid = "code_reviewer"\n',
    ...fields,
  };
}

export const VOCABULARY = {
  tools: { claude_code: ["Read", "Grep", "Glob", "Edit", "Write", "Bash"] },
  decisions: ["approve", "deny", "steer", "escalate"],
  models: ["claude-sonnet-5-5", "claude-opus-5-5"],
  default_model: "claude-sonnet-5-5",
  done_by: [
    { role: "_builtin:route", label: "Foreman (router)", outcomes: ["go"] },
    { role: "_builtin:run_tests", label: "The tests", outcomes: ["success", "failure"] },
    { role: "_builtin:command", label: "A command", outcomes: ["success", "failure"] },
    { role: "_builtin:human_gate", label: "A user", outcomes: ["approve", "deny", "steer"] },
    { role: "_builtin:merge", label: "The merge", outcomes: ["success", "failure", "conflict"] },
    { role: "_builtin:mark_done", label: "Mark the task done", outcomes: ["success"] },
    { role: "developer", label: "Developer", outcomes: ["done"] },
    { role: "code_reviewer", label: "Code Reviewer", outcomes: ["approve", "deny", "steer"] },
    { role: "planner", label: "Planner", outcomes: ["done"] },
  ],
  gate_policies: ["merge_approval", "plan_approval"],
  labels: [
    { name: "unclear", description: "needs planning before it is built" },
    { name: "docs", description: "documentation-only change" },
  ],
  path_groups: [
    { name: "docs", patterns: ["docs/**"] },
    { name: "tests", patterns: ["tests/**"] },
  ],
};

export function definitionsPayload({ roles, workflows = [DEVELOPMENT, LIGHT], current = "development", usedBy = ["Foreman"] } = {}) {
  return {
    roles: roles ?? [
      editableRole({
        id: "developer",
        name: "Developer",
        description: "Writes code, tests, and documentation for assigned tasks",
        model: "",
        models: [],
        escalate_after: 2,
        tools: { every: true, chosen: [] },
        ends: "done",
        decisions: [],
        marker: "TASK_COMPLETE",
        timeout_minutes: 60,
        max_cost_usd: 30,
        prompt: "Do the task. End with {completion_marker}",
        used_by: ["Standard Development", "Light Review"],
      }),
      editableRole(),
    ],
    workflows: workflows.map((workflow) =>
      editable(workflow, { used: workflow.id === current, used_by: workflow.id === current ? usedBy : [] }),
    ),
    vocabulary: VOCABULARY,
    blank: {
      role: editableRole({
        id: "_blank",
        name: "",
        description: "",
        model: "",
        models: [],
        escalate_after: 2,
        tools: { every: true, chosen: [] },
        ends: "done",
        decisions: [],
        marker: "TASK_COMPLETE",
        timeout_minutes: 30,
        max_cost_usd: 10,
        prompt: "Say here what this role does.\n{completion_marker}",
        used_by: [],
      }),
      workflow: {
        id: "_blank",
        name: "",
        origin: "own",
        used: false,
        used_by: [],
        steps: [
          { id: "develop", role: "developer", policy: null, then: { done: { to: "done", carry_output: false } } },
          { id: "done", role: "_builtin:mark_done", policy: null, then: {} },
        ],
        text: "",
      },
    },
  };
}

export function settingsRoutes({ effective, workflow = DEVELOPMENT, workflows = [DEVELOPMENT, LIGHT] } = {}) {
  return {
    ...workspaceRoutes(),
    [SETTINGS_URL]: settingsPayload(effective),
    [WORKFLOW_URL]: workflow,
    [WORKFLOWS_URL]: { workflows },
    [DEFINITIONS_URL]: definitionsPayload({ workflows, current: workflow.id }),
    [COPIES_URL]: COPIES,
  };
}

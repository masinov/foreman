import { humanize } from "../../ui/format";

// The words of the settings pages (design 08, 10): plain, no engine jargon.

/** Who decides: the two answers every decision has. */
export const DECIDERS = [
  { value: "human", word: "A user" },
  { value: "auto", word: "Foreman" },
];

/** Whether a finished sprint gets a checkpoint note. */
export const NOTE_CHOICES = [
  { value: "on", word: "Write one" },
  { value: "off", word: "No note" },
];

/** Plain on/off choices for generated files (changelog, status/sprint copies). */
export const ON_OFF_CHOICES = [
  { value: "on", word: "On" },
  { value: "off", word: "Off" },
];

export const decider = (value) => DECIDERS.find((entry) => entry.value === value)?.word ?? humanize(value);

/** The decisions an exception rule can send elsewhere, in the order the page lists them. */
export const RULE_DECISIONS = [
  { key: "triage", label: "Accept filed work" },
  { key: "plan_approval", label: "Approve plans" },
  { key: "merge_approval", label: "Approve merges" },
];

/** The setting that says who answers a gate with this policy, by its name on the page. */
export const SETTING_OF_GATE = {
  ...Object.fromEntries(RULE_DECISIONS.map(({ key, label }) => [key, label])),
  sprint_completion: "Finish sprints",
};

const NOTIFICATION_WORDS = {
  none: "Never",
  attention: "When something needs me",
  all: "About everything",
};

export const NOTIFICATIONS = Object.entries(NOTIFICATION_WORDS).map(([value, word]) => ({ value, word }));

/** The word for one value of one decision, for a rule's line. */
export function ruleValueWord(decision, value) {
  return decision === "notification" ? (NOTIFICATION_WORDS[value] ?? humanize(value)) : decider(value);
}

export function ruleDecisionLabel(decision) {
  return (
    RULE_DECISIONS.find((entry) => entry.key === decision)?.label ??
    (decision === "notification" ? "Tell me" : humanize(decision))
  );
}

/** The host-level settings the page shows, with what each is called and says when empty. */
const MACHINE_ROWS = {
  worktree_root: { label: "Working copies", empty: "The default, inside the project's .foreman folder" },
  worktree_setup_command: { label: "Set up a working copy with", empty: "Nothing" },
  worktree_link_paths: { label: "Linked into each working copy", empty: "Nothing" },
  context_dir: { label: "Context folder", empty: "The default" },
  merge_push_remote: { label: "Push merges to", empty: "Nowhere: merges stay on this machine" },
  agent_env_passthrough: { label: "Extra variables agents are given", empty: "None" },
  sandbox_allowed_hosts: { label: "Hosts a review sandbox may reach", empty: "None" },
  sandbox_read_paths: { label: "Extra paths a review sandbox may read", empty: "None" },
  sandbox_allow_unix_sockets: { label: "A review sandbox may use unix sockets (a browser)", empty: "No" },
  sandbox_database_copy: { label: "A review sandbox gets a copy of this project's records", empty: "No" },
  agent_test_postgres: { label: "Agents' steps get a Postgres container to test against", empty: "No" },
  steps_run_on: { label: "Where agents' steps run", empty: "On the server, started by the engine" },
  tests_run_on: { label: "Where the tests run", empty: "On the server" },
  sandboxed_steps_run_on: { label: "Where sandboxed steps run", empty: "Where the other steps run" },
  worker_labels: { label: "Labels a worker needs to take this project's steps", empty: "None" },
};

const PLACES_OF_STEPS = { engine: "On the server, started by the engine", worker: "On a worker" };

const CODE_ROWS = new Set([
  "worktree_root",
  "worktree_setup_command",
  "worktree_link_paths",
  "context_dir",
  "merge_push_remote",
  "agent_env_passthrough",
  "sandbox_allowed_hosts",
  "sandbox_read_paths",
]);

/**
 * The rows of "This machine": every host-level setting the API names, as
 * `{ key, label, value, code }` where `value` is null when nothing is set. Unknown
 * keys are shown by name.
 */
export function machineRows(hostLevel, effective) {
  const known = Object.keys(MACHINE_ROWS);
  const keys = [...(hostLevel ?? [])];
  keys.sort((a, b) => {
    const rank = (key) => (known.includes(key) ? known.indexOf(key) : known.length);
    return rank(a) - rank(b);
  });
  return keys.map((key) => {
    const raw = effective?.[key];
    const value = Array.isArray(raw) ? raw.join(", ") : raw === true ? "Yes" : raw;
    return {
      key,
      label: MACHINE_ROWS[key]?.label ?? humanize(key),
      value: value ? (PLACES_OF_STEPS[value] ?? String(value)) : null,
      // A path, a command, a branch or a variable is code; a word or a number is not.
      code: CODE_ROWS.has(key),
      empty: MACHINE_ROWS[key]?.empty ?? "Not set",
    };
  });
}

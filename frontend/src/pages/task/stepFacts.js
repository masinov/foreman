import { formatDuration, humanize, shortSha } from "../../ui/format";
import { RULE_DECISIONS } from "../settings/settingsWords";
import { gateDecider } from "./taskWords";
import { FOREMAN, modelSourceWords, outcomeTone, runResult, runRole, runSeconds, SENT_BACK, stepOf, stepOutcome, userName } from "../shared/activityWords";

// The facts of one step, the column beside its story (owner, 2026-11-22):
// the same labels for every kind of step, each shown only where it applies.
// What the story would otherwise repeat line by line (the model, what the
// role may use, how it ended, what came next) is said here once.

const HUMAN_GATE = "_builtin:human_gate";

/** The data of the last event of a kind in a transcript, or null. */
function last(transcript, kind) {
  const entries = (transcript ?? []).filter((entry) => entry.kind === kind);
  return entries.length ? (entries[entries.length - 1].data ?? {}) : null;
}

/** "Read, Grep and Glob". */
function listWords(items) {
  return items.length > 1 ? `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}` : items[0];
}

/** Which attempt at its step a run was: as the runs list says, else from the step's own record; 1 when neither says. */
export function attemptOf(run, transcript) {
  return Number(run?.attempt) || Number(last(transcript, "workflow.step_started")?.visit_count) || 1;
}

/** What a role may use, in words, from the policy the step ran under. */
export function toolsWords(policy) {
  if (!policy) return "";
  if (policy.no_tools) return "No tools";
  if (policy.allowed_tools?.length) return listWords(policy.allowed_tools);
  if (policy.disallowed_tools?.length) return `Every tool except ${listWords(policy.disallowed_tools)}`;
  return "Every tool";
}

/** What a step read before its first edit: "7 before its first edit", or "7, no edit" when it changed nothing. */
export function readsWords({ reads, edited }) {
  const count = `${reads} ${reads === 1 ? "read" : "reads"}`;
  return edited ? `${count} before its first edit` : `${count}, no edit`;
}

/** The commit a step was about, with what it was to that step. */
function commitFact(run, transcript) {
  const merged = last(transcript, "engine.merge") ?? (run.record?.kind === "hand_merge" ? run.record.fields : null);
  if (merged?.sha) return { term: "Merge commit", sha: merged.sha };
  const tested = last(transcript, "engine.test_run");
  if (tested?.head_sha) return { term: "Tested", sha: tested.head_sha };
  const reviewed = last(transcript, "engine.review_recorded");
  if (reviewed?.head_sha) return { term: "Reviewed", sha: reviewed.head_sha };
  return run.commit_sha ? { term: "Commit", sha: run.commit_sha } : null;
}

/**
 * Who decided at a gate: a user, or a setting, in the words of the task's
 * Details ("Foreman approves merges (project setting)").
 */
function decidedBy(run, transcript, task) {
  if (String(run.role_id ?? "") !== HUMAN_GATE) return null;
  const auto = last(transcript, "workflow.gate_auto_approved");
  if ((run.backend ?? run.agent_backend) === "human") {
    // The person, where the decision recorded who it was.
    const who = userName(run.actor);
    return { text: who === "a user" ? "A user" : who };
  }
  if (!auto && !run.outcome) return null;
  const policy = auto?.policy ?? last(transcript, "workflow.paused")?.policy ?? stepOf(run);
  const decider = gateDecider(task, policy, "auto");
  if (decider) {
    return {
      text: decider.source ? `${decider.text} (${decider.source})` : decider.text,
      settings: decider.source === "project setting",
    };
  }
  const label = RULE_DECISIONS.find((entry) => entry.key === policy)?.label ?? humanize(policy);
  return { text: `${FOREMAN}, by the setting “${label}”`, settings: true };
}

/** Why a step ended as it did, where its story does not already say it in someone's words. */
function why(run, gate) {
  const outcome = String(run.outcome || "").toLowerCase();
  const detail = String(run.outcome_detail || "").trim();
  if (!detail) return "";
  if (gate) return SENT_BACK.has(outcome) ? detail : "";
  const failed = run.status === "failed" || run.status === "killed" || outcomeTone(outcome) === "failed";
  return failed || outcome === "conflict" || outcome === "blocked" ? detail.split("\n")[0] : "";
}

/**
 * The facts of a run, in the order the column lists them. Each is
 * `{ key, term, text, tone?, sha?, run?, settings? }`: `sha` is a commit,
 * `run` a run to pick (the one before or after it), `settings` a link to
 * the project's settings.
 *
 * `previous` and `next` are the runs just before and after it on the task.
 * `repo` is what the step recorded of the repository (the output's `session`,
 * `changes`, `reads` and `merge`); a fact is added only for what it holds, and for an
 * older step that is nothing. Those facts carry `session`, `changed`,
 * `brought` or `landed` for the page to draw.
 */
export function stepFacts(run, transcript, { previous = null, next = null, task = null, repo = null } = {}) {
  const facts = [];
  // The same words as the step's row.
  const result = stepOutcome(run, previous);
  const gate = decidedBy(run, transcript, task);
  facts.push({ key: "result", term: "Result", text: result.word, tone: result.tone });
  const reason = why(run, Boolean(gate));
  if (reason) facts.push({ key: "why", term: "Why", text: reason });
  const merge = repo?.merge ?? null;
  if (merge?.target_before) facts.push({ key: "main-before", term: "Main before", text: shortSha(merge.target_before), sha: merge.target_before });
  if (gate) facts.push({ key: "decided", term: "Decided by", text: gate.text, settings: Boolean(gate.settings) });
  // The step just before it sent the task back or failed: this one answers it.
  if (previous) {
    const before = runResult(previous);
    if (before.tone === "attention" || before.tone === "failed") {
      facts.push({ key: "after", term: "After", text: `${humanize(stepOf(previous))}, ${before.word.toLowerCase()}`, run: previous.id });
    }
  }
  const commit = commitFact(run, transcript) ?? (run.step_commit ? { term: "Commit", sha: run.step_commit } : null);
  if (commit) facts.push({ key: "commit", term: commit.term, text: shortSha(commit.sha), sha: commit.sha });
  if (repo?.session) {
    const { continued_from: from, continued_attempt: attempt } = repo.session;
    facts.push({ key: "session", term: "Session", text: from ? "Continued from " : "New", session: from ? { run: from, label: `attempt ${attempt}` } : null });
  }
  if (repo?.changes) facts.push({ key: "changed", term: "Changed", changed: repo.changes });
  if (repo?.reads) facts.push({ key: "reads", term: "Reads", text: readsWords(repo.reads) });
  if (merge?.commits?.length) facts.push({ key: "brought-in", term: "Brought in", brought: { commits: merge.commits, total: merge.commits_total ?? merge.commits.length } });
  if (merge?.changes) facts.push({ key: "merge-changed", term: "Changed", landed: merge.changes });
  const by = runRole(run, task);
  if (by.text) facts.push({ key: "by", term: "By", text: by.text });
  const chosen = last(transcript, "workflow.model_selected");
  const model = chosen?.model || run.model;
  if (model) {
    const source = modelSourceWords(chosen);
    facts.push({ key: "model", term: "Model", text: source ? `${model}, ${source}` : model });
  }
  const tools = toolsWords(last(transcript, "engine.role_policy"));
  if (tools) facts.push({ key: "tools", term: "May use", text: tools });
  const seconds = runSeconds(run);
  if (seconds !== null && seconds >= 1) facts.push({ key: "took", term: "Took", text: formatDuration(seconds) });
  const tokens = Number(run.tokens ?? run.token_count ?? 0);
  if (run.cost_usd || tokens) facts.push({ key: "spend", term: "Spend", spend: { amount: run.cost_usd, tokens } });
  if (next) facts.push({ key: "next", term: "Next", text: humanize(stepOf(next)), run: next.id });
  else {
    const transition = last(transcript, "workflow.transition");
    if (transition?.to_step) facts.push({ key: "next", term: "Next", text: humanize(transition.to_step) });
  }
  return facts;
}

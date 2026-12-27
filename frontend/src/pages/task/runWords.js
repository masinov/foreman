// What a run recorded, said in words. The API gives each event's kind and
// facts; nothing here is invented. A run's story is one kind of line: a
// time, what happened, and what it ran, wrote or printed (owner, 2026-11-22).
// What the step's facts say (model, tools, how it ended, the next step) and
// events this file has no words for are left out of the story; the
// transcript a person can download keeps everything.

import { formatDuration, humanize, plural, shortSha } from "../../ui/format";
import { checkBeforeWords, checksBeforeWords, modelSourceWords, outcomeTone, outcomeWord, planChecksWords, planCheckWords, testRunSentence, userName } from "../shared/activityWords";

/** Bookkeeping the engine records for itself; it tells a reader nothing. */
const SILENT = new Set([
  "engine.context_write",
  "agent.session",
  "agent.cost_update",
  "policy.resolved",
  // The engine records the same task as `engine.task_created`.
  "signal.task_created",
  // The same resource is `engine.resource_reported`, or the signal is refused.
  "signal.resource",
  // What the step's facts say: its model, what it may use, how it was
  // started, how it ended, how long it took, what came next.
  "workflow.step_started",
  "workflow.model_selected",
  "engine.role_policy",
  "agent.started",
  "agent.completed",
  "engine.review_recorded",
  // What the step changed is said in its facts.
  "engine.step_changes",
  "engine.step_reads",
  "workflow.step_completed",
  "workflow.transition",
]);

/** The words a role answers with so Foreman can read it: a decision first, a completion marker last. */
const DECISION = /^\s*(?:(?:Decision|Verdict):\s*)?(?:APPROVE|DENY|STEER|ESCALATE)(?![A-Za-z])[:.\s-]*/;
const MARKER = /^[A-Z][A-Z0-9_]{2,}$/;

/** What an agent wrote, without the decision word it opens with or the marker it ends with. */
export function ownWords(text) {
  const lines = String(text ?? "").replace(/\s+$/, "").split("\n");
  if (lines.length && MARKER.test(lines[lines.length - 1].trim())) lines.pop();
  return lines.join("\n").replace(DECISION, "").trim();
}

/** What a tool says when the role was not given it: "No such tool available: Bash". */
const REFUSED_TOOL = /No such tool available:\s*([\w-]+)/;

const ASKED_AGAIN = {
  missing_completion_marker: "The answer did not end with the completion marker. Asked again.",
  decision_format: "The decision was not in the required form. Asked again.",
  question_format: "The question was not in the required form. Asked again.",
  approved_unread: "It approved a change it was shown only part of, without opening a file. Asked to read it.",
  verdict_agreement: "The review was refused: its verdict did not agree with its decision. Asked to review again.",
  record_format: "The step's record could not be used. Asked for it again.",
  plan_too_long: "The plan was over the limit on its length. Asked for it again, shorter.",
};

const NEXT_ATTEMPT = {
  resume: "Continuing the same session",
  replay: "Sending the prompt again",
  session_dropped: "Starting a new session",
};

const BY_HAND = {
  "human.task_completed": "Marked done by hand",
  "human.task_reopened": "Reopened",
  "human.task_cancelled": "Cancelled",
  "human.task_blocked": "Blocked",
  "human.task_unblocked": "Unblocked",
  "human.task_accepted": "Accepted",
  "human.frozen_accepted": "Accepted a change to frozen files",
  // The project's policy became auto while it waited (FOR-F6).
  "human.gate_released": "Released from its gate by the project's policy",
  "human.task_declined": "Declined",
  "human.task_planned": "Planned into a sprint",
  "human.task_unplanned": "Moved back to the backlog",
  "human.task_deleted": "Deleted",
  // A user's holds (ADR-0043).
  "human.task_paused": "Paused",
  "human.task_stopped": "Stopped",
  "human.task_resumed": "Resumed",
};

const FILE_VERB = { Read: "Read", Write: "Wrote", Edit: "Edited", NotebookEdit: "Edited" };

/** A path inside a task's working copy, without the working copy in front of it. */
export function shortPath(path) {
  const text = String(path ?? "");
  const cut = text.match(/\/worktrees\/[^/]+\/(.+)$/);
  return cut ? cut[1] : text;
}

function clip(text, length = 200) {
  const value = String(text ?? "");
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

/** What a tool was given, as its values: never as JSON. */
function compact(value) {
  if (value === null || value === undefined) return "";
  if (typeof value !== "object") return String(value);
  const values = Object.values(value).filter((item) => typeof item === "string" || typeof item === "number");
  return clip(values.join(" "));
}

/** The headings a document change names, after its path: ", 6" or ", 6 and 7"; nothing for the whole file. */
function documentHeadings(d) {
  const headings = (Array.isArray(d.headings) ? d.headings : [d.heading]).filter(Boolean);
  if (!headings.length) return "";
  return `, ${headings.length > 1 ? `${headings.slice(0, -1).join(", ")} and ${headings[headings.length - 1]}` : headings[0]}`;
}

function join(parts, separator = ", ") {
  return parts.filter(Boolean).join(separator);
}

function listedPaths(paths, total) {
  const listed = Array.isArray(paths) ? paths : [];
  const more = (total || 0) - listed.length;
  return more > 0 ? [...listed, `and ${more} more`] : listed;
}

// What a route's change facts were read from, as recorded when it was taken:
// the commit, the paths in the groups it named and elsewhere, and the
// groups' patterns then, not as the project names them now (FOR-263).
function routeChanges(c) {
  if (!c) return "";
  const groups = Object.entries(c.groups || {});
  const names = groups.map(([name]) => name).join(", ");
  return [
    c.head ? `Read at ${shortSha(c.head)}` : "The branch had no commits to read",
    c.paths_total ? `In ${names}: ${plural(c.paths_total, "path")}` : `Nothing in ${names}`,
    ...listedPaths(c.paths, c.paths_total),
    ...(c.other_paths_total ? [`Elsewhere: ${plural(c.other_paths_total, "path")}`, ...listedPaths(c.other_paths, c.other_paths_total)] : []),
    ...groups.map(([name, patterns]) => `${name} was ${(patterns || []).join(", ") || "not named"}`),
  ].join("\n");
}

function toolUse(d) {
  const input = d.input ?? {};
  if (d.tool === "Grep") {
    return { says: "Searched for", mono: join([input.pattern, input.path ? `in ${shortPath(input.path)}` : ""], " ") };
  }
  if (d.tool === "Glob") return { says: "Looked for files", mono: String(input.pattern ?? "") };
  return { says: `Used ${d.tool || "a tool"}`, mono: compact(input) };
}

/**
 * One line of a run's story as `{ says, mono, body, tone, prose }`, or null
 * when it is not a line. `says` is what happened; `mono` a command, path or
 * pattern it ran or opened; `body` longer text under it: someone's own
 * words (`prose`), or what a program printed.
 */
export function sayEntry(entry) {
  const kind = entry.kind;
  const d = entry.data ?? {};
  if (SILENT.has(kind)) return null;
  switch (kind) {
    case "workflow.step_started": {
      const again = d.retry_attempt ? ", asked again" : d.visit_count > 1 ? `, attempt ${d.visit_count}` : "";
      return { says: `Started ${humanize(d.step)}${again}` };
    }
    case "workflow.model_selected": {
      const source = modelSourceWords(d);
      return { says: join([`Model: ${d.model || "the runner's default"}`, source], ", ") };
    }
    case "engine.role_policy": {
      if (d.no_tools) return { says: "May use no tool" };
      if (d.allowed_tools?.length) return { says: `May use: ${d.allowed_tools.join(", ")}` };
      if (d.disallowed_tools?.length) return { says: `May use every tool except ${d.disallowed_tools.join(", ")}` };
      return { says: "May use every tool" };
    }
    case "agent.started":
      return { says: "Agent started", mono: d.command };
    case "agent.message": {
      const words = ownWords(d.text);
      return words ? { body: words, prose: true } : null;
    }
    case "agent.command":
      return { says: "Ran", mono: d.command };
    case "agent.file_change":
      return { says: FILE_VERB[d.tool] ?? `${d.tool || "Changed"}`, mono: shortPath(d.path) };
    case "agent.tool_use":
      return toolUse(d);
    case "agent.tool_result":
      // What came back follows the line that asked for it; only a failure
      // needs saying.
      if (!d.is_error && !d.preview) return null;
      if (d.is_error && REFUSED_TOOL.test(d.preview || "")) {
        return { says: `Not run: this role may not use ${(d.preview || "").match(REFUSED_TOOL)[1]}` };
      }
      return {
        says: d.is_error ? "It failed" : "",
        // Blank lines before the first line of output say nothing.
        body: String(d.preview || "").replace(/^(\s*\n)+/, "").trimEnd(),
        tone: d.is_error ? "failed" : null,
      };
    case "agent.completed":
      return {
        says: d.duration_ms ? `Finished in ${formatDuration(d.duration_ms / 1000)}` : "Finished",
        spend: { amount: d.cost_usd, tokens: d.token_count },
      };
    case "agent.error":
      return {
        says: d.quota_exhausted ? "Stopped by the account's usage limit" : "Failed",
        body: d.error || "",
        tone: "failed",
      };
    case "agent.infra_error":
      return {
        says: join(
          [
            "Interrupted",
            NEXT_ATTEMPT[d.next_attempt] ? `${NEXT_ATTEMPT[d.next_attempt]} in ${d.retry_in_seconds} s` : "",
          ],
          ". ",
        ),
        body: d.error || "",
        tone: "failed",
      };
    case "agent.killed":
      return { says: `Stopped: ${d.reason || "by the engine"}`, tone: "failed" };
    case "agent.rate_limit":
      // "allowed" and "allowed_warning" only say the account may go on.
      if (String(d.status || "").startsWith("allowed")) return null;
      return { says: `Stopped by the account's usage limit${d.rate_limit_type ? ` (${humanize(d.rate_limit_type).toLowerCase()})` : ""}`, tone: "failed" };
    case "engine.test_started":
      return { says: "Ran", mono: d.command };
    case "engine.test_run": {
      // The command may end well with a check of the plan that did not run or pass.
      const passed = d.exit_code === 0 && d.plan_checks?.outcome !== "failed";
      const planned = planChecksWords(d.plan_checks);
      return {
        says: testRunSentence({ passed, exitCode: d.exit_code, report: d.report, seconds: d.duration_seconds, sha: d.head_sha }),
        tone: passed ? "passed" : "failed",
        ...(planned && planned.tone !== "passed"
          ? { body: [planned.text, ...planned.checks.map((check) => `${check.how}: ${planCheckWords(check)}`)].join("\n") }
          : {}),
      };
    }
    case "engine.plan_checks_run": {
      const before = checksBeforeWords(d.checks_before);
      if (!before) return { says: d.reason || "Ran the plan's checks" };
      return {
        says: before.text,
        mono: d.command,
        body: before.checks
          .map((check) => [`${check.how}: ${checkBeforeWords(check)}`, check.failure].filter(Boolean).join("\n"))
          .join("\n\n"),
        tone: before.tone === "passed" ? "passed" : before.word === "Sent back" ? "failed" : undefined,
      };
    }
    case "engine.plan_sent_back":
      // The line before it says which checks, and what happened to each.
      return { says: "Sent the plan back to the planner", tone: "failed" };
    case "engine.review_recorded":
      return { says: join([`Review recorded: ${outcomeWord(d.outcome)}`, d.head_sha ? `at ${shortSha(d.head_sha)}` : ""], " "), tone: outcomeTone(d.outcome) };
    case "engine.merge":
      // A merge a person made outside the engine says so, and who (`foreman task done --merged`).
      // Their reason is the close's line, and the task's Details.
      return d.by_hand
        ? {
            says: join([`Merged by hand into ${d.target}`, d.sha ? `at ${shortSha(d.sha)}` : "", d.by ? `by ${userName(d.by)}` : ""], " "),
            mono: d.branch,
            tone: "passed",
          }
        : { says: join([`Merged into ${d.target}`, d.sha ? `at ${shortSha(d.sha)}` : ""], " "), mono: d.branch, tone: "passed" };
    case "human.merge_corrected":
      // The merge's own line keeps the commit it recorded; this one says which it is now.
      return {
        says: join(
          ["Corrected the recorded merge", d.earlier?.sha ? `from ${shortSha(d.earlier.sha)}` : "", `to ${shortSha(d.sha)}`, d.by ? `by ${userName(d.by)}` : ""],
          " ",
        ),
        body: d.reason || "",
        prose: true,
      };
    case "engine.push":
      return { says: `Pushed ${d.tag ? `the tag ${d.tag}` : d.branch} to ${d.remote}` };
    case "engine.push_failed":
      return d.tag
        ? { says: `Tagged, but the tag ${d.tag} was not pushed to ${d.remote}`, body: d.error || "", tone: "failed" }
        : { says: `Merged, but not pushed to ${d.remote}`, body: d.error || "", tone: "failed" };
    case "engine.checkout_updated":
      return { says: `Brought the project's folder to ${d.branch} at ${shortSha(d.sha)}`, mono: d.path };
    case "engine.checkout_behind":
      return { says: `The project's folder still shows an older ${d.branch}`, mono: d.path, body: d.reason || "", tone: "failed" };
    case "engine.merge_conflict":
      return { says: `Merge conflict with ${d.target}`, body: d.error || "", tone: "failed" };
    case "engine.merge_failed":
      return { says: "The merge failed", body: d.error || "", tone: "failed" };
    case "engine.adr_references":
      return {
        says: `Code names a new ADR by the file name it loses at the merge (${plural((d.references || []).length, "place")})`,
        body: d.detail || "",
        tone: "failed",
      };
    case "engine.merge_retest":
      return d.reason === "branch_moved_during_merge"
        ? { says: `Branch moved to ${shortSha(d.head_sha)} while ${shortSha(d.landed_sha)} was merging; returning to test` }
        : {
            says: `Branch moved after approval (${shortSha(d.approved_sha)} to ${shortSha(d.head_sha)}); returning to ${humanize(d.retest_step || "test")}`,
          };
    case "engine.branch_sync":
      return {
        says: join(["Brought the branch up to date", d.commits_behind ? `it was ${plural(d.commits_behind, "commit")} behind` : ""], ": "),
        body: d.detail || "",
      };
    case "engine.branch_sync_conflict":
      return { says: "Could not bring the branch up to date: conflict", body: d.detail || "", tone: "failed" };
    case "workflow.step_completed":
      return { says: `${humanize(d.step)} ended: ${outcomeWord(d.outcome)}`, tone: outcomeTone(d.outcome) };
    case "workflow.transition":
      return { says: `Next step: ${humanize(d.to_step)}` };
    case "workflow.paused":
      return {
        says: d.reason === "human_gate" ? `Waiting for a user: ${humanize(d.policy || d.step).toLowerCase()}` : `Paused: ${humanize(d.reason).toLowerCase()}`,
      };
    case "workflow.resumed":
      return { says: `A user ${d.decision === "approve" ? "approved" : "sent it back"}` };
    case "workflow.gate_auto_approved":
      return { says: "Approved without asking anyone" };
    case "workflow.no_transition":
      return { says: `Nothing follows "${d.outcome}" at ${humanize(d.step)}. The task stopped.`, tone: "failed" };
    case "workflow.route_taken":
      return { says: d.reason || `Took the route to ${humanize(d.to_step)}`, body: routeChanges(d.changes) };
    case "engine.files_frozen":
      return {
        says: d.reason || (d.count ? `Froze ${plural(d.count, "file")}` : `Froze again at ${shortSha(d.commit)}`),
        body: (d.files || []).join("\n"),
      };
    case "engine.frozen_accepted":
    case "human.frozen_accepted":
      return { says: d.reason || `Accepted the change to ${plural(d.count, "frozen file")}`, body: (d.files || []).join("\n") };
    case "engine.plan_recorded":
      return {
        says: d.reason || `Planned: ${plural(d.criteria, "criterion", "criteria")}, ${plural(d.checks, "check")}, ${plural(d.expected_files, "expected file")}`,
        body: (d.added || []).length ? `Added by the planner:\n${d.added.join("\n")}` : "",
      };
    case "engine.frozen_touched":
      return {
        says: `Found ${plural(d.count, "frozen file")} changed after the freeze, noticed after ${humanize(d.step)}`,
        body: (d.files || []).join("\n"),
        tone: "attention",
      };
    case "workflow.step_visit_reset":
      return { says: `Attempts at ${humanize(d.to_step)} are counted from the start again` };
    case "engine.output_contract_retry":
      return { says: ASKED_AGAIN[d.reason] ?? `Asked again: ${humanize(d.reason).toLowerCase()}`, body: d.refusal || "", prose: Boolean(d.refusal) };
    case "engine.step_notes_failed":
      return { says: `The notes about the worker ${d.worker} could not be added: the step ran without them`, body: d.error || "", tone: "attention" };
    case "engine.quota_exhausted":
      return { says: "Stopped by the account's usage limit. The task keeps its place.", body: d.error || "", tone: "failed" };
    case "engine.worktree_removed":
      return { says: "Working copy removed" };
    case "engine.worktree_kept":
      return { says: `Kept the working copy at ${d.path}: it holds work that is on no branch`, body: d.holds || "", tone: "attention" };
    case "engine.attention_needed":
      return { says: `Needs a user: ${humanize(d.trigger).toLowerCase()}` };
    case "engine.document_changed":
      return {
        says: `${d.path}${documentHeadings(d)} changed in ${d.merged_task_key ? `${d.merged_task_key}'s` : "another task's"} merge (${shortSha(d.merge_sha)}) since this task named it at ${(Array.isArray(d.named_commits) && d.named_commits.length ? d.named_commits : [d.named_commit]).map(shortSha).join(" and ")}`,
      };
    case "engine.task_created":
      return { says: "Filed a task", body: d.title || "", prose: true };
    case "engine.finding_reported":
      return {
        says: join([`Reported a finding: ${d.finding_key} (${d.severity})`, d.came_back ? `${d.came_back} came back` : ""], ", "),
        body: d.title || "",
        prose: true,
      };
    case "engine.resource_reported":
      return { says: `Reported a resource it made: ${d.name}. An owner confirms it.`, body: d.where || "", prose: true };
    case "engine.finding_sighted":
      return { says: `Reported ${d.finding_key} (${d.severity}) again: recorded as a sighting`, body: d.title || "", prose: true };
    case "engine.review_findings_collected":
      return {
        says: join([
          `Collected ${plural(d.count, "finding")} from review`,
          d.sighted ? `${d.sighted} seen before` : "",
          d.retried_by ? `retried by ${d.retried_by}` : "",
        ], ", "),
        body: (d.findings || []).join(", "),
      };
    case "engine.review_findings_failed":
      return {
        says: `Could not collect the findings from review. The merge stands. To try again: ${d.retry || "foreman finding collect <task>"}`,
        body: d.error || "",
        tone: "failed",
      };
    case "signal.invalid":
    case "signal.unknown":
    case "signal.rejected":
      return { says: "A signal was refused", body: refusedReason(kind, d), prose: true, refused: 1 };
    case "signal.progress":
      return { says: "Reported progress", body: d.message || "", prose: true };
    case "signal.blocker":
      return { says: "Reported a blocker", body: d.message || "", prose: true, tone: "failed" };
    case "human.message":
      return { says: "A user wrote guidance", body: d.text || "", prose: true };
    case "human.message_delivered":
      return { says: "The guidance reached the agent" };
    case "engine.command_applied":
    case "engine.command_rejected":
      return {
        says: `Engine command ${humanize(d.command).toLowerCase()} ${kind.endsWith("applied") ? "applied" : "refused"}`,
        body: d.detail || "",
        prose: true,
      };
    case "engine.task_stopped":
      return { says: join(["The step was cut", d.requested_by ? `on a Stop by ${d.requested_by}` : ""], " ") };
    case "task.completed":
      return { says: "Task done", tone: "passed" };
    default:
      if (BY_HAND[kind]) {
        return { says: join([BY_HAND[kind], d.by ? `by ${d.by}` : ""], " "), body: d.reason || "", prose: true };
      }
      // Not known here: not a line. The downloaded transcript keeps it.
      return null;
  }
}

/** At most this many reasons are listed on a run's line of refused signals. */
export const REFUSED_REASONS_SHOWN = 5;

/** Why a signal was refused, naming it when the event does. */
function refusedReason(kind, d) {
  const name = d.signal || (kind === "signal.unknown" ? d.type : "");
  const reason = d.reason || (kind === "signal.unknown" ? "unknown signal type" : "");
  return name ? `${name}: ${reason}` : reason;
}

/** Add one more refused signal to a run's line of them: a count, and its reason while few are listed. */
function addRefused(line, said) {
  line.refused += 1;
  line.says = `${line.refused} signals were refused`;
  const shown = line.reasons.length;
  if (shown < REFUSED_REASONS_SHOWN) line.reasons.push(said.body);
  const more = line.refused - line.reasons.length;
  line.body = [...line.reasons, ...(more > 0 ? [`and ${more} more`] : [])].join("\n");
}

/** The commits an event records, wherever it holds them: what its line may name. */
function commitsOf(value) {
  if (typeof value === "string") return /^[0-9a-f]{7,40}$/.test(value) ? [value] : [];
  return value && typeof value === "object" ? Object.values(value).flatMap(commitsOf) : [];
}

/**
 * A run's story, oldest first: one line per event worth reading, consecutive
 * lines of test output gathered into one block, the closing message
 * dropped when it only repeats the one before it, and every signal the run
 * refused (invalid, unknown, or not the role's) one line with a count, where
 * the first was.
 */
export function narrate(transcript) {
  const lines = [];
  let lastMessage = null;
  for (const entry of transcript ?? []) {
    if (entry.kind === "engine.test_output" || entry.kind === "agent.raw_output") {
      const previous = lines[lines.length - 1];
      if (previous?.output && previous.kind === entry.kind) previous.body += `\n${entry.text}`;
      else if (entry.text.trim()) lines.push({ at: entry.at, kind: entry.kind, output: true, body: entry.text });
      continue;
    }
    if (entry.kind === "agent.message") {
      const text = entry.data?.text ?? "";
      if (text && text === lastMessage) continue;
      lastMessage = text;
    }
    const said = sayEntry(entry);
    if (!said) continue;
    if (said.refused) {
      const first = lines.find((line) => line.refused);
      if (first) {
        addRefused(first, said);
        continue;
      }
      lines.push({ at: entry.at, kind: entry.kind, ...said, reasons: [said.body] });
      continue;
    }
    const line = { at: entry.at, kind: entry.kind, ...said };
    const commits = commitsOf(entry.data).filter((sha) => said.says?.includes(shortSha(sha)));
    if (commits.length) line.commits = commits;
    lines.push(line);
  }
  return lines;
}

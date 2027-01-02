import React from "react";

import { NEEDS_YOU_KINDS as K } from "../../api/needsYou";
import { paths } from "../../app/paths";
import { Mono } from "../../ui/Mono";
import { humanize, plural, shortSha } from "../../ui/format";
import { jobNames, mergedWith } from "./ciWords";
import { shownCommit } from "./gateVersion";
import { describeTaskCounts } from "./words";

// What waits for a person, in words: the same on Projects, on a project's page and on a sprint's.

const KIND_WORDS = {
  [K.acceptFiledWork]: "Filed work",
  [K.decideFindings]: "Findings",
  [K.decideNotes]: "Notes",
  [K.answerRequests]: "Requests",
  [K.approvePlan]: "Plan",
  [K.approveMerge]: "Merge",
  [K.answerQuestion]: "Question",
  [K.unblock]: "Blocked",
  [K.settleOrder]: "Sprint order",
  [K.finishSprint]: "Finish sprint",
  [K.unblockSprint]: "Blocked sprint",
  [K.ciFailed]: "CI failed",
};

export const kindWords = (item) => (item.finding ? `${item.finding.severity} finding` : (KIND_WORDS[item.kind] ?? humanize(item.kind)));

const OF_A_SPRINT = new Set([K.finishSprint, K.unblockSprint]);

export const itemId = (item) =>
  item.gate?.id ?? item.task_id ?? (OF_A_SPRINT.has(item.kind) ? `${item.kind}:${item.sprint_id}` : `${item.kind}:${item.project_id}`);

/** What it is about, as a sentence and a button name it. */
export function itemName(item) {
  if (item.finding) return item.finding.finding_key;
  if (OF_A_SPRINT.has(item.kind)) return item.sprint_title || "the sprint";
  if (item.kind === K.ciFailed) return "CI's failure";
  return item.task_key || item.task_title || "the sprint order";
}

/** The commit a merge's row shows, and so the one its Approve names. */
export const rowCommit = (item) => shownCommit(item.evidence?.head_sha, item.gate_version);

/** `{ key, words, href, name, outside }`: what waits, where that is (`outside`: at the forge), and what a Review button reviews. */
export function aboutOf(item) {
  switch (item.kind) {
    case K.answerRequests: {
      const requests = plural(item.count ?? 0, "request");
      return { href: paths.projectBacklog(item.project_id), words: `${requests} from agents and other systems`, name: requests };
    }
    case K.decideFindings: {
      const { finding } = item;
      const findings = plural(item.count ?? 0, "finding");
      return finding
        ? { key: finding.finding_key, href: paths.projectFindings(item.project_id, { finding: finding.finding_key }), words: finding.title, name: finding.finding_key }
        : { href: allFindings(item), words: `${findings} to decide`, name: findings };
    }
    case K.decideNotes: {
      const notes = plural(item.count ?? 0, "note");
      return { href: paths.projectNotes(item.project_id), words: `${notes} to decide`, name: notes };
    }
    case K.ciFailed: {
      const { jobs, branch, commit } = item.ci;
      const words = (
        <>
          {jobNames(jobs)} failed on {branch} at <Mono>{shortSha(commit)}</Mono>
        </>
      );
      return { href: jobs[0]?.url, words, name: "CI", outside: true };
    }
    case K.answerQuestion:
      return { key: item.task_key, href: paths.task(item.task_id), words: item.question?.question || item.task_title, name: itemName(item) };
    default:
      if (OF_A_SPRINT.has(item.kind)) return { href: paths.sprint(item.sprint_id), words: item.sprint_title, name: "the sprint" };
      if (item.gate) return { href: paths.sprint(item.sprint_id), words: item.gate.conflict_description, name: "the order" };
      return { key: item.task_key, href: paths.task(item.task_id), words: item.task_title, name: itemName(item) };
  }
}

/** The severe findings that wait, which the row's one is the first of. */
export const allFindings = (item) => paths.projectFindings(item.project_id, { state: "open,open_again", severity: "S1,S2" });

// A result that passed is said in words, in the text's colour; anything else in
// the colour of what is wrong.
const TESTS_PARTS = {
  passed: { tone: "passed", text: "Tests passed" },
  failed: { tone: "failed", text: "Tests failed" },
  stale: { tone: "attention", text: "Tests stale" },
  uncommitted: { tone: "attention", text: "Tests not of the commit" },
  not_run: { tone: "attention", text: "Tests not run" },
};
const GOOD_REVIEWS = new Set(["approve", "approved", "pass", "passed"]);

/** The facts a person weighs at the merge gate (ADR-0018), as words. */
function MergeFacts({ evidence, commit }) {
  const facts = [];
  if (!evidence) facts.push({ key: "none", text: "Nothing checked yet" });
  if (TESTS_PARTS[evidence?.tests_status]) facts.push({ key: "tests", ...TESTS_PARTS[evidence.tests_status] });
  if (evidence?.review_outcome) {
    facts.push(
      GOOD_REVIEWS.has(evidence.review_outcome)
        ? { key: "review", tone: "passed", text: "review approved" }
        : { key: "review", tone: "attention", text: `review ${humanize(evidence.review_outcome).toLowerCase()}` },
    );
  }
  const sha = shortSha(commit);
  if (sha) facts.push({ key: "commit", text: <Mono>{sha}</Mono> });
  return facts.map((fact, index) => (
    <React.Fragment key={fact.key}>
      {index > 0 ? ", " : ""}
      <span className={fact.tone ? `checks__${fact.tone}` : undefined}>{fact.text}</span>
    </React.Fragment>
  ));
}

/** The order a manager proposes for the sprints, and why. */
function orderProposal(gate) {
  const order = gate.suggested_order.map((entry) => entry.title || entry.sprint_id).join(" → ");
  const reason = gate.suggested_reason ? ` ${gate.suggested_reason}` : "";
  return `${order ? `Proposed: ${order}.` : "No order proposed."}${reason}`;
}

const reasonOf = (item) =>
  [item.blocked?.step ? `At ${humanize(item.blocked.step)}` : "", item.blocked?.reason || "No reason recorded"].filter(Boolean).join(": ");

/**
 * What the decision rests on, under what waits: a merge's checks, why something
 * is blocked, the order proposed. `{ words }`, or null.
 */
export function restsOn(item) {
  const plain = (words) => (words ? { words } : null);
  switch (item.kind) {
    case K.approveMerge:
      return { words: <MergeFacts evidence={item.evidence} commit={rowCommit(item)} /> };
    case K.unblock:
    case K.unblockSprint:
      return plain(reasonOf(item));
    case K.finishSprint:
      return plain(describeTaskCounts(item.task_counts ?? {}));
    case K.answerQuestion:
      return plain(item.task_title);
    case K.decideFindings:
      return null;
    case K.ciFailed: {
      const { tasks, red_since: since } = item.ci;
      return {
        words: (
          <>
            {mergedWith(tasks)}
            {since ? (
              <>
                . Failing since <Mono>{shortSha(since)}</Mono>
              </>
            ) : null}
          </>
        ),
      };
    }
    default:
      return plain(item.gate ? orderProposal(item.gate) : item.sprint_title);
  }
}

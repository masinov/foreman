import React from "react";

import { ACTIVITY_KINDS } from "../../api/activity";
import { paths } from "../../app/paths";
import { Mono } from "../../ui/Mono";
import { spendWords } from "../../ui/Spend";
import { formatTook, humanize, plural, shortSha } from "../../ui/format";
import { FOREMAN, landedMerge, mergedByHand, stepEvent, userName } from "./activityWords";
import { makerWords } from "./words";

const K = ACTIVITY_KINDS;

/** Who did it: Foreman, the manager, an agent by its role, or the person. */
export function actorWords(actor) {
  if (!actor || actor === "foreman") return FOREMAN;
  if (actor === "manager") return "Manager";
  return makerWords(userName(actor));
}

const said = (words, tone = "idle") => ({ words, tone });

/** Unblocked. The reason on its record is the one the block had, not one for unblocking; the manager in charge says why it did. */
const unblocked = (words, item) => said(item.detail && item.actor !== "Manager" ? `${words}, was blocked` : words);

const ofCommit = (words, item) => (
  <>
    {words} <Mono>{shortSha(item.commit_sha)}</Mono>
  </>
);

const holds = (item) => (item.sprint_id ? "Sprint" : "Workspace");

// What happened, in words of its own: what it happened to and why follow them.
const EVENTS = {
  [K.sprintStarted]: () => said("Sprint started"),
  [K.sprintFinished]: (item) => finishedEvent(item),
  [K.planProposed]: () => said("Plan proposed"),
  [K.planConfirmed]: () => said("Plan confirmed"),
  [K.engineStarted]: () => said("Worker started"),
  [K.engineStopped]: () => said("Worker stopped"),
  [K.engineLost]: () => said("Worker died", "failed"),
  [K.enginePaused]: () => said("Worker paused"),
  [K.engineResumed]: () => said("Worker resumed"),
  [K.workPaused]: (item) => said(`${holds(item)} paused`),
  [K.workStopped]: (item) => said(`${holds(item)} stopped`),
  [K.workResumed]: (item) => said(`${holds(item)} resumed`),
  [K.workBlocked]: (item) => said(`${holds(item)} blocked`, "failed"),
  [K.workUnblocked]: (item) => unblocked(`${holds(item)} unblocked`, item),
  [K.taskFiled]: () => said("Filed"),
  [K.taskAccepted]: () => said("Accepted"),
  [K.taskDeclined]: () => said("Declined"),
  [K.taskBlocked]: () => said("Blocked", "failed"),
  [K.taskUnblocked]: (item) => unblocked("Unblocked", item),
  [K.taskReopened]: () => said("Reopened"),
  [K.taskCancelled]: () => said("Cancelled"),
  [K.taskCompleted]: () => said("Closed by hand"),
  [K.mergeCorrected]: () => said("Recorded merge corrected"),
  [K.frozenAccepted]: () => said("Frozen change accepted"),
  [K.gateReleased]: () => said("Released from its gate"),
  [K.findingReported]: () => said("Finding reported"),
  [K.findingAccepted]: () => said("Finding accepted"),
  [K.findingDeclined]: () => said("Finding declined"),
  [K.findingDuplicate]: () => said("Finding marked a duplicate"),
  [K.findingUndone]: () => said("Decision on the finding undone"),
  [K.mandateGiven]: () => said("Manager put in charge"),
  [K.mandateChanged]: () => said("What the manager may do changed"),
  [K.mandateEnded]: () => said("Manager no longer in charge"),
  [K.ciFailed]: (item) => said(ofCommit("CI failed at", item), "failed"),
  [K.ciPassedAgain]: (item) => said(ofCommit("CI passed again at", item)),
  [K.ciPutAside]: (item) => said(ofCommit("CI put aside at", item)),
  [K.decidedOrder]: () => said("Order changed"),
  [K.decidedBlock]: () => said("Blocked", "failed"),
  [K.decidedUnblock]: () => said("Unblocked"),
  [K.decidedSendBack]: () => said("Sent back", "attention"),
  [K.decidedAnswer]: () => said("Answered"),
  [K.decidedPlan]: () => said("Planned into the sprint"),
  [K.decidedFile]: () => said("Filed"),
};

/** What a run of a step did, as Activity says it: "Develop started", "Tests passed", "Merged as 7c814c0". */
function runWords(item) {
  const step = humanize(item.step || "step");
  if (item.status === "running") return said(`${step} started`);
  if (item.commit_sha && landedMerge(item)) {
    return said(
      <>
        {mergedByHand(item) ? "Merged by hand as" : "Merged as"} <Mono>{shortSha(item.commit_sha)}</Mono>
      </>,
    );
  }
  const { word, tone, why } = stepEvent({ ...item, outcome_detail: item.detail });
  const words = word === "Failed" || word === "Stopped" ? `${step} ${word.toLowerCase()}` : word === "Asked a question" ? "Asked" : word;
  return { words, tone, why };
}

/** A sprint that finished, with the commit its tag marks, or why it has none (ADR-0036). */
function finishedEvent({ checkpoint }) {
  if (checkpoint?.problem) return { ...said("Sprint finished, not tagged", "failed"), why: checkpoint.problem };
  if (!checkpoint?.tag) return said("Sprint finished");
  return said(
    <>
      Sprint finished, tagged at <Mono>{shortSha(checkpoint.sha)}</Mono>
    </>,
  );
}

/** What a step took and cost, or the whole task where it merged: "41 min, $6.30". Seconds are for a step of under a minute. */
function figuresOf(item) {
  if (item.source !== "run" || item.status === "running") return "";
  return [formatTook(item.duration_ms), spendWords(item.cost_usd, 0, "row")].filter(Boolean).join(", ");
}

/** What it is about, and the page of that: a task, a finding or a sprint; the worker and the workspace have none. */
function aboutOf(item) {
  if (item.task_id) {
    const href = item.source === "run" ? paths.taskRun(item.task_id, item.id) : paths.task(item.task_id);
    return { key: item.task_key, title: item.task_title, href };
  }
  if (item.finding_key) {
    return { key: item.finding_key, title: item.finding_title, href: paths.projectFindings(item.project_id, { finding: item.finding_key }) };
  }
  if (item.sprint_id) return { key: "", title: item.sprint_title, href: paths.sprint(item.sprint_id) };
  return { key: "", title: item.sprint_title ?? "", href: null };
}

/** A text as one line, without the marks of its headings, its lists and its emphasis: a review's reason has them. */
const oneLine = (text) =>
  String(text ?? "")
    .replace(/^\s*(?:#{1,6}|[-*+])\s+/gm, "")
    .replace(/\*\*|`/g, "")
    .replace(/\s+/g, " ")
    .trim();

/**
 * An item of the activity as a row: `{ at, project, key, words, tone, why,
 * title, href, detail, by, byTitle }`. `why` is the reason given (a review's, a
 * person's, a failure's) or what was asked.
 */
export function describeActivity(item) {
  const { words, tone, why } =
    item.source === "run" ? runWords(item) : { why: item.detail, ...(EVENTS[item.kind]?.(item) ?? said(humanize(String(item.kind).replace(/^human\./, "")))) };
  return {
    at: item.at,
    project: item.project_name,
    ...aboutOf(item),
    words,
    tone,
    why: oneLine(why),
    detail: item.kind === K.sprintFinished && Number.isFinite(item.merged_count) ? `${plural(item.merged_count, "task")} merged` : figuresOf(item),
    by: item.on_behalf_of ? `${actorWords(item.actor)}, for ${userName(item.on_behalf_of)}` : actorWords(item.actor),
    byTitle: item.source === "run" ? item.model : item.on_behalf_of ? `Decided by the manager in charge, under mandate ${item.mandate_id}` : null,
  };
}

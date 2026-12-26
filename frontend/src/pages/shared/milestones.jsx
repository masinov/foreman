import React from "react";

import { MILESTONE_KINDS } from "../../api/milestones";
import { paths } from "../../app/paths";
import { Mono } from "../../ui/Mono";
import { formatWhen, plural, shortSha } from "../../ui/format";
import { ActivityDays, ActivityTable } from "./ActivityTable";
import { userName } from "./activityWords";

const K = MILESTONE_KINDS;

// What happened, per kind: the phrase, its colour, and why when there is one.
const EVENTS = {
  [K.sprintStarted]: () => ({ word: "Started", tone: "idle" }),
  [K.sprintFinished]: (m) => finishedEvent(m),
  [K.planConfirmed]: (m) => ({ word: "Plan confirmed", tone: "idle", why: m.detail || "" }),
  [K.engineStarted]: () => ({ word: "Started", tone: "idle" }),
  [K.engineStopped]: () => ({ word: "Stopped", tone: "idle" }),
  [K.engineLost]: () => ({
    word: "Died",
    tone: "failed",
    why: "It stopped without a word: killed, crashed, or the machine went down. Whatever it was doing stopped there.",
  }),
  [K.enginePaused]: () => ({ word: "Paused", tone: "idle" }),
  [K.engineResumed]: () => ({ word: "Resumed", tone: "idle" }),
  [K.workPaused]: () => ({ word: "Paused", tone: "idle" }),
  [K.workStopped]: () => ({ word: "Stopped", tone: "idle" }),
  [K.workResumed]: () => ({ word: "Resumed", tone: "idle" }),
  [K.workBlocked]: (m) => ({ word: "Blocked", tone: "failed", why: m.detail || "" }),
  [K.workUnblocked]: () => ({ word: "Unblocked", tone: "idle" }),
};

/**
 * A finished sprint: "Finished", or "Finished, not tagged" when its tag could
 * not be made (spec 6.4, ADR-0036). On hover, how many tasks it merged and its
 * tag ("3 tasks merged, tagged checkpoint-20261120-sprint-2 at 6f79f4a") or
 * why there is none. A sprint finished before tagging existed says only what
 * it merged. `said` is the same for the row itself, without the tag's name.
 */
function finishedEvent(m) {
  const merged = m.merged_count === null || m.merged_count === undefined ? "" : `${plural(m.merged_count, "task")} merged`;
  const checkpoint = m.checkpoint ?? null;
  const said = (more) => [merged, more].filter(Boolean).join(", ");
  if (checkpoint?.problem) {
    return { word: "Finished, not tagged", tone: "failed", why: said(`not tagged: ${checkpoint.problem}`) };
  }
  const tagged = checkpoint?.tag ? `tagged ${checkpoint.tag} at ${shortSha(checkpoint.sha)}` : "";
  return {
    word: "Finished",
    tone: "passed",
    why: said(tagged),
    said: checkpoint?.tag ? (
      <>
        {said("tagged at")} <Mono>{shortSha(checkpoint.sha)}</Mono>
      </>
    ) : (
      merged
    ),
  };
}

// The worker's own milestones (ADR-0043: the program that runs the work).
const isEngine = (m) => String(m.kind).startsWith("engine_");

/** What a milestone is about: a sprint by its whole title, the worker or the workspace. */
const aboutOf = (m) => (isEngine(m) ? "Worker" : m.sprint_title || m.sprint_id || "Workspace");

const eventOf = (m) => (EVENTS[m.kind] ?? (() => ({ word: m.kind, tone: "idle" })))(m);

/** A milestone as a row of the activity table: what happened, and to what. */
export function describeMilestone(m) {
  return {
    at: m.at,
    project: m.project_name,
    subject: { title: aboutOf(m) },
    event: eventOf(m),
    by: m.actor ? userName(m.actor) : "",
    href: !isEngine(m) && m.sprint_id ? paths.sprint(m.sprint_id) : null,
  };
}

/** The same row where the list has the page to itself: what the tag marks, or why, follows the title. */
function describeWhole(m) {
  const row = describeMilestone(m);
  return { ...row, subject: { ...row.subject, said: row.event.said ?? row.event.why } };
}

/**
 * A milestone in a few words, for the workspace's Last change: "Finished: Sprint 2:
 * the runner", "Worker stopped", "Workspace blocked". What happened comes first,
 * so that a long title is what is cut.
 */
export function milestoneSentence(m) {
  const { word } = eventOf(m);
  const about = aboutOf(m);
  return isEngine(m) || about === "Workspace" ? `${about} ${word.toLowerCase()}` : `${word}: ${about}`;
}

const TABLE = {
  eventFirst: true,
  subjectHeader: "About",
  rowKey: (m) => `${m.kind}:${m.at}:${m.project_id}:${m.sprint_id ?? ""}`,
};

/** The latest milestones across projects, newest first, each with its day. */
export function MilestoneTable(props) {
  return <ActivityTable {...TABLE} describe={describeMilestone} when={formatWhen} {...props} />;
}

/** A project's milestones, newest first, a day at a time. */
export function MilestoneDays({ caption, items }) {
  return <ActivityDays {...TABLE} caption={caption} items={items} describe={describeWhole} />;
}

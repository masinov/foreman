import { UNDECIDED_FINDING_STATES } from "../../api/findings";
import { humanize } from "../../ui/format";
import { makerWords } from "./words";

// Colour only while it waits for a person: a decided one is quiet whatever it was.
const SEVERITY_TONES = { S1: "failed", S2: "attention" };

/** What a person is asked to decide first: Needs you names only these. */
export const isUrgent = (finding) => finding.severity === "S1" || finding.severity === "S2";

export const isUndecided = (finding) => UNDECIDED_FINDING_STATES.has(finding.state);

/** What a decision may be taken on: a duplicate has one, whatever the state it takes from the finding it repeats. */
export const isDecidable = (finding) => isUndecided(finding) && finding.decision !== "duplicate";

export const severityTone = (finding) => (isUndecided(finding) && SEVERITY_TONES[finding.severity]) || "idle";

export const stateTone = (finding) => (finding.state === "being_fixed" ? "running" : severityTone(finding));

export const stateWords = (finding) => humanize(finding.state_words);

/** Its severity and its state, where both are said at once: "S3, open". */
export const severityAndState = (finding) => `${finding.severity}, ${(finding.state_words || humanize(finding.state)).toLowerCase()}`;

/** Who reported it, or saw it again: a role, or the person. */
export const reporter = (entry) => makerWords(entry.reported_by || entry.source, { agent: entry.source !== "person" });

/** Whether its detail says its title again: a review's is the start of the text, cut at some length. */
export function titleIsInDetail(finding) {
  const start = finding.title.replace(/(…|\.\.\.)$/, "").trim();
  return Boolean(finding.detail?.trim().startsWith(start));
}

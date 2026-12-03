import { formatDay, shortSha } from "../../ui/format";
import { userName } from "./activityWords";

// How a done task left its workflow, from the API's `finished`: merged by
// Foreman, merged by a person by hand (`foreman task done --merged`), or
// closed by a person without a merge Foreman knows of. The task's Details,
// the sprint's list and its board say it in these words.

/**
 * A done task a person finished, in words: `{ how, who, sentence }`, or null
 * when Foreman finished it (or it is not done). `how` is "merged by hand" or
 * "closed by hand"; `who` the person; `sentence` the whole of it, with the
 * day and the commit: "Merged by hand by ada on 3 Dec as b8c0097."
 */
export function finishedByHand(task) {
  const finished = task?.finished;
  if (!finished || (finished.how !== "merged_by_hand" && finished.how !== "closed_by_hand")) return null;
  const merged = finished.how === "merged_by_hand";
  const how = merged ? "merged by hand" : "closed by hand";
  const who = finished.by ? userName(finished.by) : "";
  const day = formatDay(finished.at);
  const sha = merged ? shortSha(finished.sha) : "";
  const sentence = [
    merged ? "Merged by hand" : "Closed by hand",
    who ? `by ${who}` : "",
    day ? `on ${day}` : "",
    sha ? `as ${sha}` : "",
  ]
    .filter(Boolean)
    .join(" ");
  return { how, who, sha, sentence: merged ? `${sentence}.` : `${sentence}, not checked by Foreman.` };
}

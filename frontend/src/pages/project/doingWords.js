import { humanize } from "../../ui/format";
import { ENGINE_STATES } from "../../api/workspace";
import { resourceWait, upperFirst } from "../shared/resourceWords";

/** The first line of an agent's words, without the marks they are formatted with. */
function firstLine(text) {
  const line = String(text ?? "").split("\n").find((part) => part.trim()) ?? "";
  return line.replace(/[`*#]/g, "").trim();
}

/** What a running step did last: "editing src/tickets/layout.ts", or the agent's own words. */
function lastWords(last) {
  if (!last) return "";
  return last.path ? `editing ${last.path}` : firstLine(last.text);
}

/** Why a task under way runs nothing. */
function waitsWords(task, engine) {
  if (task.awaiting_human_gate) return "waits for approval";
  if (task.blocked_kind === "question") return "asked a question";
  if (task.status === "blocked") return task.blocked_reason ? `blocked: ${firstLine(task.blocked_reason)}` : "blocked";
  if (task.hold) return firstLine(task.hold.reason);
  const wait = resourceWait(task.waits_for_resources);
  if (wait) return wait.text;
  const other = engine?.state === ENGINE_STATES.running && engine.task_id !== task.id ? engine.task_key : "";
  return other ? `after ${other}` : "";
}

/** A task's second line on the Overview: its step, and what that does now or waits for. */
export function doingWords(task, engine = null) {
  const step = task.workflow_current_step ? humanize(task.workflow_current_step) : "";
  const now = task.running ? lastWords(task.running.last) : waitsWords(task, engine);
  return upperFirst([step, now].filter(Boolean).join(", "));
}

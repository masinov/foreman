import { humanize } from "../../ui/format";
import { whenSet } from "../shared/workWords";

// A spent usage window in plain words (ADR-0051): the backend by its name,
// when the worker tries it again, and the steps that wait for it.

const BACKEND_NAMES = { claude_code: "Claude Code", codex: "Codex", agy: "Antigravity (agy)" };

/** What the worker records when the spent window named no backend. */
export const EVERY_BACKEND = "every backend";

/** "Claude Code", "Codex", "Antigravity (agy)", "Every backend", or the name as recorded. */
export function backendName(backend) {
  if (backend === EVERY_BACKEND) return "Every backend";
  return BACKEND_NAMES[backend] ?? backend;
}

/**
 * `{ text, steps, detail, backendName, backend }` for one wait: `text` is
 * "Codex usage limit · until 14:30", `steps` "Waiting: FOR-13 Develop,
 * FOR-14 Review" (or that none waits now), `detail` what the backend said.
 * `backend` is what a Try again names: none for a wait on every backend.
 */
export function usageWaitWords(wait, now = new Date()) {
  const name = backendName(wait.backend);
  const until = whenSet(wait.until, now);
  const steps = wait.steps ?? [];
  return {
    text: [`${name} usage limit`, until ? `until ${until}` : ""].filter(Boolean).join(" · "),
    steps: steps.length
      ? `Waiting: ${steps.map((step) => `${step.task_key || step.task_id} ${humanize(step.step)}`).join(", ")}`
      : "No step waits for it now",
    detail: wait.detail || "",
    backendName: name,
    backend: wait.backend === EVERY_BACKEND ? null : wait.backend,
  };
}

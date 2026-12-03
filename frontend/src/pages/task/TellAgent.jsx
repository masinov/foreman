import React, { useEffect, useId, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { sendGuidance } from "../../api/tasks";
import { Button } from "../../ui/Button";
import { formatDayTime, humanize } from "../../ui/format";
import { useNotice } from "../../ui/Toast";

/** A step an agent is doing right now. */
export const agentAtWork = (run) => run.status === "running" && !String(run.role_id || "").startsWith("_builtin:");

/** Whether an agent step has been given a note, in words. */
export function noteState(note) {
  if (!note.delivered) return { tone: "attention", word: "Waiting for the developer's next step" };
  const step = note.delivered_step ? humanize(note.delivered_step).toLowerCase() : "";
  const when = formatDayTime(note.delivered_at);
  return { tone: "passed", word: ["Read by the agent", step ? `at ${step}` : "", when ? `on ${when}` : ""].filter(Boolean).join(" ") };
}

// What was typed and not yet sent, by task: switching to another task and
// back (or leaving the page) does not lose it. Cleared when it is sent.
const drafts = new Map();

/** Forget every unsent draft (for tests). */
export function clearDrafts() {
  drafts.clear();
}

/**
 * The one place to tell a task's agent something: the bottom of the
 * conversation with it, in the task's side bar.
 *
 * Notes are queued safely for the next agent step without cutting a running
 * step (Stop beside the task title handles cutting a run).
 */
export function TellAgent({ task, running, onSent }) {
  const client = useApiClient();
  const fieldId = useId();
  const [text, setText] = useState(() => drafts.get(task.id) ?? "");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useNotice();

  useEffect(() => {
    setText(drafts.get(task.id) ?? "");
    setNotice(null);
  }, [task.id, setNotice]);

  async function send() {
    if (!text.trim()) {
      setNotice({ error: true, text: "Write what to tell it first." });
      return;
    }
    setBusy(true);
    setNotice(null);
    try {
      const result = await sendGuidance(client, task.id, text.trim());
      drafts.delete(task.id);
      setText("");
      setNotice({ error: false, text: result?.message || "Recorded." });
      onSent?.();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="guidance tell-agent"
      aria-label="Tell the agent"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
      noValidate
    >
      <label className="field__label" htmlFor={fieldId}>
        {running ? `Tell the agent (${humanize(running.step)} is running)` : "Tell the agent"}
      </label>
      <textarea
        id={fieldId}
        className="field__input field__input--multiline"
        rows={2}
        value={text}
        onChange={(event) => {
          const next = event.target.value;
          if (next) drafts.set(task.id, next);
          else drafts.delete(task.id);
          setText(next);
          if (notice) setNotice(null);
        }}
      />
      <span className="field__hint">The developer reads this on its next step.</span>
      <div className="guidance__actions">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save for next step"}
        </Button>
        {notice ? (
          <span className="notice notice--error" role="alert">
            {notice.text}
          </span>
        ) : null}
      </div>
    </form>
  );
}

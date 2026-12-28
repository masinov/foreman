import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { sendGuidance } from "../../api/tasks";
import { Button } from "../../ui/Button";
import { formatWhen, humanize } from "../../ui/format";
import { Field } from "../../ui/Field";
import { useNotice } from "../../ui/Toast";

/** A step an agent is doing right now. */
export const agentAtWork = (run) => run.status === "running" && !String(run.role_id || "").startsWith("_builtin:");

/** Whether an agent step has been given a note, in words. Nothing in it needs a person: it waits, or it is done. */
export function noteState(note) {
  if (!note.delivered) return "Waiting for the developer's next step";
  const step = note.delivered_step ? humanize(note.delivered_step).toLowerCase() : "";
  const when = formatWhen(note.delivered_at);
  return `${["Read by the agent", step ? `at ${step}` : ""].filter(Boolean).join(" ")}${when ? `, ${when}` : ""}`;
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
      className="tell-agent"
      aria-label="Tell the agent"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
      noValidate
    >
      <div className="composer">
        {/* The bar's head shows what is running; the label says it where the field is read alone. */}
        <Field
          label={running ? `Tell the agent (${humanize(running.step)} is running)` : "Tell the agent"}
          hideLabel
          multiline
          rows={2}
          placeholder="Tell the agent something for its next step"
          value={text}
          onChange={(event) => {
            const next = event.target.value;
            if (next) drafts.set(task.id, next);
            else drafts.delete(task.id);
            setText(next);
            if (notice) setNotice(null);
          }}
        />
        <div className="manager__actions">
          <div className="manager__send">
            <Button type="submit" small disabled={busy}>
              {busy ? "Saving…" : "Save for next step"}
            </Button>
          </div>
        </div>
      </div>
      {notice ? (
        <span className="manager__failure" role="alert">
          {notice.text}
        </span>
      ) : null}
    </form>
  );
}

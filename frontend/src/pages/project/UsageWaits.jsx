import React from "react";

import { retryBackend } from "../../api/engine";
import { Button } from "../../ui/Button";
import { StatusDot } from "../../ui/StatusDot";
import { useHoldAction } from "../shared/useHoldAction";
import { usageWaitWords } from "./usageWaitWords";

/**
 * The spent usage windows the project's worker waits for (ADR-0051), one
 * line each: which backend, until when, and which steps wait for it. Steps
 * of other backends, and Foreman's own steps, go on meanwhile. "Try again"
 * asks the worker to try the backend now, as `foreman engine retry` does;
 * the line goes when the worker has lifted the wait.
 */
export function UsageWaits({ projectId, waits, onChanged }) {
  if (!waits?.length) return null;
  return (
    <ul className="usage-waits" aria-label="Usage limits">
      {waits.map((wait) => (
        <UsageWait key={wait.backend} projectId={projectId} wait={wait} onChanged={onChanged} />
      ))}
    </ul>
  );
}

function UsageWait({ projectId, wait, onChanged }) {
  const { pending, notice, act } = useHoldAction({ onChanged });
  const { text, steps, detail, backendName, backend } = usageWaitWords(wait);
  return (
    <li className="usage-waits__wait">
      <span className="usage-waits__text" title={detail || undefined}>
        <StatusDot tone="attention">{text}</StatusDot>
      </span>
      <span className="usage-waits__steps">{steps}</span>
      <Button
        disabled={pending !== null}
        onClick={() =>
          act(
            "retry",
            (client) => retryBackend(client, projectId, backend),
            () => `Asked the worker to try ${backendName} again.`,
          )
        }
      >
        {pending ? "Asking…" : "Try again"}
      </Button>
      {notice ? (
        <p className="notice notice--error hold-controls__notice" role="alert">
          {notice}
        </p>
      ) : null}
    </li>
  );
}

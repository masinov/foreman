import React from "react";

const TONES = new Set(["running", "passed", "failed", "attention", "idle"]);

/**
 * A status is a word in its colour: blue for what runs, amber for what needs
 * a person, red for what failed or is blocked, quiet for what waits or is
 * done. Never a pill, never an icon. `dot` puts a dot before it, in the top
 * bar's Work line only, where there is no column to say it: the dot then has
 * the colour and the words are plain text.
 */
export function Status({ tone = "idle", dot = false, children, className = "" }) {
  const resolved = TONES.has(tone) ? tone : "idle";
  return (
    <span className={["status", `status--${resolved}`, dot ? "status--dot" : "", className].filter(Boolean).join(" ")}>
      {dot ? <span className="status__dot" aria-hidden="true" /> : null}
      <span className="status__word">{children}</span>
    </span>
  );
}

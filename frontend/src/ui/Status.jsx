import React from "react";

const TONES = new Set(["running", "passed", "failed", "attention", "idle"]);

/**
 * A status is a word in its colour: blue for what runs, red for what failed or
 * is blocked, the strong text for what a person should look at (`attention`),
 * quiet for what waits or is done. Never a pill, an icon or a dot.
 */
export function Status({ tone = "idle", children, className = "" }) {
  const resolved = TONES.has(tone) ? tone : "idle";
  return (
    <span className={["status", `status--${resolved}`, className].filter(Boolean).join(" ")}>
      <span className="status__word">{children}</span>
    </span>
  );
}

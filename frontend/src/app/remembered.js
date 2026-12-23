import { useCallback, useState } from "react";

// What this browser remembers of how a person left the dashboard: which side
// bars are open, whether the bar is hidden, the project last looked at.

function defaultStorage() {
  try {
    return globalThis.localStorage || null;
  } catch {
    return null;
  }
}

export function readRemembered(key, storage = defaultStorage()) {
  try {
    return storage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

export function writeRemembered(key, value, storage = defaultStorage()) {
  try {
    storage?.setItem(key, value);
  } catch {
    // Storage may be full or blocked; the choice still holds for this visit.
  }
}

/** `[flag, setFlag]` for a yes or no remembered under `key`: no until it is said. */
export function useRememberedFlag(key) {
  const [flag, setFlagState] = useState(() => readRemembered(key) === "true");
  const setFlag = useCallback(
    (next) => {
      setFlagState((previous) => {
        const value = typeof next === "function" ? next(previous) : next;
        writeRemembered(key, value ? "true" : "false");
        return value;
      });
    },
    [key],
  );
  return [flag, setFlag];
}

import { useMemo } from "react";

import { decider, SETTING_OF_GATE } from "./settingsWords";

/**
 * Who answers each gate a setting decides, by its policy, from a project's
 * effective settings. One object for as long as the settings are the same, so a
 * drawing is not laid out again.
 */
export function useGateDeciders(effective) {
  return useMemo(
    () =>
      effective
        ? Object.fromEntries(Object.keys(SETTING_OF_GATE).map((policy) => [policy, effective[policy] ? decider(effective[policy]) : undefined]))
        : {},
    [effective],
  );
}

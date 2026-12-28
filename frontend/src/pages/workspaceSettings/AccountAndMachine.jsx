import React from "react";

import { getMachine, getSession } from "../../api/access";
import { useResource } from "../../api/useResource";
import { Mono } from "../../ui/Mono";
import { ReadOnlyRow, SettingsColumns, SettingsSection } from "../settings/SettingRow";

/** Who is signed in on this browser, and beside it where Foreman keeps its data and what is running. */
export function AccountAndMachine() {
  const session = useResource(["session"], getSession);
  const machine = useResource(["machine"], getMachine);
  return (
    <SettingsColumns>
      <SettingsSection id="account-title" title="Your account" error={session.error}>
        {session.data ? (
          <>
            <ReadOnlyRow label="Signed in as">
              {session.data.name} <span className="quiet">{session.data.login}</span>
            </ReadOnlyRow>
            <ReadOnlyRow label="Administrator">{session.data.is_administrator ? "Yes" : "No"}</ReadOnlyRow>
            {session.data.identity_provider ? (
              <ReadOnlyRow label="Identity provider">{session.data.identity_provider.name}</ReadOnlyRow>
            ) : null}
          </>
        ) : null}
      </SettingsSection>
      <SettingsSection id="machine-title" title="This machine" error={machine.error}>
        {machine.data ? (
          <>
            <ReadOnlyRow label="Database">
              <Mono>{machine.data.database_path}</Mono>
            </ReadOnlyRow>
            <ReadOnlyRow label="Foreman version">{machine.data.version}</ReadOnlyRow>
            <ReadOnlyRow label="Dashboard address">
              <Mono>{machine.data.address}</Mono>
            </ReadOnlyRow>
          </>
        ) : null}
      </SettingsSection>
    </SettingsColumns>
  );
}

import React from "react";

import { getMachine } from "../../api/access";
import { useResource } from "../../api/useResource";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { ReadOnlyRow } from "../settings/SettingRow";

/** This machine: where Foreman keeps its data and what is running. */
export function MachineSection() {
  const machine = useResource(["machine"], getMachine);
  return (
    <Section beside id="machine-title" title="This machine" note="Where Foreman keeps its data, and what is running.">
      {machine.error ? (
        <p className="notice notice--error" role="alert">
          {machine.error}
        </p>
      ) : null}
      {machine.data ? (
        <dl className="settings-section__rows">
          <ReadOnlyRow label="Database">
            <Mono>{machine.data.database_path}</Mono>
          </ReadOnlyRow>
          <ReadOnlyRow label="Foreman version">
            {machine.data.version}
          </ReadOnlyRow>
          <ReadOnlyRow label="Dashboard address">
            <Mono>{machine.data.address}</Mono>
          </ReadOnlyRow>
        </dl>
      ) : null}
    </Section>
  );
}

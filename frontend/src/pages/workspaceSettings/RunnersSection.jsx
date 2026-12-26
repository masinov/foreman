import React from "react";

import { listRunners } from "../../api/access";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";

function Models({ runner }) {
  if (runner.models.length === 0) return <span className="settings-block__aside">None named</span>;
  return (
    <>
      {runner.models.map((model, index) => (
        <React.Fragment key={model}>
          {index > 0 ? ", " : null}
          <span>{model}</span>
        </React.Fragment>
      ))}
    </>
  );
}

/** Runners: the programs that run agents, as the server finds them. */
export function RunnersSection() {
  const runners = useResource(["runners"], listRunners);
  const placeholder = useDelayedFlag(runners.loading && !runners.data);
  return (
    <Section id="runners-title" title="Runners">
      {runners.error ? (
        <p className="notice notice--error" role="alert">
          {runners.error}
        </p>
      ) : null}
      {runners.data || placeholder ? (
        <Table
          caption="Runners"
          rows={runners.data ?? []}
          placeholderRows={placeholder ? 2 : null}
          columns={[
            { key: "name", header: "Runner", render: (runner) => runner.name },
            {
              key: "found",
              header: "On this machine",
              render: (runner) =>
                runner.found ? (
                  <>
                    <span className="tone-passed">Found</span>
                    <span className="settings-block__aside"> · </span>
                    <Mono quiet>{runner.path}</Mono>
                  </>
                ) : (
                  <>
                    <span className="tone-attention">Not found</span>
                    <span className="settings-block__aside"> · no {runner.executable} on the path</span>
                  </>
                ),
            },
            { key: "models", header: "Models roles ask for", render: (runner) => <Models runner={runner} /> },
          ]}
        />
      ) : null}
    </Section>
  );
}

import React from "react";

import { listRunners } from "../../api/access";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";

function Models({ runner }) {
  if (runner.models.length === 0) return <span className="quiet">None named</span>;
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
    <Section beside id="runners-title" title="Runners" note="The programs that run agents, as Foreman finds them.">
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
              className: "secondary",
              render: (runner) =>
                runner.found ? (
                  <>
                    <span>Found</span> <span className="quiet">at</span>{" "}
                    <Mono quiet>{runner.path}</Mono>
                  </>
                ) : (
                  <>
                    <span className="tone-attention">Not found</span>
                    <span className="quiet">, no {runner.executable} on the path</span>
                  </>
                ),
            },
            { key: "models", header: "Models roles ask for", phone: "labelled", className: "secondary", render: (runner) => <Models runner={runner} /> },
          ]}
        />
      ) : null}
    </Section>
  );
}

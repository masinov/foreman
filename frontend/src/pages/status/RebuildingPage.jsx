import React from "react";

import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { TitleBlock } from "../../ui/TitleBlock";
import { Mono } from "../../ui/Mono";

import "../../styles/status.css";

/**
 * The one page every route without a rebuilt page renders. It says the page
 * is not built yet and, where the route names one, the commands that do the
 * same job in a terminal. It links nowhere and does not imitate the page that
 * will be here.
 */
export function RebuildingPage({ route, params }) {
  const commands = route.cli ? route.cli(params) : [];
  return (
    <Page>
      <TitleBlock
        title="This page is not built yet"
        sub={`${route.title} is part of the dashboard rebuild and is not here yet.${
          commands.length > 0 ? " In a terminal, the same job is done with:" : ""
        }`}
      />
      {commands.length > 0 ? (
        <Section>
        <ul className="status-page__commands" aria-label="Commands">
          {commands.map((command) => (
            <li key={command}>
              <Mono>{command}</Mono>
            </li>
          ))}
        </ul>
        </Section>
      ) : null}
    </Page>
  );
}

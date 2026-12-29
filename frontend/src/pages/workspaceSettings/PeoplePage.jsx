import React from "react";

import { Page } from "../../ui/Page";
import { PageHead } from "../../ui/PageHead";
import { Section } from "../../ui/Section";
import { getSession } from "../../api/access";
import { useResource } from "../../api/useResource";
import { Accounts } from "./Accounts";

import "../../styles/settings.css";
import "../../styles/workspaceSettings.css";

/**
 * /dashboard/people: the accounts of the server, an administrator's to manage
 * (ADR-0050). Anyone else has no node for it in the bar; at its address they
 * are told so, and the accounts are not asked for.
 */
export function PeoplePage() {
  const session = useResource(["session"], getSession);
  return (
    <Page className="workspace-settings">
      {session.data?.is_administrator ? <Accounts /> : <PageHead title="People" />}
      {session.data && !session.data.is_administrator ? (
        <Section label="People">
          <p className="empty">Only an administrator sees and manages the accounts.</p>
        </Section>
      ) : null}
      {session.error ? (
        <p className="notice notice--error" role="alert">
          {session.error}
        </p>
      ) : null}
    </Page>
  );
}

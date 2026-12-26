import React from "react";

import { Page } from "../../ui/Page";
import { TitleBlock } from "../../ui/TitleBlock";
import { getSession } from "../../api/access";
import { useResource } from "../../api/useResource";
import { PeopleSection } from "./PeopleSection";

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
      <TitleBlock title="People" />
      {session.data?.is_administrator ? <PeopleSection /> : null}
      {session.data && !session.data.is_administrator ? (
        <p className="empty">Only an administrator sees and manages the accounts. The people of a project are in its settings.</p>
      ) : null}
      {session.error ? (
        <p className="notice notice--error" role="alert">
          {session.error}
        </p>
      ) : null}
    </Page>
  );
}

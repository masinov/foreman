import React from "react";

import { Page } from "../../ui/Page";
import { TitleBlock } from "../../ui/TitleBlock";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";

import "../../styles/status.css";

/** A project's address that names no project the person can see. */
export function NoProjectPage({ projectId }) {
  return (
    <Page>
      <TitleBlock
        title={`There is no project ${projectId}`}
        sub={
          <>
            It may have been removed, or the address is wrong.{" "}
            <Link className="status-page__link" href={paths.workspace()}>
              Go to the workspace
            </Link>
          </>
        }
      />
    </Page>
  );
}

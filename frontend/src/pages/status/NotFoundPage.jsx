import React from "react";

import { Page } from "../../ui/Page";
import { TitleBlock } from "../../ui/TitleBlock";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";

import "../../styles/status.css";

export function NotFoundPage() {
  return (
    <Page>
      <TitleBlock
        title="Nothing is at this address"
        sub={
          <>
            The link may be mistyped, or the page may have moved.{" "}
            <Link className="status-page__link" href={paths.workspace()}>
              Go to the workspace
            </Link>
          </>
        }
      />
    </Page>
  );
}

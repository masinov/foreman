import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";

import "../../styles/status.css";

/** A project's address that names no project the person can see. */
export function NoProjectPage({ projectId }) {
  return (
    <div className="status-page">
      <h1 className="page-title">There is no project {projectId}</h1>
      <p className="status-page__text">
        It may have been removed, or the address is wrong.{" "}
        <Link className="status-page__link" href={paths.workspace()}>
          Go to the workspace
        </Link>
      </p>
    </div>
  );
}

import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { CentredCard } from "../../ui/CentredCard";

/** An address that leads to nothing the person can see: what is so, why it may be, and the way out. */
export function NothingHere({ title, children }) {
  return (
    <CentredCard title={title}>
      <p className="centred-card__text">{children}</p>
      <Link className="button button--primary centred-card__submit" href={paths.workspace()}>
        Go to the workspace
      </Link>
    </CentredCard>
  );
}

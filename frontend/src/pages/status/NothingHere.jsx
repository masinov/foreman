import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { CentredCard } from "../../ui/CentredCard";

/**
 * A page with nothing to show: what is so (`title`), what went wrong
 * (`children`, when something did) and the way out. `first` is a button to
 * press before leaving.
 */
export function NothingHere({ title, first = null, href = paths.workspace(), back = "Go to the workspace", children = null }) {
  const out = (
    <Link className={first ? "button button--ordinary" : "button button--primary centred-card__submit"} href={href}>
      {back}
    </Link>
  );
  return (
    <CentredCard title={title}>
      {children ? (
        <p className="centred-card__text" role="alert">
          {children}
        </p>
      ) : null}
      {first ? (
        <div className="centred-card__actions">
          {first}
          {out}
        </div>
      ) : (
        out
      )}
    </CentredCard>
  );
}

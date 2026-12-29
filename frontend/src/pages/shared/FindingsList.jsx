import React, { useState } from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { severityAndState, severityTone } from "./findingWords";

// How many stand beside the page's own work before "Show all".
export const FINDINGS_SHOWN = 5;

/**
 * Findings beside a sprint or a task, in its details column: what each found, up to three
 * lines of it, and under it, small, its key, its weight and its state
 * (docs/design/look/02-sprint.html). Anywhere on one opens it on the Findings
 * page, which has the rest of its words.
 */
export function FindingsList({ projectId, findings }) {
  const [all, setAll] = useState(false);
  return (
    <>
      <ul className="aside-list">
        {(all ? findings : findings.slice(0, FINDINGS_SHOWN)).map((finding) => (
          <li key={finding.id} className="finding-item">
            <Link className="row-link finding-item__title" href={paths.projectFindings(projectId, { finding: finding.finding_key })} title={finding.title}>
              {finding.title}
            </Link>
            <p className="cell-under">
              <span className="figures">{finding.finding_key}</span>, <span className={`tone-${severityTone(finding)}`}>{severityAndState(finding)}</span>
            </p>
          </li>
        ))}
      </ul>
      {findings.length > FINDINGS_SHOWN ? (
        <Button variant="ghost" className="list-more expander" aria-expanded={all} onClick={() => setAll(!all)}>
          <Caret direction={all ? "up" : "down"} />
          {all ? "Show fewer" : `Show all ${findings.length}`}
        </Button>
      ) : null}
    </>
  );
}

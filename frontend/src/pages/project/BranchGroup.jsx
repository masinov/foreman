import React from "react";

import { getDefaultBranch } from "../../api/machines";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { DetailsGroup } from "../../ui/WithDetails";
import { formatNear, plural, shortSha } from "../../ui/format";
import { testRunSentence } from "../shared/activityWords";

/**
 * Whether the project's default branch passes its tests, where Foreman knows it
 * (docs/design/look/01-project.html): the last commit it tested, how that got
 * there and what its tests counted. A result is of its commit: once others
 * followed, they are counted and nothing is said of the branch.
 */
export function BranchGroup({ projectId }) {
  const { data } = useResource(["default-branch", projectId], (client, options) => getDefaultBranch(client, projectId, options));
  const tests = data?.tests;
  if (!tests) return null;
  const { passed, commits_since: later } = tests;
  const result = testRunSentence({ passed, report: tests.counts }).replace("Tests", "tests");
  return (
    <DetailsGroup
      title={data.branch.charAt(0).toUpperCase() + data.branch.slice(1)}
      actions={later ? null : <span className={passed ? "tone-added" : "tone-failed"}>{passed ? "Tests pass" : "Tests fail"}</span>}
    >
      <ul className="aside-list">
        <li className="aside-list__item">
          <div className="aside-list__line">
            <Mono>{shortSha(tests.commit)}</Mono>
            <Figures quiet>{formatNear(tests.at)}</Figures>
          </div>
          <p className="cell-under">
            {tests.task_id ? (
              <>
                <Link className="row-link" href={paths.task(tests.task_id)}>
                  {tests.task_key || "A task"}
                </Link>{" "}
                merged, {result}
              </>
            ) : (
              <>
                <Link className="row-link" href={paths.sprintChecks(tests.sprint_id)}>
                  Sprint check
                </Link>
                , {result}
              </>
            )}
          </p>
          {later ? <p className="cell-under">{plural(later, "commit")} since</p> : null}
        </li>
      </ul>
    </DetailsGroup>
  );
}

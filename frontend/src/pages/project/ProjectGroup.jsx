import React from "react";

import { getDefaultBranch, listMachines } from "../../api/machines";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Mono } from "../../ui/Mono";
import { DetailsGroup, DetailsList } from "../../ui/WithDetails";
import { formatNear, plural, shortSha } from "../../ui/format";
import { testRunSentence } from "../shared/activityWords";
import { jobNames } from "../shared/ciWords";
import { MachineList } from "../shared/MachinesGroup";

/**
 * Whether the default branch passes its tests, where Foreman knows it: the last
 * commit it tested, how that got there and what its tests counted. A result is of
 * its commit: once others followed, they are counted and nothing is said of the branch.
 */
function BranchTests({ tests }) {
  const { passed, commits_since: later } = tests;
  const result = testRunSentence({ passed, report: tests.counts }).replace("Tests", "tests");
  return (
    <>
      {later ? (
        `${plural(later, "commit")} since the last tested one`
      ) : (
        <span className={passed ? undefined : "tone-failed"}>{passed ? "Pass" : "Fail"}</span>
      )}
      <p className="cell-under">
        <Mono>{shortSha(tests.commit)}</Mono>, {formatNear(tests.at)}:{" "}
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
    </>
  );
}

// What is known of CI: only a pass is said as one.
const CI_WORDS = { passed: "Pass", failed: "Fail", waiting: "No result yet", none: "No result", not_read: "Could not be read" };

/** What CI said of the last commit pushed: its result in a word, and under it the commit, or why there is none. */
function BranchCi({ ci }) {
  const { state, commit } = ci;
  const settled = commit && (state === "passed" || state === "failed");
  return (
    <>
      <span className={state === "failed" ? "tone-failed" : undefined}>{CI_WORDS[state] ?? "No result"}</span>
      <p className="cell-under">
        {settled ? (
          <>
            <Mono>{shortSha(commit.commit)}</Mono>, {formatNear(commit.settled_at)}
            {state === "failed" && commit.jobs[0] ? (
              <>
                :{" "}
                <a className="row-link" href={commit.jobs[0].url} target="_blank" rel="noreferrer">
                  {jobNames(commit.jobs)}
                </a>
              </>
            ) : null}
          </>
        ) : (
          ci.words
        )}
      </p>
    </>
  );
}

/**
 * What is around a project's work (docs/design/look/01-project.html): whether its
 * default branch passes its tests and, where CI is read, CI; and the machines
 * that work for it. Where CI is not read the project's settings say why.
 */
export function ProjectGroup({ projectId }) {
  const { data: branch } = useResource(["default-branch", projectId], (client, options) => getDefaultBranch(client, projectId, options));
  const machines = useResource(["machines", projectId], (client, options) => listMachines(client, { projectId, ...options }));
  const ci = branch?.ci?.reads ? branch.ci : null;
  if (!branch?.tests && !ci && !machines.data && !machines.error) return null;
  return (
    <DetailsGroup
      title="Project"
      actions={
        <Link className="band-link" href={paths.projectResources(projectId)}>
          Resources
        </Link>
      }
    >
      <DetailsList
        rows={[
          branch?.tests ? { key: "tests", term: `Tests on ${branch.branch}`, value: <BranchTests tests={branch.tests} /> } : null,
          ci ? { key: "ci", term: `CI on ${branch.branch}`, value: <BranchCi ci={ci} /> } : null,
          machines.data || machines.error
            ? {
                key: "machines",
                term: "Works on",
                value: machines.error ? (
                  <p className="notice notice--error" role="alert">
                    {machines.error}
                  </p>
                ) : (
                  <MachineList machines={machines.data} />
                ),
              }
            : null,
        ]}
      />
    </DetailsGroup>
  );
}

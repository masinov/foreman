import React from "react";

import { getProjectWorkflow } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { Disclosure } from "../../ui/Disclosure";
import { Figures } from "../../ui/Figures";
import { InlineMarkdown, Markdown } from "../../ui/Markdown";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";
import { DetailsGroup, DetailsList, WithDetails } from "../../ui/WithDetails";
import { LinesChanged } from "../../ui/LinesChanged";
import { formatDay, formatDayTime, formatDuration, plural, shortSha } from "../../ui/format";
import { checkBeforeWords, checksBeforeWords, passedLaterSentences, planChecksWords, planCheckWords } from "../shared/activityWords";
import { ownWords } from "./runWords";
import { branchWords, criterionWords, reviewWords, testsWords, whoDecides } from "./taskWords";

// Both tables have the same columns, so what Foreman measured and what an
// agent reported line up under each other. A row that is only a sentence takes
// the columns after it as well.
const columnsOf = (said) => [
  { key: "check", phone: "main", header: "Check", track: "var(--checks-check-width)", className: "task-checks__check", render: (row) => row.check },
  {
    key: "result",
    track: "var(--checks-result-width)",
    phone: "value",
    header: "Result",
    className: "task-checks__result",
    // The size of a change has nothing beside it, and is one line.
    span: (row) => (row.key === "size" ? 2 : 1),
    render: (row) => <span className={RESULT_CLASS[row.tone] ?? "tone-idle"}>{row.result}</span>,
  },
  { key: "detail", header: said, track: "minmax(var(--column-min-width), 1fr)", className: "task-checks__detail secondary", span: (row) => (row.sentence ? 3 : 1), render: (row) => row.detail },
  { key: "commit", header: "Commit", track: "var(--checks-commit-width)", render: (row) => (row.commit ? <Mono quiet>{shortSha(row.commit)}</Mono> : null) },
  { key: "took", header: "Took", phone: "end", numeric: true, track: "var(--checks-took-width)", render: (row) => (row.took ? <Figures quiet>{row.took}</Figures> : null) },
];
const MEASURED = columnsOf("What was measured");
const REPORTED = columnsOf("What was reported");

const RESULT_CLASS = { failed: "status status--failed", attention: "status status--attention", running: "status status--running" };

// A criterion is written as a list item in the task; the dash or number is the
// list's, not the criterion's.
const criterionText = (text) => String(text ?? "").replace(/^\s*(?:[-*+]|\d+[.)])\s+/, "");
// What evidence recorded before the criteria judge was removed says for a
// criterion nobody checked. The Result column already says so, and for a
// criterion the approving review covers the Review row names the commit.
const UNJUDGED_EVIDENCE = "Not checked by a judge model.";

/** Tests by name, as a report named them. */
function TestList({ label, tests, more = 0 }) {
  return (
    <ul className="task-checks__failed" aria-label={label}>
      {tests.map((test, index) => (
        <li key={index}>
          <Mono>{test.name}</Mono> {test.suite ? <span className="quiet">{test.suite}</span> : null}
        </li>
      ))}
      {more > 0 ? <li className="quiet">and {more} more</li> : null}
    </ul>
  );
}

/** The checks of the plan that did not pass, or that Foreman could not find in the report, each with why. */
function PlanChecks({ words }) {
  return (
    <>
      <span className={words.tone === "passed" ? undefined : `tone-${words.tone}`}>{words.text}</span>
      {words.checks.length ? (
        <ul className="task-checks__failed" aria-label="The plan's checks">
          {words.checks.map((check, index) => (
            <li key={index}>
              <Mono>{check.how}</Mono> <span className="quiet">{planCheckWords(check)}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

/** The plan's checks as they were before the work: each with what happened to it, and a failure's own words. */
function ChecksBefore({ words }) {
  return (
    <span className="cell-stack">
      <span>
        <InlineMarkdown text={words.text} />
      </span>
      {words.checks.length ? (
        <ul className="task-checks__failed" aria-label="The plan's checks before the work">
          {words.checks.map((check, index) => (
            <li key={index}>
              <Mono>{check.how}</Mono> <span className="quiet">{checkBeforeWords(check)}</span>
              {check.failure ? (
                <Disclosure summary="How it failed">
                  <pre className="run-output__text" tabIndex={0} aria-label={`How ${check.how} failed`}>
                    {check.failure}
                  </pre>
                </Disclosure>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </span>
  );
}

function factRows(facts) {
  const tests = testsWords(facts.tests, { placed: true });
  const failedTests = facts.tests.counts?.failed_tests ?? [];
  const more = (facts.tests.counts?.failed ?? 0) - failedTests.length;
  const later = passedLaterSentences(facts.tests.passed_later);
  const unstable = facts.tests.passed_later?.changed_tests ?? [];
  const planned = planChecksWords(facts.tests.plan_checks);
  const before = checksBeforeWords(facts.plan_checks_before);
  const branch = branchWords(facts.branch);
  const ahead = facts.branch.ahead;
  return [
    {
      key: "tests",
      check: "Tests",
      tone: tests.tone,
      result: tests.word,
      commit: facts.tests.commit,
      took: formatDuration(facts.tests.duration_seconds),
      detail: (
        <span className="cell-stack">
          {tests.detail ? <span>{tests.detail}</span> : null}
          {/* The tests that failed, by name, when the report named them; the output is in Activity. */}
          {failedTests.length ? <TestList label="Failed tests" tests={failedTests} more={more} /> : null}
          {/* The checks the planner wrote, looked up by name in the report. */}
          {planned ? <PlanChecks words={planned} /> : null}
          {/* The pass is real, and is not a plain pass: the same command had failed on this commit. */}
          {later.length ? <span className="tone-attention">{later.join(" ")}</span> : null}
          {unstable.length ? <TestList label="Unstable tests" tests={unstable} /> : null}
          {facts.tests.status === "not_run" ? <span className="quiet">Foreman has not run the tests on this branch.</span> : null}
        </span>
      ),
    },
    // Only a task with a plan that has test checks has this row.
    ...(before
      ? [
          {
            key: "before",
            check: "Plan's checks before the work",
            tone: before.tone,
            result: before.word,
            commit: facts.plan_checks_before.commit,
            took: formatDuration(facts.plan_checks_before.duration_seconds),
            detail: <ChecksBefore words={before} />,
          },
        ]
      : []),
    {
      key: "branch",
      check: "Branch",
      tone: branch.tone,
      result: branch.word,
      commit: branch.sha,
      detail: !branch.sha && ahead ? `${plural(ahead, "commit")} on the branch` : "",
    },
    { key: "size", check: "Size of change", tone: "idle", result: facts.size ? (
      <>
        {plural(facts.size.files ?? 0, "file")}, <LinesChanged added={facts.size.added} removed={facts.size.deleted} />
      </>
    ) : "", detail: "" },
  ];
}

function claimRows(claims) {
  const reviews = claims.reviews.map((review, index) => {
    const words = reviewWords(review, { placed: true });
    return {
      key: `review-${index}`,
      check: review.kind === "security" ? "Security review" : "Review",
      tone: words.tone,
      result: words.word,
      commit: review.commit,
      took: formatDuration(review.duration_seconds),
      detail: (
        <span className="cell-stack">
          {words.detail ? <span>{words.detail}</span> : null}
          {ownWords(review.summary) ? <Markdown text={ownWords(review.summary)} className="task-checks__summary" /> : null}
        </span>
      ),
    };
  });
  const criteria = claims.criteria.map((item, index) => {
    const words = criterionWords(item.status);
    return {
      key: `criterion-${index}`,
      check: `Criterion ${index + 1}`,
      tone: words.tone,
      result: words.word,
      sentence: true,
      detail: (
        <span className="cell-stack">
          <Markdown text={criterionText(item.criterion)} />
          {item.evidence && item.evidence !== UNJUDGED_EVIDENCE && item.status !== "covered" ? (
            <span className="quiet">
              <InlineMarkdown text={item.evidence} />
            </span>
          ) : null}
        </span>
      ),
    };
  });
  return [...reviews, ...criteria];
}

// What finishing a task requires, as the workflow's drawing names it.
const REQUIRED_WORDS = { tests: "tests", "code-review": "code review", "security-review": "security review", "acceptance-criteria": "acceptance criteria" };

/** What the merge requires, who decides it, and the commit it landed as. */
function CheckDetails({ task, branch }) {
  const project = useResource(
    ["workflow", task.project_id],
    (client, options) => getProjectWorkflow(client, task.project_id, options),
    { enabled: Boolean(task.project_id) },
  );
  // A task keeps the workflow it started with; the project's says what it
  // requires only while it is the same one.
  const own = task.workflow?.digest;
  const workflow = project.data && (!own || own === project.data.digest) ? project.data : null;
  const required = workflow?.requirements ?? [];
  const words = required.map((item) => REQUIRED_WORDS[item.id] ?? item.text).join(", ");
  const decides = whoDecides(task, workflow).find((gate) => gate.key === "merge_approval");
  const merged = branch.state === "merged" && branch.merged_as;
  const landing = merged ? [...(task.runs ?? [])].reverse().find((run) => run.role_id === "_builtin:merge" && run.outcome === "success") : null;
  const when = formatDay(landing?.completed_at ?? landing?.started_at);
  const rows = [
    words
      ? { key: "required", term: "Required", value: <span title={required.map((item) => item.text).join("\n")}>{words[0].toUpperCase() + words.slice(1)}</span> }
      : null,
    decides
      ? {
          key: "decides",
          term: "Decides",
          value: (
            <>
              {decides.text} <span className="quiet">({decides.source})</span>
            </>
          ),
        }
      : null,
    merged
      ? {
          key: "merged",
          term: "Merged",
          value: (
            <>
              {when ? `${when} at ` : ""}
              <Mono title={merged}>{shortSha(merged)}</Mono>
            </>
          ),
        }
      : null,
  ].filter(Boolean);
  return (
    <>
      {rows.length ? (
        <DetailsGroup id="task-check-details" title="Details" hideTitle>
          <DetailsList rows={rows} />
        </DetailsGroup>
      ) : null}
      <DetailsGroup id="task-check-rests" title="What a check rests on">
        <p className="secondary">
          Foreman measured the first table itself, at the commit each row names. The second is what an agent said; how it was checked is in
          the Timeline.
        </p>
      </DetailsGroup>
    </>
  );
}

/**
 * Checks: what Foreman measured (facts) and what an agent reported
 * (claims), in two tables that never mix (ADR-0018), then evidence files
 * where there are some; beside them what the merge requires and who decides.
 */
export function ChecksTab({ task, checks }) {
  const data = checks.data;
  if (!data) {
    return checks.error ? (
      <p className="notice notice--error" role="alert">
        {checks.error}
      </p>
    ) : null;
  }
  const claims = claimRows(data.claims);
  return (
    <WithDetails label="About these checks" details={<CheckDetails task={task} branch={data.facts.branch} />}>
      <Section id="task-facts" title="Measured by Foreman">
        <Table caption="Measured by Foreman" phoneRows="labels" columns={MEASURED} rows={factRows(data.facts)} rowKey={(row) => row.key} />
      </Section>
      <Section id="task-claims" title="Reported by an agent">
        {claims.length ? (
          <Table caption="Reported by an agent" phoneRows="labels" columns={REPORTED} rows={claims} rowKey={(row) => row.key} />
        ) : (
          <p className="empty">No agent has reported on this task yet, and it has no acceptance criteria to check.</p>
        )}
      </Section>
      {/* Evidence files are shown where there are some; none says nothing. */}
      {data.evidence_files.length ? (
        <Section id="task-evidence" title="Evidence files">
          <ul className="task-evidence">
            {data.evidence_files.map((file) => (
              <li key={file.path}>
                <Mono>{file.name}</Mono> <span className="quiet">{formatDayTime(file.captured_at)}</span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}
    </WithDetails>
  );
}

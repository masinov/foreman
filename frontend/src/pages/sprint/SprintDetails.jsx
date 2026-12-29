import React, { useEffect, useRef, useState } from "react";

import { getProjectSettings, getProjectWorkflow } from "../../api/projects";
import { listSprintFindings, SPRINT_STATUSES } from "../../api/sprints";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Spend } from "../../ui/Spend";
import { Status } from "../../ui/Status";
import { DetailsGroup, DetailsList } from "../../ui/WithDetails";
import { formatDay, formatDayTime, formatMoney, shortSha } from "../../ui/format";
import { decider } from "../settings/settingsWords";
import { severityAndState, severityTone } from "../shared/findingWords";
import { doneWords } from "../shared/progress";
import { StateWord, WorkStatus } from "../shared/WorkStatus";

import "../../styles/lists.css";

// Findings of a long sprint: the latest, with a way to see the rest.
export const FINDINGS_CAP = 5;

function stateSentence(sprint) {
  const started = formatDay(sprint.started_at);
  const finished = formatDay(sprint.completed_at);
  switch (sprint.status) {
    case SPRINT_STATUSES.active:
      // Every task done or cancelled: the next move is finishing it (ADR-0037).
      if (sprint.ready_to_finish) return "Ready to finish";
      return started ? `Active since ${started}` : "Active";
    case SPRINT_STATUSES.planned:
      return "Planned, not started";
    case SPRINT_STATUSES.completed:
      return finished ? `Finished ${finished}` : "Finished";
    case "cancelled":
      return "Cancelled";
    default:
      return sprint.status;
  }
}

/**
 * The state: "Ready to finish" once an active sprint's every task is done or
 * cancelled (ADR-0037); for a finished sprint the commit its tag marks (spec
 * 6.4, ADR-0036): "Finished 20 Nov at 6f79f4a", the tag's name on hover; or
 * "Finished 20 Nov, not tagged", the reason on hover.
 */
export function StateWords({ sprint }) {
  const said = stateSentence(sprint);
  const checkpoint = sprint.status === SPRINT_STATUSES.completed ? sprint.checkpoint : null;
  if (!checkpoint) return said;
  if (checkpoint.problem) {
    return (
      <span title={checkpoint.problem}>
        {said}, <span className="tone-failed">not tagged</span>
      </span>
    );
  }
  return (
    <span title={`Tagged ${checkpoint.tag}`}>
      {said} at <Mono>{shortSha(checkpoint.sha)}</Mono>
    </span>
  );
}

/**
 * The sprint's state in the top bar, a word: of an active one what its work
 * does, and of another "Planned", "Finished" or "Cancelled", with when it ended
 * and the tag of its commit, or why there is none, on hover and tap.
 */
export function SprintState({ sprint }) {
  if (sprint.status === SPRINT_STATUSES.active && sprint.work) return <WorkStatus work={sprint.work} />;
  const said = stateSentence(sprint);
  const word = said.match(/^(Ready to finish|\w+)/)[0];
  const { tag, sha, problem } = (sprint.status === SPRINT_STATUSES.completed && sprint.checkpoint) || {};
  const commit = problem ? `, not tagged: ${problem}` : tag ? ` at ${shortSha(sha)}, tagged ${tag}` : "";
  const detail = `${said}${commit}`;
  return <StateWord tone={word === "Ready to finish" ? "attention" : "idle"} text={word} detail={detail === word ? "" : detail} />;
}

/** What a sprint cost, of its limit where the project sets one: "$31.86 of $150.00, 28.5K tokens". */
function SpendOf({ totals, limit }) {
  if (!limit) return <Spend amount={totals.total_cost_usd} tokens={totals.total_token_count} />;
  return (
    <>
      <Spend amount={totals.total_cost_usd} /> of <Figures>{formatMoney(limit)}</Figures>
      {totals.total_token_count ? (
        <>
          , <Spend tokens={totals.total_token_count} />
        </>
      ) : null}
    </>
  );
}

/** The sprint's facts, a group of its details column (docs/design/look/02-sprint.html). */
function SprintFacts({ sprint }) {
  const projectId = sprint.project_id;
  const settings = useResource(["project-settings", projectId], (client, options) => getProjectSettings(client, projectId, options)).data?.effective;
  const workflow = useResource(["workflow", projectId], (client, options) => getProjectWorkflow(client, projectId, options)).data;
  const planned = sprint.status === SPRINT_STATUSES.planned;
  const closed = sprint.status !== SPRINT_STATUSES.active && !planned;
  return (
    <DetailsGroup id="sprint-details" title="Sprint">
      <DetailsList
        rows={[
          // The top bar says the state of an active sprint's work.
          sprint.status === SPRINT_STATUSES.active ? null : { key: "state", term: "State", value: <StateWords sprint={sprint} /> },
          planned && sprint.work?.state === "blocked" ? { key: "work", term: "Work", value: <WorkStatus work={sprint.work} /> } : null,
          { key: "done", term: "Done", value: doneWords(sprint.task_counts)?.replace(/ done$/, "") ?? "No tasks" },
          sprint.started_at ? { key: "started", term: "Started", value: <Figures>{formatDayTime(sprint.started_at)}</Figures> } : null,
          { key: "spend", term: "Spend", value: <SpendOf totals={sprint.totals ?? {}} limit={Number(settings?.cost_limit_per_sprint_usd) || 0} /> },
          workflow ? { key: "workflow", term: "Workflow", value: <Link className="row-link" href={paths.projectSettingsWorkflow(projectId)}>{workflow.name}</Link> } : null,
          settings && !closed ? { key: "merges", term: "Merges", value: decider(settings.merge_approval) } : null,
          settings && !closed ? { key: "finishing", term: "Finishing", value: decider(settings.sprint_completion) } : null,
          sprint.picks_own_tasks
            ? { key: "foreman", term: "Started by Foreman", value: `${sprint.started_by_foreman ?? 0} of ${sprint.foreman_limit ?? 0}` }
            : null,
        ]}
      />
    </DetailsGroup>
  );
}

/** What the sprint's tasks reported beside their own work, the latest first, each with its state. */
function SprintFindings({ sprint }) {
  const { data, error, reload } = useResource(["sprint-findings", sprint.id], (client, options) => listSprintFindings(client, sprint.id, options));
  const [all, setAll] = useState(false);
  // Read again with the sprint: a task may have reported one since.
  const mounted = useRef(false);
  useEffect(() => {
    if (mounted.current) reload();
    mounted.current = true;
  }, [sprint, reload]);
  if (!data?.length && !error) return null;
  const shown = all ? data : (data ?? []).slice(0, FINDINGS_CAP);
  return (
    <DetailsGroup title="Findings from this sprint" count={data?.length}>
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      <ul className="aside-list">
        {shown.map((finding) => (
          <li key={finding.id} className="aside-list__item">
            <div className="aside-list__line">
              <Figures>{finding.finding_key}</Figures>
              <Status tone={severityTone(finding)}>{severityAndState(finding)}</Status>
            </div>
            <Link className="row-link sprint__finding" href={paths.projectFindings(sprint.project_id, { finding: finding.finding_key })} title={finding.title}>
              {finding.title}
            </Link>
          </li>
        ))}
      </ul>
      {data?.length > FINDINGS_CAP ? (
        <Button variant="ghost" className="list-more expander" onClick={() => setAll(!all)}>
          <Caret direction={all ? "up" : "down"} />
          {all ? "Show fewer" : `Show all ${data.length}`}
        </Button>
      ) : null}
    </DetailsGroup>
  );
}

/** The details column of a sprint, on each of its tabs but the board. */
export function SprintDetails({ sprint }) {
  return (
    <>
      <SprintFacts sprint={sprint} />
      <SprintFindings sprint={sprint} />
    </>
  );
}

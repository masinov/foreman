import React from "react";

import { getProjectWorkflow } from "../../api/projects";
import { getSprint } from "../../api/sprints";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { LongText } from "../../ui/LongText";
import { Markdown } from "../../ui/Markdown";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { formatDay, formatTokens, humanize } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { finishedByHand } from "../shared/finishWords";
import { whereWords } from "../shared/resourceWords";
import { useProjectEngine } from "../shared/useProjectEngine";
import { restartWait, stageOf } from "../sprint/taskStage";
import { Overrides } from "./Overrides";
import { FrozenFiles } from "./FrozenFiles";
import { Responsible } from "./Responsible";
import { Plan, PlannedCriteria, planCoversCriteria } from "./Plan";
import { RestsOn } from "./RestsOn";
import { filedBy, stepRows, whoDecides } from "./taskWords";

function Steps({ task, workflow }) {
  const engine = useProjectEngine(task.project_id);
  const columns = [
    { key: "step", header: "Step", className: "task-steps__step", render: (row) => row.label },
    {
      key: "result",
      header: "Result",
      render: (row) => (
        <span className={`tone-${row.result.tone}`} title={row.result.title || undefined}>
          {row.result.word}
        </span>
      ),
    },
    { key: "by", header: "By", className: "secondary", render: (row) => (row.byTitle ? <span title={row.byTitle}>{row.by}</span> : row.by) },
    { key: "runs", header: "Attempts", numeric: true, render: (row) => (row.runs ? <Figures quiet>{row.runs}</Figures> : null) },
  ];
  return (
    <section className="task-section" aria-labelledby="task-steps">
      <SectionHeading id="task-steps" title="Steps" />
      {workflow.error ? (
        <p className="notice notice--error" role="alert">
          {workflow.error}
        </p>
      ) : null}
      {workflow.data ? <Table caption="Steps" columns={columns} rows={stepRows(task, workflow.data, engine)} /> : null}
    </section>
  );
}

/** Whether the agent has read a note, in words. */
function SprintLink({ task }) {
  const sprint = useResource(
    ["sprint", task.sprint_id],
    (client, options) => getSprint(client, task.sprint_id, options),
    { enabled: Boolean(task.sprint_id) && !task.in_backlog },
  );
  if (task.in_backlog) return <Link href={paths.projectBacklog(task.project_id)}>Backlog</Link>;
  if (!task.sprint_id) return null;
  return <Link href={paths.sprint(task.sprint_id)}>{sprint.data?.title || task.sprint_id}</Link>;
}

/** Tasks this one waits for, or that wait for it: each a link, saying whether it is finished. */
function Dependencies({ items, engine }) {
  return (
    <ul className="task-details__list">
      {items.map((item) => {
        if (!item.title) {
          return (
            <li key={item.id} className="quiet">
              A task that no longer exists
            </li>
          );
        }
        const stage = stageOf(item, engine);
        return (
          <li key={item.id}>
            <Link className="row-link" href={paths.task(item.id)}>
              {item.task_key ? <Figures quiet>{item.task_key}</Figures> : null} {item.title}
            </Link>{" "}
            <span className={item.status === "done" ? "tone-passed" : "quiet"}>
              {item.status === "done" ? "done" : stage.word.toLowerCase()}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/**
 * What the engine keeps about a task that a person rarely needs: closed
 * until asked for.
 */
/** What was filed: the description and the acceptance criteria, as written. */
function Filed({ task, onChanged }) {
  return (
    <>
      <section className="task-section" aria-labelledby="task-description">
        <SectionHeading id="task-description" title="Description" />
        {task.description ? (
          <LongText className="task-text">
            <Markdown text={task.description} />
          </LongText>
        ) : (
          <p className="empty">No description was filed.</p>
        )}
      </section>
      <section className="task-section" aria-labelledby="task-criteria">
        <SectionHeading id="task-criteria" title="Acceptance criteria" />
        {task.plan && planCoversCriteria(task) ? (
          <PlannedCriteria task={task} />
        ) : task.acceptance_criteria ? (
          <LongText className="task-text">
            <Markdown text={task.acceptance_criteria} />
          </LongText>
        ) : (
          <p className="empty">No acceptance criteria were filed.</p>
        )}
        <FrozenFiles task={task} onChanged={onChanged} />
      </section>
      <Plan task={task} />
    </>
  );
}

/** "while working on FOR-12": the task an agent filed this from, linked. */
function FiledFrom({ from }) {
  if (!from.exists) return <> while working on a task that no longer exists</>;
  const label = from.task_key || from.task_id;
  const href = from.run_id ? paths.taskRun(from.task_id, from.run_id) : paths.taskActivity(from.task_id);
  return (
    <>
      {" while working on "}
      <Link className="row-link" href={href}>
        <Figures quiet>{label}</Figures>
      </Link>
    </>
  );
}

function Details({ task, workflow, onChanged }) {
  const usage = task.totals?.token_usage ?? {};
  const engine = useProjectEngine(task.project_id);
  const stage = stageOf(task, engine);
  const deciders = whoDecides(task, workflow.data);
  const who = filedBy(task);
  const when = formatDay(task.created_at);
  // A person who finished it by hand: merged, or closed without a merge (`finished`).
  const hand = finishedByHand(task);
  const rows = [
    { key: "stage", term: "Status", value: stage.title ? <span title={stage.title}><Status tone={stage.tone}>{stage.word}</Status></span> : <Status tone={stage.tone}>{stage.word}</Status> },
    restartWait(task) ? { key: "waits", term: "Waits", value: restartWait(task) } : null,
    hand
      ? {
          key: "closed",
          term: hand.term,
          value: (
            <>
              {hand.detail}
              {task.finished.reason ? <span className="secondary"> {task.finished.reason}</span> : null}
            </>
          ),
        }
      : null,
    { key: "sprint", term: "Sprint", value: <SprintLink task={task} /> },
    { key: "workflow", term: "Workflow", value: workflow.data ? workflow.data.name || workflow.data.id : null },
    {
      key: "decides",
      term: "Who decides",
      value: deciders.length ? (
        <ul className="task-details__list">
          {deciders.map((item) => (
            <li key={item.key}>
              {item.text} <span className="quiet">({item.source})</span>
            </li>
          ))}
        </ul>
      ) : null,
    },
    task.dependencies?.length
      ? { key: "depends", term: "Depends on", value: <Dependencies items={task.dependencies} engine={engine} /> }
      : null,
    // What waits for it: what holding it holds too (ADR-0043).
    task.needed_by?.length
      ? { key: "needed", term: "Needed by", value: <Dependencies items={task.needed_by} engine={engine} /> }
      : null,
    task.findings?.length
      ? {
          key: "fixes-findings",
          term: "Fixes findings",
          value: <FindingsSummary projectId={task.project_id} items={task.findings} />,
        }
      : null,
    task.reported_findings?.length
      ? {
          key: "reported-findings",
          term: "Findings reported",
          value: <FindingsSummary projectId={task.project_id} items={task.reported_findings} />,
        }
      : null,
    // What it made outside the repository and is still recorded, also once the task is finished.
    task.resources_made?.length
      ? { key: "resources-made", term: "Resources made", value: <ResourcesMade projectId={task.project_id} items={task.resources_made} /> }
      : null,
    task.priority
      ? {
          key: "priority",
          term: "Priority",
          value: (
            <>
              {task.priority} <span className="quiet">(higher goes first; 0 is the default)</span>
            </>
          ),
        }
      : null,
    { key: "branch", term: "Branch", value: task.branch_name ? <Mono className="task-details__branch">{task.branch_name}</Mono> : <span className="quiet">None yet</span> },
    // A working copy exists while the task is worked on; none says nothing.
    task.worktree_path
      ? { key: "copy", term: "Working copy", value: <Mono className="task-details__branch">{task.worktree_path}</Mono> }
      : null,
    // A finished task's copy that was not removed, for what only it holds.
    task.worktree_kept
      ? { key: "copy-kept", term: "Copy kept", value: `It holds ${task.worktree_kept.holds}. Save what you want from it, then remove unused working copies in Settings.` }
      : null,
    {
      key: "spend",
      term: "Spend",
      value: <Spend amount={task.totals?.total_cost_usd} />,
    },
    usage.input || usage.output || usage.cache_read
      ? {
          key: "tokens",
          term: "Tokens",
          value: (
            <Figures>
              {`${formatTokens(usage.input)} in, ${formatTokens(usage.output)} out, ${formatTokens(usage.cache_read)} cached`}
            </Figures>
          ),
        }
      : null,
    {
      key: "filed",
      term: "Filed by",
      value:
        who || when ? (
          <span className="secondary">
            {who}
            {task.filed_from ? <FiledFrom from={task.filed_from} /> : null}
            {when ? `${who || task.filed_from ? " " : ""}on ${when}` : ""}
          </span>
        ) : null,
    },
    { key: "responsible", term: "Responsible", value: <Responsible task={task} onChanged={onChanged} /> },
    task.assigned_role ? { key: "role", term: "Last role", value: humanize(task.assigned_role) } : null,
  ].filter((row) => row && row.value !== null);

  return (
    <section className="task-section" aria-labelledby="task-details">
      <SectionHeading id="task-details" title="Details" />
      <dl className="details-list">
        {rows.map((row) => (
          <div key={row.key} className="details-list__row">
            <dt>{row.term}</dt>
            <dd>{row.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/**
 * Overview: in the wide column what happened and what was asked for (the
 * steps, the description and criteria as filed); beside it the task's
 * facts and its own settings. Checks have their own tab (owner, 2026-11-22).
 */
export function OverviewTab({ task, changed }) {
  const workflow = useResource(
    ["workflow", task.project_id],
    (client, options) => getProjectWorkflow(client, task.project_id, options),
    { enabled: Boolean(task.project_id) },
  );
  // Nothing reads guidance or an override once the task is finished.
  const finished = task.status === "done" || task.status === "cancelled";
  return (
    <div className="page-overview">
      <div className="page-overview__main">
        <Steps task={task} workflow={workflow} />
        <Filed task={task} onChanged={changed} />
        <RestsOn task={task} onChanged={changed} />
      </div>
      <aside className="page-overview__aside" aria-label="Details and overrides">
        <Details task={task} workflow={workflow} onChanged={changed} />
        {finished ? null : <Overrides task={task} workflow={workflow.data} onSaved={() => changed(null)} />}
      </aside>
    </div>
  );
}

/** The resources this task made that are still recorded, each with how to remove it. */
function ResourcesMade({ projectId, items }) {
  return (
    <ul className="task-details__list">
      {items.map((item, index) => (
        <li key={item.id ?? `other-${index}`}>
          {item.another_project ? (
            <span className="quiet">A resource of another project</span>
          ) : (
            <>
              {item.in_project ? (
                <Link className="row-link" href={paths.projectResource(projectId, item)}>
                  <span>{item.name}</span>
                </Link>
              ) : (
                <span>{item.name}</span>
              )}{" "}
              <span className="quiet">· {whereWords(item)}{item.waits_confirmation ? " · not confirmed" : ""} · to remove it: <span className="task-details__lines">{item.remove_how_words}</span></span>
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Findings fixed by or reported on this task, each linked to the Findings tab. */
function FindingsSummary({ projectId, items }) {
  return (
    <ul className="task-details__list">
      {items.map((item) => (
        <li key={item.id}>
          <Link className="row-link" href={paths.projectFindings(projectId, { q: item.finding_key })}>
            <Figures quiet>{item.finding_key}</Figures> {item.title}
          </Link>{" "}
          <span className="quiet">
            {item.severity} · {item.state_words || humanize(item.state)}
          </span>
        </li>
      ))}
    </ul>
  );
}

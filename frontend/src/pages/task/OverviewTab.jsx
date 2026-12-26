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
import { Section } from "../../ui/Section";
import { DetailsGroup, DetailsList, WithDetails } from "../../ui/WithDetails";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { formatDay, formatMoney, formatTokens, humanize } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { finishedByHand } from "../shared/finishWords";
import { whereWords } from "../shared/resourceWords";
import { useProjectEngine } from "../shared/useProjectEngine";
import { restartWait, stageOf } from "../sprint/taskStage";
import { DetailRefs } from "./DetailRefs";
import { Overrides } from "./Overrides";
import { FrozenFiles } from "./FrozenFiles";
import { Responsible } from "./Responsible";
import { Plan, PlannedCriteria, planCoversCriteria } from "./Plan";
import { RestsOn } from "./RestsOn";
import { filedBy, stepRows, whoDecides } from "./taskWords";

const lowerFirst = (text) => text.charAt(0).toLowerCase() + text.slice(1);

/** Where a task is, its status and its step apart: "Running, Develop". */
const stageWords = (stage) => [stage.status, stage.step].filter(Boolean).join(", ");

/** How a step's result is drawn: colour only where the task is, or where it failed. What is over is secondary text. */
function resultClass({ stage, result }) {
  if (stage === "here" && result.tone !== "idle") return `status status--${result.tone}`;
  if (stage === "ended") return result.tone === "failed" ? "status status--failed" : "secondary";
  return "quiet";
}

function Steps({ task, workflow }) {
  const engine = useProjectEngine(task.project_id);
  const rows = workflow.data ? stepRows(task, workflow.data, engine) : [];
  const columns = [
    {
      key: "step",
      header: "Step",
      className: "task-steps__step",
      render: (row) => <span className={row.stage === "ahead" ? "quiet" : undefined}>{row.label}</span>,
    },
    {
      key: "result",
      header: "Result",
      phone: "value",
      className: "task-steps__result",
      render: (row) => (
        <span className={resultClass(row)} title={row.result.title || undefined}>
          {row.result.word}
          {row.result.sha ? (
            <>
              {" "}
              <Mono>{row.result.sha}</Mono>
            </>
          ) : null}
        </span>
      ),
    },
    {
      key: "by",
      header: "By",
      className: "task-steps__by",
      render: (row) => (row.by ? <span className={row.stage === "ahead" ? "quiet" : "secondary"} title={row.byTitle || undefined}>{row.by}</span> : null),
    },
    // Said once a step was attempted again; without it each was attempted once.
    rows.some((row) => row.runs > 1)
      ? { key: "runs", header: "Attempts", numeric: true, phone: "labelled", render: (row) => (row.runs ? <Figures quiet>{row.runs}</Figures> : null) }
      : null,
    { key: "took", header: "Took", numeric: true, phone: "end", render: (row) => (row.took ? <Figures quiet>{row.took}</Figures> : null) },
    {
      key: "spend",
      header: "Spend",
      numeric: true,
      render: (row) =>
        Number(row.cost) ? (
          <span title={row.runs > 1 ? `The last attempt; all ${row.runs} cost ${formatMoney(row.spent)}` : undefined}>
            <Spend amount={row.cost} where="row" quiet />
          </span>
        ) : null,
    },
  ].filter(Boolean);
  return (
    <Section id="task-steps" title="Steps" hideTitle>
      {workflow.error ? (
        <p className="notice notice--error" role="alert">
          {workflow.error}
        </p>
      ) : null}
      {workflow.data ? <Table caption="Steps" className="task-steps" phoneRows="labels" columns={columns} rows={rows} /> : null}
    </Section>
  );
}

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
    <DetailRefs
      items={items.map((item) =>
        item.title
          ? {
              id: item.id,
              name: item.task_key || item.title,
              href: paths.task(item.id),
              label: item.task_key ? item.title : "",
              state: item.status === "done" ? "done" : lowerFirst(stageWords(stageOf(item, engine))),
              title: item.task_key ? item.title : "",
            }
          : { id: item.id, name: <span className="quiet">A task that no longer exists</span> },
      )}
    />
  );
}

/** What was filed: the description and the acceptance criteria, as written. */
function Filed({ task, onChanged }) {
  return (
    <>
      <Section id="task-description" title="Description">
        {task.description ? (
          <LongText className="task-text">
            <Markdown text={task.description} />
          </LongText>
        ) : (
          <p className="empty">No description was filed.</p>
        )}
      </Section>
      <Section id="task-criteria" title="Acceptance criteria">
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
      </Section>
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
  const standing = [
    {
      key: "stage",
      term: "Status",
      value: (
        <>
          <span className="task-details__status" title={stage.wait ? undefined : stage.title || undefined}>
            <Status tone={stage.tone}>{stage.status}</Status> {stage.step ? <span className="secondary">{stage.step}</span> : null}
          </span>
          {stage.wait ? (
            <span className="task-details__wait" title={stage.wait.title}>
              {stage.wait.text}
            </span>
          ) : null}
        </>
      ),
    },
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
    task.dependencies?.length
      ? { key: "depends", term: "Depends on", value: <Dependencies items={task.dependencies} engine={engine} /> }
      : null,
    // What waits for it: what holding it holds too (ADR-0043).
    task.needed_by?.length
      ? { key: "needed", term: "Needed by", value: <Dependencies items={task.needed_by} engine={engine} /> }
      : null,
    { key: "responsible", term: "Responsible", value: <Responsible task={task} onChanged={onChanged} /> },
    {
      key: "filed",
      term: "Filed by",
      value:
        who || when ? (
          <>
            {who}
            {task.filed_from ? <FiledFrom from={task.filed_from} /> : null}
            {when ? `${who || task.filed_from ? " " : ""}on ${when}` : ""}
          </>
        ) : null,
    },
  ];
  const running = [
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
    task.assigned_role ? { key: "role", term: "Last role", value: humanize(task.assigned_role) } : null,
  ];
  const said = (rows) => rows.filter((row) => row && row.value !== null);
  // What it fixes, reported and made has long names: each a group of its own, with the column's whole width.
  const groups = [
    { id: "task-fixes", title: "Fixes findings", items: task.findings, refs: findingRefs },
    { id: "task-reported", title: "Findings reported", items: task.reported_findings, refs: findingRefs },
    // What it made outside the repository and is still recorded, also once the task is finished.
    { id: "task-resources", title: "Resources made", items: task.resources_made, refs: resourceRefs },
  ].filter((group) => group.items?.length);

  return (
    <>
      <DetailsGroup id="task-details" title="Details" hideTitle>
        <DetailsList rows={said(standing)} />
      </DetailsGroup>
      <DetailsGroup id="task-run-details" title="How it runs" hideTitle>
        <DetailsList rows={said(running)} />
      </DetailsGroup>
      {groups.map((group) => (
        <DetailsGroup key={group.id} id={group.id} title={group.title} count={group.items.length}>
          <DetailRefs fold items={group.refs(task.project_id, group.items)} />
        </DetailsGroup>
      ))}
    </>
  );
}

/** Findings fixed by or reported on this task, each linked to the Findings tab. */
function findingRefs(projectId, items) {
  return items.map((item) => ({
    id: item.id,
    name: item.finding_key,
    href: paths.projectFindings(projectId, { q: item.finding_key }),
    label: item.title,
    state: `${item.severity}, ${lowerFirst(item.state_words || humanize(item.state))}`,
    title: item.title,
  }));
}

/** The resources this task made that are still recorded, each with how to remove it. */
function resourceRefs(projectId, items) {
  return items.map((item, index) =>
    item.another_project
      ? { id: item.id ?? `other-${index}`, name: <span className="quiet">A resource of another project</span> }
      : {
          id: item.id ?? `other-${index}`,
          name: item.name,
          href: item.in_project ? paths.projectResource(projectId, item) : null,
          state: item.waits_confirmation ? "not confirmed" : "",
          title: whereWords(item),
          more: (
            <p className="quiet">
              To remove it: <span className="task-details__lines">{item.remove_how_words}</span>
            </p>
          ),
        },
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
    <WithDetails
      label="Details and overrides"
      details={
        <>
          <Details task={task} workflow={workflow} onChanged={changed} />
          {finished ? null : <Overrides task={task} workflow={workflow.data} onSaved={() => changed(null)} />}
        </>
      }
    >
      <Steps task={task} workflow={workflow} />
      <Filed task={task} onChanged={changed} />
      <RestsOn task={task} onChanged={changed} />
    </WithDetails>
  );
}

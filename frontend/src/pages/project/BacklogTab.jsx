import React, { useEffect, useMemo, useRef, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { acceptTask, BACKLOG_STATES, declineTask, listBacklog, planBacklog } from "../../api/backlog";
import { errorSentence } from "../../api/client";
import { listProjectSprints, SPRINT_STATUSES } from "../../api/sprints";
import { usePagedList } from "../../api/usePagedList";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { ListPager } from "../../ui/ListPager";
import { ControlLine } from "../../ui/ControlLine";
import { Field } from "../../ui/Field";
import { Figures } from "../../ui/Figures";
import { MoreMenu } from "../../ui/Menu";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";
import { formatDay, humanize, plural } from "../../ui/format";
import { useNotice } from "../../ui/Toast";
import { Select } from "../../ui/Select";
import { Checkbox } from "../../ui/Checkbox";
import { ReasonDialog } from "../shared/ReasonDialog";
import { makerWords } from "../shared/words";
import { NewTaskDialog } from "./NewTaskDialog";
import { PlanNewSprintDialog } from "./PlanNewSprintDialog";

// Design README: the backlog shows 25 rows at a time.
export const BACKLOG_PAGE = 25;

const NEW_SPRINT = "new";

/** Who filed a task, in words: a person, an agent role, or another system. */
function filedBy(task) {
  if (task.carried_from) return `carried from ${task.carried_from.title}`;
  const source = task.source;
  if (source && (source.reporter || source.system)) {
    return [source.reporter, source.system ? `via ${source.system}` : null].filter(Boolean).join(" ");
  }
  return makerWords(task.created_by) || "unknown";
}

function TaskLink({ task }) {
  return (
    <Link className="row-link" href={paths.task(task.id)}>
      {task.title}
    </Link>
  );
}

function Notice({ notice }) {
  if (!notice) return null;
  return (
    <p className="notice notice--error" role="alert">
      {notice.text}
    </p>
  );
}

/**
 * The Backlog tab (ADR-0021, ADR-0028): work that is in no sprint. A task is
 * planned into a sprint or declined.
 *
 * Where the project lets Foreman start backlog work on its own, what an agent
 * or another system filed and no person has accepted is listed apart as
 * requests: accepting one lets Foreman start it. Where a person plans
 * everything there is nothing for acceptance to decide, so there is one list
 * and no Accept.
 *
 * Paging and the filter are the server's; the list is reloaded after every
 * change through `onChanged`, which also re-reads the count in the project head.
 */
export function BacklogTab({ projectId, revision, onChanged, tabLine }) {
  const client = useApiClient();
  const [filter, setFilter] = useState("");
  const trimmed = filter.trim();
  const [q, setQ] = useState(trimmed);
  useEffect(() => {
    if (!trimmed) {
      setQ("");
      return undefined;
    }
    const timer = setTimeout(() => setQ(trimmed), 200);
    return () => clearTimeout(timer);
  }, [trimmed]);
  const list = usePagedList(
    ["backlog", projectId, q],
    (apiClient, options) => listBacklog(apiClient, projectId, { q, ...options }),
    { pageSize: BACKLOG_PAGE },
  );
  const sprints = useResource(["backlog-sprints", projectId], (apiClient, options) =>
    listProjectSprints(apiClient, projectId, {
      statuses: [SPRINT_STATUSES.active, SPRINT_STATUSES.planned],
      order: "queue",
      ...options,
    }),
  );
  const placeholder = useDelayedFlag(list.loading && !list.items);
  const reloadList = list.reload;
  const reloadSprints = sprints.reload;
  useEffect(() => {
    if (revision) {
      reloadList();
      reloadSprints();
    }
  }, [revision, reloadList, reloadSprints]);

  const [notice, setNotice] = useNotice();
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState(() => new Set());
  const [target, setTarget] = useState(NEW_SPRINT);
  const [filing, setFiling] = useState(false);
  const [namingSprint, setNamingSprint] = useState(false);
  const [declining, setDeclining] = useState(null);

  const items = useMemo(() => list.items ?? [], [list.items]);
  const filed = items.filter((task) => task.state === BACKLOG_STATES.filed);
  const accepted = items.filter((task) => task.state === BACKLOG_STATES.accepted);
  const counts = list.meta?.counts ?? {};
  const foreman = list.meta?.foreman ?? { starts: false, limit: 0, started: null, ready: 0 };
  const planTargets = sprints.data?.items ?? [];
  const effectiveTarget = target === NEW_SPRINT || planTargets.some((entry) => entry.id === target) ? target : NEW_SPRINT;
  // Requests are their own list only where accepting one has an effect.
  const requests = foreman.starts ? filed : [];
  const work = foreman.starts ? accepted : items;
  const workCount = foreman.starts ? (counts.accepted ?? 0) : (counts.filed ?? 0) + (counts.accepted ?? 0);

  // Only rows still in the list count as selected: a reload can remove them.
  const chosen = useMemo(() => items.filter((task) => selected.has(task.id)), [items, selected]);
  const allChosen = work.length > 0 && work.every((task) => selected.has(task.id));
  const allRequestsChosen = requests.length > 0 && requests.every((task) => selected.has(task.id));
  const selectAll = useRef(null);
  const selectAllRequests = useRef(null);
  const workIndeterminate = work.some((task) => selected.has(task.id)) && !allChosen;
  const requestsIndeterminate = requests.some((task) => selected.has(task.id)) && !allRequestsChosen;
  useEffect(() => {
    if (selectAll.current) selectAll.current.indeterminate = workIndeterminate;
    if (selectAllRequests.current) selectAllRequests.current.indeterminate = requestsIndeterminate;
  }, [workIndeterminate, requestsIndeterminate]);

  function toggle(task) {
    setSelected((previous) => {
      const next = new Set(previous);
      if (next.has(task.id)) next.delete(task.id);
      else next.add(task.id);
      return next;
    });
  }

  function toggleGroup(group, allInGroup) {
    setSelected((previous) => {
      const next = new Set(previous);
      for (const task of group) {
        if (allInGroup) next.delete(task.id);
        else next.add(task.id);
      }
      return next;
    });
  }

  function changed() {
    onChanged?.();
  }

  async function decide(task, action, done) {
    setBusy(true);
    setNotice(null);
    try {
      await action(client, task.id);
      setNotice({ error: false, text: done(task) });
      changed();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  /** Plan the chosen tasks; resolves to a sentence when the API refuses. */
  async function plan(destination, sprintTitle) {
    const taskIds = chosen.map((task) => task.id);
    setBusy(true);
    setNotice(null);
    try {
      await planBacklog(client, projectId, { taskIds, ...destination });
      setNotice({ error: false, text: `${plural(taskIds.length, "task")} planned into ${sprintTitle}.` });
      setSelected(new Set());
      setNamingSprint(false);
      changed();
      return null;
    } catch (error) {
      return errorSentence(error);
    } finally {
      setBusy(false);
    }
  }

  async function planSelected() {
    if (chosen.length === 0) return;
    if (effectiveTarget === NEW_SPRINT) {
      setNamingSprint(true);
      return;
    }
    const sprint = planTargets.find((entry) => entry.id === effectiveTarget);
    const refusal = await plan({ sprintId: effectiveTarget }, sprint?.title ?? "the sprint");
    if (refusal) setNotice({ error: true, text: refusal });
  }

  const pick = (task) => (
    <Checkbox
      aria-label={`Select: ${task.title}`}
      checked={selected.has(task.id)}
      onChange={() => toggle(task)}
    />
  );
  const by = (task) => (
    <span className="quiet">
      {filedBy(task)}
      {task.responsible ? `, responsible: ${task.responsible.name || task.responsible.login}` : ""}
    </span>
  );
  const decline = (task) => (
    <Button
      small
      disabled={busy}
      aria-label={`Decline ${task.title}`}
      onClick={() => setDeclining(task)}
    >
      Decline
    </Button>
  );
  const keyColumn = {
    key: "key",
    header: "Key",
    className: "backlog__key",
    render: (task) => <Figures quiet>{task.task_key || "—"}</Figures>,
  };

  // After its title, the same for a request and for work.
  const factColumns = [
    {
      key: "type",
      header: "Type",
      className: "backlog__type",
      render: (task) => <span className="secondary">{humanize(task.task_type)}</span>,
    },
    { key: "by", header: "Filed by", className: "backlog__by", render: by },
    {
      key: "date",
      phone: "beside",
      header: "Date",
      className: "backlog__date",
      numeric: true,
      render: (task) => <Figures quiet>{formatDay(task.created_at)}</Figures>,
    },
  ];
  const actionHeader = <span className="visually-hidden">Action</span>;

  const requestColumns = [
    {
      key: "select",
      phone: "pick",
      header: (
        <Checkbox
          ref={selectAllRequests}
          aria-label="Select every request"
          checked={allRequestsChosen}
          disabled={requests.length === 0}
          onChange={() => toggleGroup(requests, allRequestsChosen)}
        />
      ),
      className: "backlog__select",
      render: pick,
    },
    keyColumn,
    { key: "title", phone: "main", header: "Request", className: "backlog__title", render: (task) => <TaskLink task={task} /> },
    ...factColumns,
    {
      key: "action",
      header: actionHeader,
      className: "backlog__actions",
      actions: true,
      render: (task) => (
        <span className="row-buttons">
          <Button
            variant="ordinary"
            small
            disabled={busy}
            aria-label={`Accept ${task.title}`}
            onClick={() => decide(task, acceptTask, (done) => `Accepted ${done.title}.`)}
          >
            Accept
          </Button>
          <MoreMenu
            small
            label={`Actions for ${task.title}`}
            triggerLabel={`Actions for ${task.title}`}
            disabled={busy}
            items={[
              { key: "open", icon: "chevron-right", label: "Open task", href: paths.task(task.id) },
              { key: "decline", icon: "close", label: "Decline", danger: true, divider: true, onSelect: () => setDeclining(task) },
            ]}
          />
        </span>
      ),
    },
  ];

  const workColumns = [
    {
      key: "select",
      phone: "pick",
      header: (
        <Checkbox
          ref={selectAll}
          aria-label="Select every task in the backlog"
          checked={allChosen}
          disabled={work.length === 0}
          onChange={() => toggleGroup(work, allChosen)}
        />
      ),
      className: "backlog__select",
      render: pick,
    },
    keyColumn,
    { key: "title", phone: "main", header: "Task", className: "backlog__title", render: (task) => <TaskLink task={task} /> },
    ...factColumns,
    { key: "action", header: actionHeader, className: "backlog__actions", actions: true, render: decline },
  ];

  const planInto = (
    <>
      {chosen.length > 0 ? <span className="quiet">{chosen.length} selected</span> : null}
      <label className="backlog__plan-label" htmlFor="backlog-plan-into">
        Plan selected into
      </label>
      <Select
        id="backlog-plan-into"
        className="backlog__plan-into"
        value={effectiveTarget}
        onChange={(event) => setTarget(event.target.value)}
      >
        <option value={NEW_SPRINT}>A new sprint</option>
        {planTargets.map((sprint) => (
          <option key={sprint.id} value={sprint.id}>
            {sprint.title} ({sprint.status})
          </option>
        ))}
      </Select>
      <Button variant={chosen.length > 0 ? "primary" : "ordinary"} disabled={chosen.length === 0 || busy} onClick={planSelected}>
        Plan
      </Button>
    </>
  );
  const rowState = { selected: (task) => selected.has(task.id), rowHref: (task) => paths.task(task.id) };
  // What Foreman has done with this backlog, where it starts work itself.
  const foremanNote = !foreman.starts
    ? undefined
    : foreman.started === null
      ? "Foreman starts these itself, when a sprint is active"
      : `Foreman has started ${foreman.started} of ${foreman.limit} this sprint`;

  return (
    <Page className="backlog">
      {tabLine(
        <Button icon="plus" onClick={() => setFiling(true)}>
          New task
        </Button>,
      )}
      <ControlLine actions={planInto}>
        <Field
          label="Filter the backlog"
          hideLabel
          type="search"
          placeholder="Filter the backlog"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          className="control-line__filter"
        />
      </ControlLine>
      <Notice notice={notice} />
      {list.error ? (
        <p className="notice notice--error" role="alert">
          {list.error}
        </p>
      ) : null}
      {sprints.error ? (
        <p className="notice notice--error" role="alert">
          {sprints.error}
        </p>
      ) : null}
      {placeholder ? (
        <Section>
          <Table caption="Backlog" columns={workColumns} placeholderRows={3} />
        </Section>
      ) : null}

      {list.items && foreman.starts && (requests.length > 0 || (counts.filed ?? 0) > 0) ? (
        <Section id="backlog-requests" title="Requests" count={counts.filed ?? 0} attention>
          {requests.length > 0 ? (
            <Table caption="Requests" columns={requestColumns} rows={requests} {...rowState} />
          ) : (
            <p className="empty">No request matches “{q}”.</p>
          )}
        </Section>
      ) : null}

      {list.items ? (
        // The tab says what it is; it has a heading only where the requests are a list beside it.
        <Section id="backlog-work" title="Backlog" hideTitle={!foreman.starts} count={workCount} note={foremanNote}>
          {work.length > 0 ? (
            <Table caption="Backlog" columns={workColumns} rows={work} {...rowState} />
          ) : (
            <p className="empty">{q ? `Nothing in the backlog matches “${q}”.` : "The backlog is empty."}</p>
          )}
          <ListPager
            more="Show more"
            loading={list.loadingMore}
            hasMore={list.hasMore}
            expanded={list.expanded}
            onMore={() => list.loadMore()}
            onFewer={list.collapse}
          />
        </Section>
      ) : null}

      <NewTaskDialog
        projectId={projectId}
        open={filing}
        onClose={() => setFiling(false)}
        onFiled={(task) => {
          setFiling(false);
          setNotice({ error: false, text: `Filed ${task?.title ?? "the task"}.` });
          changed();
        }}
      />
      <PlanNewSprintDialog
        open={namingSprint}
        taskCount={chosen.length}
        onClose={() => setNamingSprint(false)}
        onSubmit={({ title, goal }) => plan({ newSprint: { title, goal } }, title)}
      />
      <ReasonDialog
        open={Boolean(declining)}
        title={declining ? `Decline ${declining.task_key || declining.title}` : "Decline this task"}
        effect={
          declining
            ? `“${declining.title}” stays in the backlog, marked declined. Nothing runs it.`
            : "The task stays in the backlog, marked declined. Nothing runs it."
        }
        ask="Why it is declined"
        hint="Optional. Kept with the task in the backlog."
        confirm="Decline task"
        doing="Declining…"
        run={(reason) => declineTask(client, declining.id, { reason })}
        onClose={() => setDeclining(null)}
        onDone={() => {
          const declined = declining;
          setDeclining(null);
          setSelected((previous) => {
            if (!declined || !previous.has(declined.id)) return previous;
            const next = new Set(previous);
            next.delete(declined.id);
            return next;
          });
          setNotice({ error: false, text: `Declined ${declined?.title ?? "the task"}.` });
          changed();
        }}
      />
    </Page>
  );
}

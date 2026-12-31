import React, { useEffect, useMemo, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { acceptTask, BACKLOG_STATES, declineTask, listBacklog, planBacklog } from "../../api/backlog";
import { errorSentence } from "../../api/client";
import { listProjectSprints, SPRINT_STATUSES } from "../../api/sprints";
import { usePagedList } from "../../api/usePagedList";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Link, useHrefWith, useNavigate, useRoute } from "../../app/router";
import { useQueryText } from "../../app/useQueryText";
import { Button } from "../../ui/Button";
import { Checkbox } from "../../ui/Checkbox";
import { ControlLine } from "../../ui/ControlLine";
import { Field } from "../../ui/Field";
import { Group } from "../../ui/Group";
import { Figures } from "../../ui/Figures";
import { formatNear, humanize, plural } from "../../ui/format";
import { ListPager } from "../../ui/ListPager";
import { Menu } from "../../ui/Menu";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { BESIDE, CellLine, REST_BEFORE, Table } from "../../ui/Table";
import { useNotice } from "../../ui/Toast";
import { WithOpened } from "../../ui/WithOpened";
import { ReasonDialog } from "../shared/ReasonDialog";
import { EditTaskDialog } from "../task/EditTaskDialog";
import { BacklogTaskPanel, FiledFrom, filerWords, isNamed } from "./BacklogTaskPanel";
import { NewTaskDialog } from "./NewTaskDialog";
import { PlanNewSprintDialog } from "./PlanNewSprintDialog";
import { SelectAll } from "./SelectAll";

// Design README: the backlog shows 25 rows at a time.
export const BACKLOG_PAGE = 25;

/**
 * The Backlog page's Tasks (ADR-0021, ADR-0028;
 * docs/design/look/19-backlog.html): work that is in no sprint, and the one
 * that is opened beside the list. A task is planned into a sprint or declined.
 *
 * Where the project lets Foreman start backlog work on its own, what an agent
 * or another system filed and no person has accepted is listed apart, to
 * accept: that lets Foreman start it. Where a person plans everything there is
 * nothing for acceptance to decide, so there is one list and no Accept.
 *
 * Paging and the filter are the server's; the list is reloaded after every
 * change through `onChanged`, which also re-reads the counts in the tabs.
 */
export function BacklogTab({ projectId, revision, onChanged, tabLine }) {
  const client = useApiClient();
  const navigate = useNavigate();
  const hrefWith = useHrefWith();
  const opened = useRoute().query.get("task") ?? "";
  const [filter, setFilter, q] = useQueryText();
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
  const [filing, setFiling] = useState(false);
  // The tasks that go into a sprint that is still to be named.
  const [naming, setNaming] = useState(null);
  const [declining, setDeclining] = useState(null);
  const [editing, setEditing] = useState(null);

  const items = useMemo(() => list.items ?? [], [list.items]);
  const counts = list.meta?.counts ?? {};
  const foreman = list.meta?.foreman ?? { starts: false, limit: 0, started: null, ready: 0 };
  const isRequest = (task) => task.state === BACKLOG_STATES.filed;
  // Requests are their own list only where accepting one has an effect.
  const requests = foreman.starts ? items.filter(isRequest) : [];
  const work = foreman.starts ? items.filter((task) => !isRequest(task)) : items;
  const requestCount = foreman.starts ? (counts.filed ?? 0) : 0;
  const workCount = foreman.starts ? (counts.accepted ?? 0) : (counts.filed ?? 0) + (counts.accepted ?? 0);
  // Only rows still in the list count as selected: a reload can remove them.
  const chosen = items.filter((task) => selected.has(task.id));

  const nameOf = (task) => task.task_key || task.id;
  const openedHref = (task) => hrefWith({ task: nameOf(task) });
  // Another one takes the opened one's place, so that going back always leads to the list.
  const open = (task) => navigate(openedHref(task), { keepPlace: true, replace: Boolean(opened) });
  const close = () => navigate(hrefWith({ task: null }), { keepPlace: true });
  const isOpened = (task) => Boolean(opened) && isNamed(task, opened);

  function select(tasks, picked) {
    setSelected((previous) => {
      const next = new Set(previous);
      for (const task of tasks) {
        if (picked) next.add(task.id);
        else next.delete(task.id);
      }
      return next;
    });
  }

  /** These have left the list: none stays selected, nor opened beside it. */
  function left(tasks) {
    select(tasks, false);
    if (tasks.some(isOpened)) navigate(hrefWith({ task: null }), { keepPlace: true, replace: true });
  }

  async function accept(task) {
    setBusy(true);
    setNotice(null);
    try {
      await acceptTask(client, task.id);
      setNotice({ error: false, text: `Accepted ${task.title}. Foreman may start it.` });
      onChanged();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  /** Plan tasks; resolves to a sentence when the API refuses. */
  async function plan(tasks, destination, sprintTitle) {
    setBusy(true);
    setNotice(null);
    try {
      await planBacklog(client, projectId, { taskIds: tasks.map((task) => task.id), ...destination });
      setNotice({ error: false, text: `${plural(tasks.length, "task")} planned into ${sprintTitle}.` });
      setNaming(null);
      left(tasks);
      onChanged();
      return null;
    } catch (error) {
      return errorSentence(error);
    } finally {
      setBusy(false);
    }
  }

  /** The sprints tasks may go into, as a menu's items. */
  const planItems = (tasks) => [
    ...(sprints.data?.items ?? []).map((sprint) => ({
      key: sprint.id,
      label: sprint.title,
      detail: humanize(sprint.status),
      onSelect: async () => {
        const refusal = await plan(tasks, { sprintId: sprint.id }, sprint.title);
        if (refusal) setNotice({ error: true, text: refusal });
      },
    })),
    { key: "new", label: "A new sprint", icon: "plus", divider: Boolean(sprints.data?.items?.length), onSelect: () => setNaming(tasks) },
  ];

  const pick = (task) => (
    <Checkbox aria-label={`Select: ${task.title}`} checked={selected.has(task.id)} onChange={(event) => select([task], event.target.checked)} />
  );
  const link = (task) => (
    <Link
      className="row-link"
      href={openedHref(task)}
      keepPlace
      replace={Boolean(opened)}
      data-place={nameOf(task)}
      aria-current={isOpened(task) ? "true" : undefined}
    >
      {task.title}
    </Link>
  );
  const keyColumn = {
    key: "key",
    header: "Key",
    track: "minmax(var(--task-key-width), max-content)",
    render: (task) => <Figures quiet>{task.task_key || "—"}</Figures>,
  };
  const byColumn = {
    key: "by",
    header: "Filed by",
    render: (task) => (
      <span className="quiet backlog__by" title={filerWords(task)}>
        {filerWords(task)}
      </span>
    ),
  };
  const dateColumn = {
    key: "date",
    header: "Date",
    numeric: true,
    render: (task) => <Figures quiet>{formatNear(task.created_at)}</Figures>,
  };

  const requestColumns = (tight) =>
    [
      { key: "select", phone: "pick", header: <span className="visually-hidden">Select</span>, track: "var(--checkbox-size)", render: pick },
      keyColumn,
      {
        key: "title",
        phone: "main",
        header: "Task",
        fill: true,
        render: (task) => (
          <>
            <CellLine title>{link(task)}</CellLine>
            {task.filed_from ? (
              <p className="cell-under">
                <FiledFrom task={task} />
              </p>
            ) : null}
          </>
        ),
      },
      ...(tight ? [] : [{ ...byColumn, track: BESIDE }, { ...dateColumn, track: BESIDE }]),
      {
        key: "action",
        track: tight ? undefined : REST_BEFORE,
        phone: "line",
        header: <span className="visually-hidden">Action</span>,
        atEnd: true,
        render: (task) => (
          <span className="row-buttons">
            <Button disabled={busy} aria-label={`Accept ${task.title}`} onClick={() => accept(task)}>
              Accept
            </Button>
            <Button variant="ghost" disabled={busy} aria-label={`Decline ${task.title}`} onClick={() => setDeclining(task)}>
              Decline
            </Button>
          </span>
        ),
      },
    ];

  const workColumns = (tight) => [
    {
      key: "select",
      phone: "pick",
      header: <SelectAll bare of="the backlog" rows={work} selected={selected} onToggle={select} />,
      track: "var(--checkbox-size)",
      render: pick,
    },
    {
      key: "priority",
      phone: "labelled",
      header: "Priority",
      track: "max-content",
      render: (task) => <Figures quiet>{task.priority ?? 0}</Figures>,
    },
    keyColumn,
    { key: "title", phone: "main", header: "Task", fill: true, render: (task) => <CellLine title>{link(task)}</CellLine> },
    ...(tight
      ? []
      : [
          // Who filed it and when end the row together: what is left is before them.
          { key: "type", header: "Type", track: REST_BEFORE, render: (task) => <span className="quiet">{humanize(task.task_type)}</span> },
          { ...byColumn, track: BESIDE },
          { ...dateColumn, track: BESIDE },
        ]),
  ];
  const rowState = { selected: isOpened, onRowClick: open };

  // The list's first row: it stays where nothing matches, and while the list is read.
  const filters = (
    <ControlLine
      label="Filter the backlog"
      actions={
        chosen.length > 0 ? (
          <>
            <span className="quiet">{chosen.length} selected</span>
            <Menu
              label="Plan into a sprint"
              trigger="Plan into a sprint"
              triggerClassName="menu__trigger--button"
              disabled={busy}
              items={planItems(chosen)}
            />
          </>
        ) : null
      }
    >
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
  );
  // Work alone has no name: "To plan" would say what the tab does.
  const workTitle = foreman.starts ? "Accepted" : null;

  const error = notice?.text ?? list.error ?? sprints.error;
  return (
    <Page className="backlog">
      {tabLine(
        <Button icon="plus" onClick={() => setFiling(true)}>
          New task
        </Button>,
      )}
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      <WithOpened
        item={opened}
        label="The opened task"
        back="Tasks"
        onClose={close}
        opened={
          opened ? (
            <BacklogTaskPanel
              key={opened}
              projectId={projectId}
              taskKey={opened}
              listed={items.find(isOpened) ?? null}
              ready={Boolean(list.items || list.error)}
              revision={revision}
              may={{
                busy,
                accepts: (task) => foreman.starts && isRequest(task),
                accept,
                decline: setDeclining,
                edit: setEditing,
                sprints: planItems,
              }}
              onClose={close}
            />
          ) : null
        }
      >
        {(tight) => (
          <Section label="Tasks of the backlog">
            {filters}
            {placeholder ? <Table caption="Backlog" columns={workColumns(tight)} placeholderRows={3} /> : null}
            {list.items && requestCount > 0 ? (
              <Group
                id="backlog-requests"
                title="To accept"
                count={requestCount}
                attention
                actions={requests.length ? <SelectAll of="To accept" rows={requests} selected={selected} onToggle={select} /> : null}
              >
                {requests.length > 0 ? (
                  <Table caption="To accept" hideHeader columns={requestColumns(tight)} rows={requests} {...rowState} />
                ) : (
                  <p className="empty">Nothing to accept matches “{q}”.</p>
                )}
              </Group>
            ) : null}
            {list.items ? (
              <Group
                id="backlog-work"
                title={workTitle}
                count={workCount}
                note={foreman.starts && foreman.started !== null ? `Foreman has started ${foreman.started} of ${foreman.limit} this sprint` : undefined}
              >
                {work.length > 0 ? (
                  <Table caption="Backlog" className="backlog__work" columns={workColumns(tight)} rows={work} {...rowState} />
                ) : (
                  <p className="empty">{q ? `Nothing in the backlog matches “${q}”.` : "The backlog is empty."}</p>
                )}
              </Group>
            ) : null}
            {list.items ? (
              <ListPager
                more="Show more"
                loading={list.loadingMore}
                hasMore={list.hasMore}
                expanded={list.expanded}
                onMore={() => list.loadMore()}
                onFewer={list.collapse}
              />
            ) : null}
          </Section>
        )}
      </WithOpened>

      <NewTaskDialog
        projectId={projectId}
        open={filing}
        onClose={() => setFiling(false)}
        onFiled={(task) => {
          setFiling(false);
          setNotice({ error: false, text: `Filed ${task?.title ?? "the task"}.` });
          onChanged();
        }}
      />
      {editing ? (
        <EditTaskDialog
          open
          task={{ ...(items.find((task) => task.id === editing.id) ?? editing), in_backlog: true }}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setNotice({ error: false, text: `Saved ${nameOf(editing)}.` });
            setEditing(null);
            onChanged();
          }}
        />
      ) : null}
      <PlanNewSprintDialog
        open={Boolean(naming)}
        taskCount={naming?.length ?? 0}
        onClose={() => setNaming(null)}
        onSubmit={({ title, goal }) => plan(naming, { newSprint: { title, goal } }, title)}
      />
      <ReasonDialog
        open={Boolean(declining)}
        title={declining ? `Decline ${declining.task_key || declining.title}` : ""}
        effect={declining ? declining.title : ""}
        ask="Why it is declined (optional)"
        confirm="Decline task"
        doing="Declining…"
        run={(reason) => declineTask(client, declining.id, { reason })}
        onClose={() => setDeclining(null)}
        onDone={() => {
          setNotice({ error: false, text: `Declined ${declining.title}.` });
          left([declining]);
          setDeclining(null);
          onChanged();
        }}
      />
    </Page>
  );
}

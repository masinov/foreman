import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { BACKLOG_STATES, listBacklog, planBacklog } from "../../api/backlog";
import { errorSentence } from "../../api/client";
import { usePagedList } from "../../api/usePagedList";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { Figures } from "../../ui/Figures";
import { humanize, plural } from "../../ui/format";
import { Checkbox } from "../../ui/Checkbox";

const PAGE = 100;

/**
 * Accepted backlog work to plan into this sprint (ADR-0021). Choosing tasks
 * and confirming calls the backlog's plan endpoint with this sprint; when the
 * API refuses, its sentence is shown and nothing is lost.
 */
export function AddFromBacklogDialog({ open, projectId, sprint, onClose, onPlanned }) {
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
    ["sprint-add-backlog", projectId, q],
    (apiClient, options) => listBacklog(apiClient, projectId, { q: q || undefined, ...options }),
    { pageSize: PAGE, enabled: open && Boolean(projectId) },
  );
  const [selected, setSelected] = useState(() => new Set());
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (open) {
      setFilter("");
      setQ("");
      setSelected(new Set());
      setError(null);
    }
  }, [open]);

  const foremanStarts = Boolean(list.meta?.foreman?.starts);
  const items = (list.items ?? []).filter((task) => !foremanStarts || task.state === BACKLOG_STATES.accepted);
  const selectedIds = Array.from(selected);
  const chosenCount = selectedIds.length;
  const remaining = Math.max(0, (list.total ?? 0) - (list.items?.length ?? 0));
  const summary =
    list.total === null
      ? null
      : `${chosenCount ? `${chosenCount} selected · ` : ""}${q ? plural(list.total, "match", "matches") : plural(list.total, "task")}`;

  function toggle(task) {
    setSelected((previous) => {
      const next = new Set(previous);
      if (next.has(task.id)) next.delete(task.id);
      else next.add(task.id);
      return next;
    });
  }

  async function submit(event) {
    event.preventDefault();
    if (chosenCount === 0) return;
    setSaving(true);
    setError(null);
    try {
      await planBacklog(client, projectId, { taskIds: selectedIds, sprintId: sprint.id });
      onPlanned(chosenCount);
    } catch (failure) {
      setError(errorSentence(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      open={open}
      className="dialog--wide"
      title="Add from backlog"
      description={
        foremanStarts
          ? `Accepted work waiting to be planned. Chosen tasks move into ${sprint.title}.`
          : `Work waiting in the backlog. Chosen tasks move into ${sprint.title}.`
      }
      onClose={onClose}
    >
      <form className="dialog__body" onSubmit={submit}>
        {list.error ? (
          <p className="notice notice--error" role="alert">
            {list.error}
          </p>
        ) : null}
        {!list.error && (items.length > 0 || Boolean(q)) ? (
          <Field
            label="Filter the backlog"
            hideLabel
            type="search"
            placeholder="Filter by title or key"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
        ) : null}
        {list.items && items.length === 0 ? (
          <p className="empty">{q ? `No backlog tasks match "${q}".` : "Nothing is waiting to be planned."}</p>
        ) : null}
        {items.length > 0 ? (
          <ul className="choice-list choice-list--picker">
            {items.map((task) => (
              <li key={task.id} className="choice-list__item">
                <label className="choice-list__label">
                  <Checkbox
                    checked={selected.has(task.id)}
                    onChange={() => toggle(task)}
                  />
                  {task.task_key ? <Figures quiet>{task.task_key}</Figures> : null}
                  <span className="choice-list__title">{task.title}</span>
                  <span className="choice-list__meta quiet">{humanize(task.task_type)}</span>
                </label>
              </li>
            ))}
            {list.hasMore ? (
              <li className="choice-list__more">
                <Button variant="ghost" disabled={list.loadingMore} onClick={() => list.loadMore()}>
                  {list.loadingMore ? "Loading…" : `Load more (${remaining} remaining)`}
                </Button>
              </li>
            ) : null}
          </ul>
        ) : null}
        {error ? (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="dialog__footer">
          {summary ? <span className="dialog__footer-note quiet">{summary}</span> : null}
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" disabled={saving || chosenCount === 0}>
            {saving ? "Planning…" : chosenCount ? `Plan ${plural(chosenCount, "task")}` : "Plan"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

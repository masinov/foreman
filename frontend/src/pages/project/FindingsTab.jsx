import React, { useEffect, useMemo, useRef, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import {
  clearFindingCheck,
  declineFinding,
  getFinding,
  listFindings,
  UNDECIDED_FINDING_STATES,
  undoFindingDecision,
} from "../../api/findings";
import { usePagedList } from "../../api/usePagedList";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link, useNavigate, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { Field } from "../../ui/Field";
import { ListPager } from "../../ui/ListPager";
import { LongText } from "../../ui/LongText";
import { Menu } from "../../ui/Menu";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { formatDay, plural, shortSha } from "../../ui/format";
import { useNotice } from "../../ui/Toast";
import { Select } from "../../ui/Select";
import { Checkbox } from "../../ui/Checkbox";
import { ReasonDialog } from "../shared/ReasonDialog";
import {
  AcceptFindingsDialog,
  DuplicateFindingDialog,
  EscapeDialog,
  RecordCheckDialog,
  ReportFindingDialog,
  SeverityDialog,
} from "./FindingDialogs";

export const FINDINGS_PAGE = 50;

const STATE_OPTIONS = [
  { value: "", label: "All states" },
  { value: "open,open_again", label: "Open" },
  { value: "being_fixed", label: "Being fixed" },
  { value: "fixed", label: "Fixed" },
  { value: "closed_by_hand", label: "Closed by hand" },
  { value: "declined", label: "Declined" },
];

const SEVERITY_OPTIONS = [
  { value: "", label: "All severities" },
  { value: "S1,S2", label: "S1 and S2" },
  { value: "S1", label: "S1" },
  { value: "S2", label: "S2" },
  { value: "S3", label: "S3" },
  { value: "S4", label: "S4" },
];

const SEVERITY_TONES = {
  S1: "tone-failed",
  S2: "tone-attention",
  S3: "secondary",
  S4: "quiet",
};

function stateTone(finding) {
  if (UNDECIDED_FINDING_STATES.has(finding.state)) {
    if (finding.severity === "S1") return "failed";
    if (finding.severity === "S2") return "attention";
    return "idle";
  }
  if (finding.state === "being_fixed") return "running";
  if (finding.state === "fixed" || finding.state === "closed_by_hand") return "passed";
  return "idle";
}

function splitParam(text) {
  return String(text || "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

function isTruthyFlag(value) {
  return value === "1" || value === "true";
}

function escapeWaitingWords(escape) {
  if (!escape || !escape.introduced_by) return null;
  if (!escape.is_escape) return escape.reason || "Not counted as an escape";
  if (escape.closed) return "Closed";
  if (!escape.waits_for?.length) return "Open escape";
  const parts = escape.waits_for.map((item) => (item === "fix" ? "the fix" : item === "check" ? "the check" : item));
  return `Waiting for ${parts.join(" and ")}`;
}

function TaskRef({ item }) {
  if (!item) return null;
  if (!item.exists || !item.id) return <Figures quiet>{item.task_key}</Figures>;
  return (
    <Link className="row-link" href={paths.task(item.id)}>
      {item.task_key ? <Figures quiet>{item.task_key}</Figures> : null} {item.title || ""}
    </Link>
  );
}

/** Expanded details of one finding: text, evidence, sightings, duplicates and escape state. */
function FindingDetailRow({
  projectId,
  finding,
  revision,
  canDecide,
  busy,
  onEditEscape,
  onRecordCheck,
  onClearCheck,
}) {
  const detail = useResource(
    ["finding-detail", projectId, finding.id, revision],
    (client, options) => getFinding(client, projectId, finding.id, options),
  );
  const full = detail.data || finding;
  const esc = full.escape || {};
  const waitsWords = escapeWaitingWords(esc);
  const foundTask = full.found_at?.task;
  const commit = full.found_at?.reviewed_commit || full.found_at?.commit;
  const rows = [
    full.detail
      ? {
          key: "detail",
          term: "Detail",
          value: <LongText className="findings__text">{full.detail}</LongText>,
        }
      : null,
    full.evidence
      ? {
          key: "evidence",
          term: "Evidence",
          value: <LongText className="findings__text">{full.evidence}</LongText>,
        }
      : null,
    full.path
      ? {
          key: "path",
          term: "Path",
          value: <Mono>{full.path}</Mono>,
        }
      : null,
    foundTask || commit || full.found_at?.run_id
      ? {
          key: "found",
          term: "Found at",
          value: (
            <span>
              {foundTask ? <TaskRef item={foundTask} /> : null}
              {commit ? (
                <>
                  {foundTask ? " · " : ""}
                  {full.source === "review" ? "Reviewed " : "Commit "}
                  <Mono quiet>{shortSha(commit)}</Mono>
                </>
              ) : null}
            </span>
          ),
        }
      : null,
    full.came_back_from
      ? {
          key: "recurrence",
          term: "Came back from",
          value: (
            <>
              <Figures quiet>{full.came_back_from.finding_key || full.came_back_from.id}</Figures>{" "}
              {full.came_back_from.title || ""}
            </>
          ),
        }
      : null,
    full.decision
      ? {
          key: "decision",
          term: "Decision",
          value: (
            <span>
              {full.decision === "accepted" && full.task ? (
                <>
                  Accepted into <TaskRef item={full.task} />
                </>
              ) : full.decision === "duplicate" && full.duplicate_of ? (
                <>
                  Duplicate of <Figures quiet>{full.duplicate_of.finding_key || full.duplicate_of.id}</Figures>{" "}
                  {full.duplicate_of.title || ""}
                </>
              ) : full.decision === "declined" ? (
                <>Declined{full.decline_reason ? `: ${full.decline_reason}` : ""}</>
              ) : (
                full.decision
              )}
              {full.decided_by || full.decided_at ? (
                <span className="quiet">
                  {" "}
                  · {full.decided_by || "user"}
                  {formatDay(full.decided_at) ? ` on ${formatDay(full.decided_at)}` : ""}
                </span>
              ) : null}
            </span>
          ),
        }
      : null,
    full.sighting_list?.length
      ? {
          key: "sightings",
          term: "Sightings",
          value: (
            <ul className="task-details__list">
              {full.sighting_list.map((entry, index) => (
                <li key={`${entry.timestamp}-${index}`}>
                  <span className="secondary">{formatDay(entry.timestamp) || entry.timestamp}</span>
                  {" · "}
                  {entry.reported_by || entry.source}
                  {entry.found_task_key ? (
                    <>
                      {" on "}
                      <Figures quiet>{entry.found_task_key}</Figures>
                    </>
                  ) : null}
                </li>
              ))}
            </ul>
          ),
        }
      : null,
    full.duplicates?.length
      ? {
          key: "duplicates",
          term: "Duplicates",
          value: (
            <ul className="task-details__list">
              {full.duplicates.map((dup) => (
                <li key={dup.id}>
                  <Figures quiet>{dup.finding_key}</Figures> {dup.title}
                </li>
              ))}
            </ul>
          ),
        }
      : null,
    esc.introduced_by || canDecide
      ? {
          key: "escape",
          term: "Escape",
          value: (
            <div className="findings__escape">
              {esc.introduced_by ? (
                <div className="findings__escape-summary">
                  <span>
                    Introduced by <Figures>{esc.introduced_by}</Figures>
                    {esc.missed_by_words ? ` · missed by ${esc.missed_by_words}` : ""}
                    {waitsWords ? (
                      <>
                        {" · "}
                        <span className={esc.is_escape && !esc.closed ? "tone-attention" : "quiet"}>
                          {waitsWords}
                        </span>
                      </>
                    ) : null}
                  </span>
                  {esc.missing_check ? <div className="secondary">Missing check: {esc.missing_check}</div> : null}
                  {esc.check?.words ? <div className="quiet">Check: {esc.check.words}</div> : null}
                </div>
              ) : (
                <span className="quiet">No introducing task named.</span>
              )}
              {canDecide ? (
                <div className="findings__escape-actions">
                  <Button small disabled={busy} onClick={() => onEditEscape(full)}>
                    {esc.introduced_by ? "Edit escape" : "Set escape"}
                  </Button>
                  {esc.introduced_by ? (
                    <Button small disabled={busy} onClick={() => onRecordCheck(full)}>
                      {esc.check ? "Update check" : "Record check"}
                    </Button>
                  ) : null}
                  {esc.check ? (
                    <Button variant="ghost" small disabled={busy} onClick={() => onClearCheck(full)}>
                      Clear check
                    </Button>
                  ) : null}
                </div>
              ) : null}
            </div>
          ),
        }
      : null,
  ].filter(Boolean);

  return (
    <div className="findings__detail">
      {detail.error ? (
        <p className="notice notice--error" role="alert">
          {detail.error}
        </p>
      ) : null}
      <dl className="details-list">
        {rows.map((row) => (
          <div key={row.key} className="details-list__row">
            <dt>{row.term}</dt>
            <dd>{row.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/**
 * The Backlog page's Findings tab (ADR-0045 section 6): dense list ordered open
 * first then by severity, filters kept in the URL, expandable details, a
 * person's decisions and escape-log actions. Viewers without the right to
 * decide see no controls.
 */
export function FindingsTab({ projectId, revision, onChanged, tabLine = null }) {
  const client = useApiClient();
  const navigate = useNavigate();
  const { query } = useRoute();
  const queryKey = query.toString();
  // One finding by its key, opened from the find field: it alone, with its details open.
  const named = query.get("finding") || "";

  const [stateFilter, setStateFilter] = useState(() => query.get("state") || "");
  const [severityFilter, setSeverityFilter] = useState(() => query.get("severity") || "");
  const [onlyEscapes, setOnlyEscapes] = useState(() => isTruthyFlag(query.get("only_escapes")));
  const [filterText, setFilterText] = useState(() => query.get("q") || "");
  const trimmed = filterText.trim();
  const [q, setQ] = useState(trimmed);

  useEffect(() => {
    const params = new URLSearchParams(queryKey);
    const nextState = params.get("state") || "";
    const nextSeverity = params.get("severity") || "";
    const nextEscapes = isTruthyFlag(params.get("only_escapes"));
    const nextQ = params.get("q") || "";
    setStateFilter(nextState);
    setSeverityFilter(nextSeverity);
    setOnlyEscapes(nextEscapes);
    setFilterText(nextQ);
    setQ(nextQ.trim());
  }, [queryKey]);

  useEffect(() => {
    if (!trimmed) {
      setQ("");
      return undefined;
    }
    const timer = setTimeout(() => setQ(trimmed), 200);
    return () => clearTimeout(timer);
  }, [trimmed]);

  function applyUrlFilters({ state = stateFilter, severity = severityFilter, escapes = onlyEscapes, search = filterText }) {
    navigate(
      paths.projectFindings(projectId, {
        state: state || undefined,
        severity: severity || undefined,
        only_escapes: escapes ? "1" : undefined,
        q: search.trim() || undefined,
      }),
    );
  }

  const states = useMemo(() => splitParam(stateFilter), [stateFilter]);
  const severities = useMemo(() => splitParam(severityFilter), [severityFilter]);
  const list = usePagedList(
    named ? ["finding", projectId, named] : ["findings", projectId, stateFilter, severityFilter, onlyEscapes, q],
    (apiClient, options) =>
      named
        ? getFinding(apiClient, projectId, named, { signal: options.signal }).then((finding) => ({
            items: [finding],
            total: 1,
            meta: { canDecide: finding.can_decide !== false },
          }))
        : listFindings(apiClient, projectId, { states, severities, onlyEscapes, q, ...options }),
    { pageSize: FINDINGS_PAGE },
  );
  const placeholder = useDelayedFlag(list.loading && !list.items);
  const reloadList = list.reload;
  useEffect(() => {
    if (revision) reloadList();
  }, [revision, reloadList]);

  const [notice, setNotice] = useNotice();
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState(() => new Set());
  const [expanded, setExpanded] = useState(() => new Set());
  const [reporting, setReporting] = useState(false);
  const [accepting, setAccepting] = useState(null);
  const [declining, setDeclining] = useState(null);
  const [duplicating, setDuplicating] = useState(null);
  const [regrading, setRegrading] = useState(null);
  const [editingEscape, setEditingEscape] = useState(null);
  const [recordingCheck, setRecordingCheck] = useState(null);

  // The link that shows every finding goes with what it ends: the focus goes to the list's filter.
  const root = useRef(null);
  const toTheFilter = () => root.current?.querySelector("input[type='search']")?.focus();

  const items = useMemo(() => list.items ?? [], [list.items]);
  const namedId = named ? items[0]?.id : null;
  useEffect(() => {
    if (namedId) setExpanded((prev) => new Set(prev).add(namedId));
  }, [namedId]);
  const canDecide = list.meta?.canDecide ?? false;
  const selectable = useMemo(() => items.filter((item) => UNDECIDED_FINDING_STATES.has(item.state)), [items]);
  const chosen = useMemo(() => selectable.filter((item) => selected.has(item.id)), [selectable, selected]);
  const allChosen = selectable.length > 0 && selectable.every((item) => selected.has(item.id));
  const indeterminate = selectable.some((item) => selected.has(item.id)) && !allChosen;
  const selectAllRef = useRef(null);
  useEffect(() => {
    if (selectAllRef.current) selectAllRef.current.indeterminate = indeterminate;
  }, [indeterminate]);

  function toggleSelected(finding) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(finding.id)) next.delete(finding.id);
      else next.add(finding.id);
      return next;
    });
  }

  function toggleAll() {
    setSelected((prev) => {
      const next = new Set(prev);
      for (const finding of selectable) {
        if (allChosen) next.delete(finding.id);
        else next.add(finding.id);
      }
      return next;
    });
  }

  function toggleExpanded(finding) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(finding.id)) next.delete(finding.id);
      else next.add(finding.id);
      return next;
    });
  }

  function changed(message, clearIds = []) {
    if (clearIds.length) {
      setSelected((prev) => {
        const next = new Set(prev);
        for (const id of clearIds) next.delete(id);
        return next;
      });
    }
    if (message) setNotice({ error: false, text: message });
    reloadList();
    onChanged?.();
  }

  async function undoDecision(finding) {
    setBusy(true);
    setNotice(null);
    try {
      await undoFindingDecision(client, projectId, finding.id);
      changed(`Undid decision on ${finding.finding_key}.`);
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  async function clearCheck(finding) {
    setBusy(true);
    setNotice(null);
    try {
      await clearFindingCheck(client, projectId, finding.id);
      changed(`Cleared the check recorded for ${finding.finding_key}.`);
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  const columns = [
    canDecide
      ? {
          key: "select",
          phone: "pick",
          header: (
            <Checkbox
              ref={selectAllRef}
              aria-label="Select every undecided finding"
              checked={allChosen}
              disabled={selectable.length === 0}
              onChange={toggleAll}
            />
          ),
          className: "backlog__select",
          render: (finding) =>
            UNDECIDED_FINDING_STATES.has(finding.state) ? (
              <Checkbox
                aria-label={`Select: ${finding.finding_key} ${finding.title}`}
                checked={selected.has(finding.id)}
                onChange={() => toggleSelected(finding)}
              />
            ) : null,
        }
      : null,
    {
      key: "key",
      header: "Key",
      className: "backlog__key",
      render: (finding) => <Figures quiet>{finding.finding_key}</Figures>,
    },
    {
      key: "title",
      phone: "main",
      header: "Finding",
      render: (finding) => {
        const open = expanded.has(finding.id);
        return (
          <div className="findings__title-cell">
            <button
              type="button"
              className="row-link"
              aria-expanded={open}
              onClick={() => toggleExpanded(finding)}
            >
              {finding.title}
            </button>
            {finding.escape?.is_escape ? <span className="quiet findings__tag">escape</span> : null}
          </div>
        );
      },
    },
    {
      key: "severity",
      header: "Severity",
      className: "findings__severity",
      render: (finding) => (
        <Figures className={SEVERITY_TONES[finding.severity] || ""}>{finding.severity}</Figures>
      ),
    },
    {
      key: "state",
      phone: "end",
      header: "State",
      className: "findings__state",
      render: (finding) => (
        <Status tone={stateTone(finding)}>{finding.state_words}</Status>
      ),
    },
    {
      key: "from",
      header: "Reported",
      className: "backlog__by",
      render: (finding) => (
        <span className="secondary">
          {finding.reported_by || finding.source}
          {formatDay(finding.created_at) ? `, ${formatDay(finding.created_at)}` : ""}
        </span>
      ),
    },
    {
      key: "sightings",
      header: "Sightings",
      numeric: true,
      className: "findings__sightings",
      render: (finding) => (finding.sightings > 0 ? <Figures quiet>{finding.sightings}</Figures> : null),
    },
    canDecide
      ? {
          key: "action",
          header: "Action",
          className: "backlog__actions findings__actions",
          actions: true,
          render: (finding) => {
            const undecided = UNDECIDED_FINDING_STATES.has(finding.state);
            const menuItems = undecided
              ? [
                  {
                    key: "decline",
                    label: "Decline",
                    onSelect: () => setDeclining(finding),
                  },
                  {
                    key: "duplicate",
                    label: "Mark duplicate",
                    onSelect: () => setDuplicating(finding),
                  },
                  {
                    key: "severity",
                    label: "Correct severity",
                    onSelect: () => setRegrading(finding),
                  },
                  {
                    key: "escape",
                    label: finding.escape?.introduced_by ? "Edit escape" : "Set escape",
                    onSelect: () => setEditingEscape(finding),
                  },
                ]
              : [
                  {
                    key: "severity",
                    label: "Correct severity",
                    onSelect: () => setRegrading(finding),
                  },
                  {
                    key: "escape",
                    label: finding.escape?.introduced_by ? "Edit escape" : "Set escape",
                    onSelect: () => setEditingEscape(finding),
                  },
                ];
            return (
              <span className="findings__row-buttons">
                {undecided ? (
                  <Button
                    variant="ordinary"
                    small
                    disabled={busy}
                    aria-label={`Accept ${finding.finding_key}`}
                    onClick={() => setAccepting([finding])}
                  >
                    Accept
                  </Button>
                ) : (
                  <Button
                    small
                    disabled={busy}
                    aria-label={`Undo decision on ${finding.finding_key}`}
                    onClick={() => undoDecision(finding)}
                  >
                    Undo
                  </Button>
                )}
                <Menu
                  label={`Actions for ${finding.finding_key}`}
                  trigger="More"
                  triggerLabel={`Actions for ${finding.finding_key}`}
                  triggerClassName="menu__trigger--button findings__more"
                  disabled={busy}
                  items={menuItems}
                />
              </span>
            );
          },
        }
      : null,
  ].filter(Boolean);

  const tabControl = canDecide ? (
    <Button icon="plus" onClick={() => setReporting(true)}>
      Report finding
    </Button>
  ) : null;

  return (
    <Page className="findings" ref={root}>
      {tabLine ? tabLine(tabControl) : null}
      <Section>
        {!tabLine && tabControl ? <div className="findings__standalone">{tabControl}</div> : null}

        <div className="findings__bar">
          <div className="findings__filters">
            <Field
              label="Filter findings"
              hideLabel
              type="search"
              placeholder="Filter findings"
              value={filterText}
              onChange={(event) => {
                setFilterText(event.target.value);
                // Filtering is of the whole list again.
                if (named) navigate(paths.projectFindings(projectId, { q: event.target.value }), { keepPlace: true });
              }}
              className="backlog__filter"
            />
            <Select
              aria-label="Filter by state" className="findings__select"
              value={stateFilter}
              onChange={(event) => {
                const value = event.target.value;
                setStateFilter(value);
                applyUrlFilters({ state: value });
              }}
            >
              {STATE_OPTIONS.map((opt) => (
                <option key={opt.value || "all"} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </Select>
            <Select
              aria-label="Filter by severity" className="findings__select"
              value={severityFilter}
              onChange={(event) => {
                const value = event.target.value;
                setSeverityFilter(value);
                applyUrlFilters({ severity: value });
              }}
            >
              {SEVERITY_OPTIONS.map((opt) => (
                <option key={opt.value || "all"} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </Select>
            <Button
              className="filter-group__option"
              aria-pressed={onlyEscapes}
              onClick={() => {
                const next = !onlyEscapes;
                setOnlyEscapes(next);
                applyUrlFilters({ escapes: next });
              }}
            >
            Only escapes
            </Button>
          </div>

          {canDecide && chosen.length > 0 ? (
            <Button variant="ordinary" disabled={busy} onClick={() => setAccepting(chosen)}>
              Accept selected ({chosen.length})
            </Button>
          ) : null}
        </div>

        {named ? (
          <p className="notice">
            Only {named.toUpperCase()} is shown.{" "}
            <Link className="section-link" href={paths.projectFindings(projectId)} onClick={toTheFilter}>
              Show every finding
            </Link>
          </p>
        ) : null}
        {notice ? (
          <p className="notice notice--error" role="alert">
            {notice.text}
          </p>
        ) : null}
        {list.error ? (
          <p className="notice notice--error" role="alert">
            {list.error}
          </p>
        ) : null}

        {placeholder ? <Table caption="Findings" columns={columns} placeholderRows={3} /> : null}
        {list.items && items.length > 0 ? (
          <Table
            caption="Findings"
            columns={columns}
            rows={items}
            selected={(row) => selected.has(row.id)}
            isExpanded={(row) => expanded.has(row.id)}
            renderExpanded={(row) => (
              <FindingDetailRow
                projectId={projectId}
                finding={row}
                revision={revision}
                canDecide={canDecide}
                busy={busy}
                onEditEscape={setEditingEscape}
                onRecordCheck={setRecordingCheck}
                onClearCheck={clearCheck}
              />
            )}
          />
        ) : list.items ? (
          <p className="empty">
            {q || stateFilter || severityFilter || onlyEscapes
              ? "No finding matches these filters."
              : "No findings reported yet."}
          </p>
        ) : null}

        <ListPager
          more="Show more"
          loading={list.loadingMore}
          hasMore={list.hasMore}
          expanded={list.expanded}
          onMore={() => list.loadMore()}
          onFewer={list.collapse}
        />
      </Section>

      {canDecide ? (
        <>
          <AcceptFindingsDialog
            open={Boolean(accepting)}
            projectId={projectId}
            findings={accepting || []}
            onClose={() => setAccepting(null)}
            onAccepted={(result) => {
              const acceptedIds = (accepting || []).map((item) => item.id);
              setAccepting(null);
              const taskLabel = result.task?.task_key || result.task?.title || "new fix task";
              const extra = result.notes?.length ? ` ${result.notes.join(" ")}` : "";
              changed(`Accepted ${plural(acceptedIds.length, "finding")} into ${taskLabel}.${extra}`, acceptedIds);
            }}
          />
          <ReasonDialog
            open={Boolean(declining)}
            title={declining ? `Decline ${declining.finding_key}` : "Decline finding"}
            effect={declining ? `“${declining.title}” is marked declined.` : "The finding is marked declined."}
            ask="Why it is declined"
            hint="Required. Kept with the finding."
            required
            confirm="Decline finding"
            doing="Declining…"
            run={(reason) => declineFinding(client, projectId, declining.id, { reason })}
            onClose={() => setDeclining(null)}
            onDone={() => {
              const declined = declining;
              setDeclining(null);
              changed(`Declined ${declined?.finding_key ?? "finding"}.`, declined ? [declined.id] : []);
            }}
          />
          <DuplicateFindingDialog
            open={Boolean(duplicating)}
            projectId={projectId}
            finding={duplicating}
            onClose={() => setDuplicating(null)}
            onMarked={(updated) => {
              const src = duplicating;
              setDuplicating(null);
              changed(
                `Marked ${src?.finding_key ?? "finding"} duplicate of ${updated.duplicate_of?.finding_key || "finding"}.`,
                src ? [src.id] : [],
              );
            }}
          />
          <SeverityDialog
            open={Boolean(regrading)}
            projectId={projectId}
            finding={regrading}
            onClose={() => setRegrading(null)}
            onCorrected={(updated) => {
              setRegrading(null);
              changed(`Updated ${updated.finding_key} to ${updated.severity}.`);
            }}
          />
          <ReportFindingDialog
            open={reporting}
            projectId={projectId}
            onClose={() => setReporting(false)}
            onReported={(result) => {
              setReporting(false);
              const key = result.finding?.finding_key || "finding";
              changed(
                result.sighting
                  ? `Recorded another sighting on ${key}.`
                  : `Reported ${key}.`,
              );
            }}
          />
          <EscapeDialog
            open={Boolean(editingEscape)}
            projectId={projectId}
            finding={editingEscape}
            onClose={() => setEditingEscape(null)}
            onUpdated={(updated) => {
              setEditingEscape(null);
              const extra = updated.notes?.length ? ` ${updated.notes.join(" ")}` : "";
              changed(`Updated escape details for ${updated.finding_key}.${extra}`);
            }}
          />
          <RecordCheckDialog
            open={Boolean(recordingCheck)}
            projectId={projectId}
            finding={recordingCheck}
            onClose={() => setRecordingCheck(null)}
            onRecorded={(updated) => {
              setRecordingCheck(null);
              changed(`Recorded check for ${updated.finding_key}.`);
            }}
          />
        </>
      ) : null}
    </Page>
  );
}

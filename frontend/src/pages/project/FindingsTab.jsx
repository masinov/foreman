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
import { usePhone } from "../../app/frame";
import { paths } from "../../app/paths";
import { Link, useNavigate, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { Field } from "../../ui/Field";
import { ListPager } from "../../ui/ListPager";
import { ControlLine } from "../../ui/ControlLine";
import { LongText } from "../../ui/LongText";
import { MoreMenu } from "../../ui/Menu";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Status } from "../../ui/Status";
import { CellLine, Table } from "../../ui/Table";
import { formatDay, humanize, plural, shortSha } from "../../ui/format";
import { useNotice } from "../../ui/Toast";
import { Select } from "../../ui/Select";
import { Checkbox } from "../../ui/Checkbox";
import { ReasonDialog } from "../shared/ReasonDialog";
import { makerWords } from "../shared/words";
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

// Colour only while it waits for a person: a decided one is quiet whatever it was.
const SEVERITY_TONES = { S1: "failed", S2: "attention" };

const isUndecided = (finding) => UNDECIDED_FINDING_STATES.has(finding.state);
const severityTone = (finding) => (isUndecided(finding) && SEVERITY_TONES[finding.severity]) || "idle";
const reporter = (finding) => makerWords(finding.reported_by || finding.source, { agent: finding.source !== "person" });

/** Whether its detail says its title again: a review's is the start of the text, cut at some length. */
function titleIsInDetail(finding) {
  const start = finding.title.replace(/(…|\.\.\.)$/, "").trim();
  return Boolean(finding.detail?.trim().startsWith(start));
}

function stateTone(finding) {
  if (finding.state === "being_fixed") return "running";
  return severityTone(finding);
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
  const reportedOn = formatDay(full.created_at);
  const rows = [
    full.detail
      ? {
          key: "detail",
          term: "Detail",
          value: <p className="findings__text">{full.detail}</p>,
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
    {
      key: "reported",
      term: "Reported",
      value: `${reporter(full)}${reportedOn ? `, ${reportedOn}` : ""}`,
    },
    foundTask || commit || full.found_at?.run_id
      ? {
          key: "found",
          term: "Found at",
          value: (
            <span>
              {foundTask ? <TaskRef item={foundTask} /> : null}
              {commit ? (
                <>
                  {foundTask ? ", " : ""}
                  {full.source === "review" ? "reviewed " : "commit "}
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

                  , {full.decided_by || "user"}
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
                  {", "}
                  {reporter(entry)}
                  {entry.found_task_key ? (
                    <>
                      {" on "}
                      <Figures quiet>{entry.found_task_key}</Figures>
                    </>
                  ) : null}
                  {entry.found_commit ? (
                    <>
                      {" at "}
                      <Mono quiet>{shortSha(entry.found_commit)}</Mono>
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
                    {esc.missed_by_words ? `, missed by ${esc.missed_by_words}` : ""}
                    {waitsWords ? (
                      <>
                        {". "}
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
export function FindingsTab({ projectId, revision, onChanged, tabLine }) {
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

  // What else is known of it: beside its title, on a phone with its facts.
  const phone = usePhone();
  const known = (finding) => (
    <>
      {finding.escape?.is_escape ? <span className="quiet">Escape</span> : null}
      {finding.sightings > 0 ? <Figures quiet>{plural(finding.sightings, "sighting")}</Figures> : null}
    </>
  );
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
      key: "severity",
      header: <span className="visually-hidden">Severity</span>,
      track: "max-content",
      className: "findings__severity",
      render: (finding) => <Status tone={severityTone(finding)}>{finding.severity}</Status>,
    },
    {
      key: "key",
      header: "Key",
      track: "max-content",
      className: "backlog__key",
      render: (finding) => <Figures quiet>{finding.finding_key}</Figures>,
    },
    {
      key: "title",
      phone: "main",
      fill: true,
      header: "Finding",
      render: (finding) => {
        const open = expanded.has(finding.id);
        return (
          <CellLine whole={open && !titleIsInDetail(finding)} cutOnPhone>
            <button
              type="button"
              className="row-link cell-line__text"
              aria-expanded={open}
              onClick={() => toggleExpanded(finding)}
            >
              {finding.title}
            </button>
            {phone ? null : known(finding)}
          </CellLine>
        );
      },
    },
    phone && items.some((finding) => finding.escape?.is_escape || finding.sightings > 0)
      ? {
          key: "known",
          phone: "rest",
          header: "Seen",
          render: (finding) => {
            const words = [finding.escape?.is_escape ? "Escape" : "", finding.sightings > 0 ? plural(finding.sightings, "sighting") : ""].filter(Boolean).join(", ");
            return (
              <CellLine cutOnPhone className="quiet">
                <span className="cell-line__text" title={words}>
                  {words}
                </span>
              </CellLine>
            );
          },
        }
      : null,
    {
      key: "state",
      phone: "end",
      header: "State",
      className: "findings__state",
      render: (finding) => (
        <Status tone={stateTone(finding)}>{humanize(finding.state_words)}</Status>
      ),
    },
    {
      key: "from",
      header: "Reported by",
      className: "findings__by",
      render: (finding) => <span className="quiet">{reporter(finding)}</span>,
    },
    {
      key: "date",
      phone: "beside",
      header: "Date",
      className: "backlog__date",
      numeric: true,
      render: (finding) => <Figures quiet>{formatDay(finding.created_at)}</Figures>,
    },
    canDecide
      ? {
          key: "action",
          header: <span className="visually-hidden">Action</span>,
          className: "backlog__actions",
          actions: true,
          render: (finding) => {
            const undecided = UNDECIDED_FINDING_STATES.has(finding.state);
            const open = expanded.has(finding.id);
            const menuItems = [
              {
                key: "open",
                icon: open ? "chevron-down" : "chevron-right",
                label: open ? "Close finding" : "Open finding",
                onSelect: () => toggleExpanded(finding),
              },
              { key: "severity", icon: "edit", label: "Correct severity", onSelect: () => setRegrading(finding) },
              undecided
                ? { key: "duplicate", icon: "link", label: "Mark duplicate", onSelect: () => setDuplicating(finding) }
                : null,
              {
                key: "escape",
                icon: "branch",
                label: finding.escape?.introduced_by ? "Edit escape" : "Set escape",
                onSelect: () => setEditingEscape(finding),
              },
              undecided
                ? { key: "decline", icon: "close", label: "Decline", danger: true, divider: true, onSelect: () => setDeclining(finding) }
                : null,
            ].filter(Boolean);
            return (
              <span className="row-buttons">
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
                <MoreMenu
                  small
                  label={`Actions for ${finding.finding_key}`}
                  triggerLabel={`Actions for ${finding.finding_key}`}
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

  const selection =
    canDecide && chosen.length > 0 ? (
      <>
        <span className="quiet">{chosen.length} selected</span>
        <Button variant="primary" disabled={busy} onClick={() => setAccepting(chosen)}>
          Accept as one task
        </Button>
      </>
    ) : null;

  return (
    <Page className="findings" ref={root}>
      {tabLine(tabControl)}
      <ControlLine actions={selection}>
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
          className="control-line__filter"
        />
        <Select
          aria-label="Filter by state"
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
          aria-label="Filter by severity"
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
          variant="ghost"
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
      </ControlLine>
      <Section>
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
            finished={(row) => !isUndecided(row) && row.state !== "being_fixed"}
            onRowClick={toggleExpanded}
            className="findings__table"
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

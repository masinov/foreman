import React, { useEffect, useMemo, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { clearFindingCheck, declineFinding, listFindings, setFindingEscape, undoFindingDecision } from "../../api/findings";
import { usePagedList } from "../../api/usePagedList";
import { useDelayedFlag } from "../../api/useResource";
import { Link, useHrefWith, useNavigate, useRoute } from "../../app/router";
import { useQueryText } from "../../app/useQueryText";
import { Button } from "../../ui/Button";
import { Checkbox } from "../../ui/Checkbox";
import { ControlLine } from "../../ui/ControlLine";
import { Field } from "../../ui/Field";
import { Figures } from "../../ui/Figures";
import { Group } from "../../ui/Group";
import { formatNear, plural } from "../../ui/format";
import { ListPager } from "../../ui/ListPager";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Select } from "../../ui/Select";
import { Status } from "../../ui/Status";
import { CellLine, Table } from "../../ui/Table";
import { useNotice } from "../../ui/Toast";
import { WithOpened } from "../../ui/WithOpened";
import { ReasonDialog } from "../shared/ReasonDialog";
import {
  AcceptFindingsDialog,
  DuplicateFindingDialog,
  EscapeDialog,
  RecordCheckDialog,
  ReportFindingDialog,
  SeverityDialog,
} from "./FindingDialogs";
import { FindingPanel } from "./FindingPanel";
import { isDecidable, isUndecided, isUrgent, reporter, severityTone, stateTone, stateWords } from "../shared/findingWords";
import { SelectAll } from "./SelectAll";

export const FINDINGS_PAGE = 50;

// What waits for a decision is what the list is for: the address names any other choice.
const TO_DECIDE = "open,open_again";
const ALL_STATES = "all";
const STATE_OPTIONS = [
  { value: TO_DECIDE, label: "To decide" },
  { value: ALL_STATES, label: "All states" },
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

const TRACKS = {
  severity: "max-content",
  key: "minmax(var(--finding-key-width), max-content)",
  state: "var(--finding-state-width)",
  by: "minmax(var(--finding-by-width), max-content)",
  date: "minmax(var(--finding-date-width), max-content)",
};

const splitParam = (text) =>
  text
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);

const isTruthyFlag = (value) => value === "1" || value === "true";

/** What else is known of a finding, beside its title. */
function knownOf(finding) {
  return [
    finding.state === "open_again" ? "Open again" : null,
    finding.decision === "duplicate" ? "Duplicate" : null,
    finding.escape?.is_escape ? "Escape" : null,
    finding.sightings > 0 ? plural(finding.sightings, "sighting") : null,
  ].filter(Boolean);
}

/**
 * The Backlog page's Findings (ADR-0045 section 6;
 * docs/design/look/06-findings.html): those to decide, S1 and S2 first, one
 * line each, and the one that is opened beside them with all that is known of
 * it and what a person may do. What is opened and what the list is filtered by
 * are in the address. A reader without the right to decide sees no controls.
 */
export function FindingsTab({ projectId, revision, onChanged, tabLine }) {
  const client = useApiClient();
  const navigate = useNavigate();
  const hrefWith = useHrefWith();
  const { query } = useRoute();
  const opened = query.get("finding") ?? "";
  const stateFilter = query.get("state") || TO_DECIDE;
  const severityFilter = query.get("severity") || "";
  const onlyEscapes = isTruthyFlag(query.get("only_escapes"));
  const [filterText, setFilterText, q] = useQueryText();

  const filterBy = (changes) => navigate(hrefWith(changes), { keepPlace: true });
  const openedHref = (finding) => hrefWith({ finding: finding.finding_key });
  // Another one takes the opened one's place, so that going back always leads to the list.
  const open = (finding) => navigate(openedHref(finding), { keepPlace: true, replace: Boolean(opened) });
  const close = () => navigate(hrefWith({ finding: null }), { keepPlace: true });

  const list = usePagedList(
    ["findings", projectId, stateFilter, severityFilter, onlyEscapes, q],
    (apiClient, options) =>
      listFindings(apiClient, projectId, {
        states: stateFilter === ALL_STATES ? [] : splitParam(stateFilter),
        severities: splitParam(severityFilter),
        onlyEscapes,
        q,
        ...options,
      }),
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
  const [reporting, setReporting] = useState(false);
  const [accepting, setAccepting] = useState(null);
  const [declining, setDeclining] = useState(null);
  const [duplicating, setDuplicating] = useState(null);
  const [regrading, setRegrading] = useState(null);
  const [editingEscape, setEditingEscape] = useState(null);
  const [recordingCheck, setRecordingCheck] = useState(null);

  const items = useMemo(() => list.items ?? [], [list.items]);
  const canDecide = list.meta?.canDecide ?? false;
  const toDecide = items.filter(isUndecided);
  const first = toDecide.filter(isUrgent);
  const later = toDecide.filter((finding) => !isUrgent(finding));
  const decided = items.filter((finding) => !isUndecided(finding));
  // Only rows still in the list count as selected: a reload can remove them.
  const chosen = toDecide.filter((finding) => isDecidable(finding) && selected.has(finding.id));

  function select(findings, picked) {
    setSelected((previous) => {
      const next = new Set(previous);
      for (const finding of findings) {
        if (picked) next.add(finding.id);
        else next.delete(finding.id);
      }
      return next;
    });
  }

  function changed(message, clearIds = []) {
    if (clearIds.length) select(clearIds.map((id) => ({ id })), false);
    setNotice({ error: false, text: message });
    onChanged();
  }

  async function act(run, message) {
    setBusy(true);
    setNotice(null);
    try {
      await run();
      changed(message);
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  const may = canDecide
    ? {
        busy,
        accept: (finding) => setAccepting([finding]),
        decline: setDeclining,
        undo: (finding) => act(() => undoFindingDecision(client, projectId, finding.id), `Undid decision on ${finding.finding_key}.`),
        correctSeverity: setRegrading,
        markDuplicate: setDuplicating,
        setEscape: setEditingEscape,
        clearEscape: (finding) =>
          act(
            () => setFindingEscape(client, projectId, finding.id, { clear: ["introduced_by", "missed_by", "missing_check"] }),
            `Cleared the escape of ${finding.finding_key}.`,
          ),
        recordCheck: setRecordingCheck,
        clearCheck: (finding) =>
          act(() => clearFindingCheck(client, projectId, finding.id), `Cleared the check recorded for ${finding.finding_key}.`),
      }
    : null;

  const wanted = opened.toLowerCase();
  const isOpened = (finding) => Boolean(wanted) && [finding.finding_key, finding.id].some((name) => name?.toLowerCase() === wanted);

  const columnsOf = ({ title, findings = [], tight, states = false }) =>
    [
      canDecide
        ? {
            key: "select",
            phone: "pick",
            header: findings.some(isDecidable) ? (
              <SelectAll bare of={title} rows={findings.filter(isDecidable)} selected={selected} onToggle={select} />
            ) : (
              <span className="visually-hidden">Select</span>
            ),
            track: "var(--checkbox-size)",
            render: (finding) =>
              isDecidable(finding) ? (
                <Checkbox
                  aria-label={`Select: ${finding.finding_key} ${finding.title}`}
                  checked={selected.has(finding.id)}
                  onChange={(event) => select([finding], event.target.checked)}
                />
              ) : null,
          }
        : null,
      {
        key: "severity",
        // Beside an opened finding there is no room for its name.
        header: tight ? <span className="visually-hidden">Severity</span> : "Severity",
        track: TRACKS.severity,
        render: (finding) => <Status tone={severityTone(finding)}>{finding.severity}</Status>,
      },
      { key: "key", header: "Key", track: TRACKS.key, render: (finding) => <Figures quiet>{finding.finding_key}</Figures> },
      {
        key: "title",
        phone: "main",
        header: "Finding",
        track: "minmax(var(--column-min-width), 1fr)",
        render: (finding) => (
          <CellLine title cutOnPhone>
            <Link
              className="row-link"
              href={openedHref(finding)}
              keepPlace
              replace={Boolean(opened)}
              data-place={finding.finding_key}
              aria-current={isOpened(finding) ? "true" : undefined}
            >
              {finding.title}
            </Link>
            {knownOf(finding).map((words) => (
              <span key={words} className="quiet">
                {words}
              </span>
            ))}
          </CellLine>
        ),
      },
      states
        ? {
            key: "state",
            header: "State",
            track: TRACKS.state,
            render: (finding) => <Status tone={stateTone(finding)}>{stateWords(finding)}</Status>,
          }
        : null,
      tight
        ? null
        : {
            key: "by",
            header: "Reported by",
            track: TRACKS.by,
            render: (finding) => (
              <CellLine cutOnPhone className="quiet">
                <span className="cell-line__text">{reporter(finding)}</span>
              </CellLine>
            ),
          },
      tight
        ? null
        : {
            key: "date",
            header: "Date",
            numeric: true,
            track: TRACKS.date,
            render: (finding) => <Figures quiet>{formatNear(finding.created_at)}</Figures>,
          },
    ].filter(Boolean);

  const table = (caption, findings, options) => (
    <Table
      caption={caption}
      className="findings__table"
      columns={columnsOf({ title: caption, findings, ...options })}
      rows={findings}
      selected={isOpened}
      finished={(finding) => !isUndecided(finding) && finding.state !== "being_fixed"}
      onRowClick={open}
    />
  );
  const group = (title, findings, count, tight, attention = false) =>
    findings.length ? (
      <Group title={title} count={count} attention={attention && canDecide}>
        {table(title, findings, { tight })}
      </Group>
    ) : null;

  // The list's first row: it stays where nothing matches, and while the list is read.
  const filters = (
    <ControlLine
      label="Filter findings"
      actions={
        canDecide && chosen.length > 0 ? (
          <>
            <span className="quiet">{chosen.length} selected</span>
            <Button disabled={busy} onClick={() => setAccepting(chosen)}>
              Accept as one task
            </Button>
          </>
        ) : null
      }
    >
      <Field
        label="Filter findings"
        hideLabel
        type="search"
        placeholder="Filter findings"
        value={filterText}
        onChange={(event) => setFilterText(event.target.value)}
        className="control-line__filter"
      />
      <Select
        aria-label="Filter by state"
        value={stateFilter}
        onChange={(event) => filterBy({ state: event.target.value === TO_DECIDE ? null : event.target.value })}
      >
        {STATE_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </Select>
      <Select aria-label="Filter by severity" value={severityFilter} onChange={(event) => filterBy({ severity: event.target.value })}>
        {SEVERITY_OPTIONS.map((option) => (
          <option key={option.value || "all"} value={option.value}>
            {option.label}
          </option>
        ))}
      </Select>
      <Button
        variant="ghost"
        className="filter-group__option"
        aria-pressed={onlyEscapes}
        onClick={() => filterBy({ only_escapes: !onlyEscapes })}
      >
        Only escapes
      </Button>
    </ControlLine>
  );

  const narrowed = Boolean(q || severityFilter || onlyEscapes);
  const nothing = list.items && !items.length;
  const waiting = list.meta?.toDecide ?? { first: 0, later: 0 };

  return (
    <Page className="findings">
      {tabLine(
        canDecide ? (
          <Button icon="plus" onClick={() => setReporting(true)}>
            Report finding
          </Button>
        ) : null,
      )}
      {notice || list.error ? (
        <p className="notice notice--error" role="alert">
          {notice?.text ?? list.error}
        </p>
      ) : null}
      <WithOpened
        item={opened}
        label="The opened finding"
        back="Findings"
        onClose={close}
        opened={
          opened ? (
            <FindingPanel
              key={opened}
              projectId={projectId}
              findingKey={opened}
              listed={items.find(isOpened) ?? null}
              revision={revision}
              may={may}
              onClose={close}
            />
          ) : null
        }
      >
        {(tight) => (
          <Section label="Findings">
            {filters}
            {placeholder ? <Table caption="Findings" hideHeader columns={columnsOf({ tight })} placeholderRows={3} /> : null}
            {group("Decide first", first, waiting.first, tight, true)}
            {group("When there is time", later, waiting.later, tight)}
            {decided.length ? (
              <Group title="Decided" count={list.total - waiting.first - waiting.later}>
                {table("Decided", decided, { tight, states: true })}
              </Group>
            ) : null}
            {nothing ? (
              <p className="empty">
                {narrowed || stateFilter !== TO_DECIDE ? "No finding matches these filters." : "No finding to decide."}{" "}
                {stateFilter === ALL_STATES ? null : (
                  <Link className="row-link" href={hrefWith({ state: ALL_STATES })} keepPlace>
                    Look in all states
                  </Link>
                )}
              </p>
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
            effect={declining?.title}
            ask="Why it is declined"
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

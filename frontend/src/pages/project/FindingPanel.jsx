import React, { useEffect } from "react";

import { getFinding } from "../../api/findings";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link, useHrefWith } from "../../app/router";
import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { Part } from "../../ui/Group";
import { formatDay, formatNear, shortSha } from "../../ui/format";
import { LongText } from "../../ui/LongText";
import { MoreMenu } from "../../ui/Menu";
import { Mono } from "../../ui/Mono";
import { Status } from "../../ui/Status";
import { DetailsList } from "../../ui/WithDetails";
import { OpenedGroup } from "../../ui/WithOpened";
import { userName } from "../shared/activityWords";
import { isDecidable, reporter, stateTone, stateWords, severityTone, titleIsInDetail } from "../shared/findingWords";

const TEXT_LINES = 12;

function escapeWaitingWords(escape) {
  if (!escape.is_escape) return escape.reason || "Not counted as an escape";
  if (escape.closed) return "Closed";
  if (!escape.waits_for?.length) return "Open escape";
  const parts = escape.waits_for.map((item) => (item === "fix" ? "the fix" : item === "check" ? "the check" : item));
  return `Waiting for ${parts.join(" and ")}`;
}

function TaskRef({ item }) {
  if (!item.exists || !item.id) return <Figures quiet>{item.task_key}</Figures>;
  return (
    <Link className="row-link" href={paths.task(item.id)}>
      {item.task_key ? <Figures quiet>{item.task_key}</Figures> : null} {item.title || ""}
    </Link>
  );
}

/** Another finding of the project, which opens in this one's place. */
function FindingRef({ finding }) {
  const hrefWith = useHrefWith();
  const key = finding.finding_key || finding.id;
  return (
    <Link className="row-link" href={hrefWith({ finding: key })} keepPlace replace>
      <Figures quiet>{key}</Figures> {finding.title || ""}
    </Link>
  );
}

function Decision({ finding }) {
  let what = finding.decision;
  if (finding.decision === "accepted" && finding.task) {
    what = (
      <>
        Accepted into <TaskRef item={finding.task} />
      </>
    );
  } else if (finding.decision === "duplicate" && finding.duplicate_of) {
    what = (
      <>
        Duplicate of <FindingRef finding={finding.duplicate_of} />
      </>
    );
  } else if (finding.decision === "declined") {
    what = `Declined${finding.decline_reason ? `: ${finding.decline_reason}` : ""}`;
  }
  const day = formatDay(finding.decided_at);
  return (
    <>
      {what}
      {finding.decided_by || day ? (
        <span className="quiet">
          , {finding.decided_by ? userName(finding.decided_by) : "user"}
          {day ? ` on ${day}` : ""}
        </span>
      ) : null}
    </>
  );
}

function Sighting({ entry }) {
  return (
    <li>
      <span className="secondary">{formatDay(entry.timestamp) || entry.timestamp}</span>, {reporter(entry)}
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
  );
}

function Escape({ finding, may }) {
  const { escape } = finding;
  return (
    <Part title="Escape">
      <DetailsList
        rows={[
          {
            key: "state",
            term: "State",
            value: <span className={escape.is_escape && !escape.closed ? "tone-attention" : undefined}>{escapeWaitingWords(escape)}</span>,
          },
          { key: "introduced", term: "Introduced by", value: <Figures>{escape.introduced_by}</Figures> },
          escape.missed_by_words ? { key: "missed", term: "Missed by", value: escape.missed_by_words } : null,
          escape.missing_check ? { key: "missing", term: "Missing check", value: escape.missing_check } : null,
          escape.check?.words ? { key: "check", term: "Check", value: escape.check.words } : null,
        ]}
      />
      {may ? (
        <div className="opened__buttons">
          <Button disabled={may.busy} onClick={() => may.setEscape(finding)}>
            Edit escape
          </Button>
          <Button variant="ghost" disabled={may.busy} onClick={() => may.clearEscape(finding)}>
            Clear escape
          </Button>
          <Button disabled={may.busy} onClick={() => may.recordCheck(finding)}>
            {escape.check ? "Update check" : "Record check"}
          </Button>
          {escape.check ? (
            <Button variant="ghost" disabled={may.busy} onClick={() => may.clearCheck(finding)}>
              Clear check
            </Button>
          ) : null}
        </div>
      ) : null}
    </Part>
  );
}

/** What a person may do with it: decide while it waits, undo what was decided. */
function Actions({ finding, may }) {
  const undecided = isDecidable(finding);
  const key = finding.finding_key;
  const more = [
    { key: "severity", icon: "edit", label: "Correct severity", onSelect: () => may.correctSeverity(finding) },
    undecided ? { key: "duplicate", icon: "link", label: "Mark duplicate", onSelect: () => may.markDuplicate(finding) } : null,
    {
      key: "escape",
      icon: "branch",
      label: finding.escape?.introduced_by ? "Edit escape" : "Set escape",
      onSelect: () => may.setEscape(finding),
    },
  ].filter(Boolean);
  return (
    <div className="opened__buttons">
      {undecided ? (
        <>
          <Button variant="primary" disabled={may.busy} aria-label={`Accept ${key}`} onClick={() => may.accept(finding)}>
            Accept
          </Button>
          <Button disabled={may.busy} aria-label={`Decline ${key}`} onClick={() => may.decline(finding)}>
            Decline
          </Button>
        </>
      ) : (
        <Button disabled={may.busy} aria-label={`Undo decision on ${key}`} onClick={() => may.undo(finding)}>
          Undo
        </Button>
      )}
      <MoreMenu ghost label={`Actions for ${key}`} triggerLabel={`Actions for ${key}`} disabled={may.busy} items={more} />
    </div>
  );
}

/**
 * One finding, opened from the list: what is wrong, what a person may do with
 * it, its evidence and where it was seen, and its place in the escape log.
 * `listed` is its row, shown until the rest is read; `may` holds what each
 * action does, and is null for a person who may not decide. A new `revision`
 * reads it again.
 */
export function FindingPanel({ projectId, findingKey, listed, revision, may, onClose }) {
  const detail = useResource(["finding", projectId, findingKey], (client, options) => getFinding(client, projectId, findingKey, options));
  const reload = detail.reload;
  useEffect(() => {
    if (revision) reload();
  }, [revision, reload]);
  const finding = detail.data ?? listed;
  const error = detail.error ? (
    <p className="notice notice--error" role="alert">
      {detail.error}
    </p>
  ) : null;
  if (!finding) {
    return (
      <OpenedGroup title={findingKey} onClose={onClose}>
        {error}
      </OpenedGroup>
    );
  }
  const found = finding.found_at?.task;
  const commit = finding.found_at?.reviewed_commit || finding.found_at?.commit;
  return (
    <OpenedGroup title={finding.finding_key} fact={<Status tone={severityTone(finding)}>{finding.severity}</Status>} onClose={onClose}>
      {error}
      {titleIsInDetail(finding) ? null : <p className="opened__title">{finding.title}</p>}
      {finding.detail ? (
        <LongText className="opened__text" lines={TEXT_LINES}>
          {finding.detail}
        </LongText>
      ) : null}
      {finding.evidence ? (
        <Part title="Evidence">
          <LongText className="opened__text" lines={TEXT_LINES}>
            {finding.evidence}
          </LongText>
        </Part>
      ) : null}
      <Part>
        <DetailsList
          rows={[
            { key: "state", term: "State", value: <Status tone={stateTone(finding)}>{stateWords(finding)}</Status> },
            finding.path ? { key: "path", term: "Where", value: <Mono>{finding.path}</Mono> } : null,
            found || commit
              ? {
                  key: "found",
                  term: "Found at",
                  value: (
                    <>
                      {found ? <TaskRef item={found} /> : null}
                      {commit ? (
                        <>
                          {found ? ", " : ""}
                          {finding.source === "review" ? "reviewed " : "commit "}
                          <Mono quiet>{shortSha(commit)}</Mono>
                        </>
                      ) : null}
                    </>
                  ),
                }
              : null,
            { key: "reported", term: "Reported", value: [formatNear(finding.created_at), reporter(finding)].filter(Boolean).join(", ") },
            finding.came_back_from
              ? { key: "recurrence", term: "Came back from", value: <FindingRef finding={finding.came_back_from} /> }
              : null,
            finding.decision ? { key: "decision", term: "Decision", value: <Decision finding={finding} /> } : null,
            finding.sighting_list?.length
              ? {
                  key: "sightings",
                  term: "Sightings",
                  value: (
                    <ul className="task-details__list">
                      {finding.sighting_list.map((entry, index) => (
                        <Sighting key={`${entry.timestamp}-${index}`} entry={entry} />
                      ))}
                    </ul>
                  ),
                }
              : null,
            finding.duplicates?.length
              ? {
                  key: "duplicates",
                  term: "Duplicates",
                  value: (
                    <ul className="task-details__list">
                      {finding.duplicates.map((duplicate) => (
                        <li key={duplicate.id}>
                          <FindingRef finding={duplicate} />
                        </li>
                      ))}
                    </ul>
                  ),
                }
              : null,
          ]}
        />
      </Part>
      {finding.escape?.introduced_by ? <Escape finding={finding} may={may} /> : null}
      {may ? (
        <Part foot>
          <Actions finding={finding} may={may} />
        </Part>
      ) : null}
    </OpenedGroup>
  );
}

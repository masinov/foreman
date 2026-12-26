import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { listWorkingCopies, removeUnusedWorkingCopies } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Table } from "../../ui/Table";
import { humanize, plural } from "../../ui/format";
import { useNotice } from "../../ui/Toast";
import { useCanChangeProject } from "./useCanChangeProject";

// A task that is finished one way or another no longer needs its copy.
const FINISHED = new Set(["done", "cancelled", "declined"]);

function whose(copy) {
  if (copy.is_integration) return <span className="secondary">Where merges land</span>;
  if (!copy.task_id) return <span className="quiet">A task that no longer exists</span>;
  return (
    <Link className="row-link" href={paths.task(copy.task_id)}>
      <Figures>{copy.task_key || copy.slug}</Figures>
    </Link>
  );
}

function state(copy) {
  if (copy.is_integration) return <span className="quiet">Always kept</span>;
  if (!copy.exists) return <span className="quiet">Folder is gone</span>;
  if (!copy.task_id || FINISHED.has(copy.task_status)) return <span className="tone-attention">Unused</span>;
  return `In use, task ${humanize(copy.task_status).toLowerCase()}`;
}

const COLUMNS = [
  { key: "whose", header: "For", render: whose },
  { key: "branch", header: "Branch", render: (copy) => (copy.branch ? <Mono quiet>{copy.branch}</Mono> : null) },
  { key: "state", header: "State", render: state },
];

/**
 * The project's working copies on this machine: how many there are against
 * the limit, what each is for, and a way to remove the ones nothing uses.
 * Removing never touches the copy merges land in or a live task's copy.
 */
export function WorkingCopies({ projectId }) {
  const client = useApiClient();
  const list = useResource(["working-copies", projectId], (apiClient, options) =>
    listWorkingCopies(apiClient, projectId, options),
  );
  const [busy, setBusy] = useState(false);
  // Removing copies is one of the project's settings: not offered to a member.
  const canChange = useCanChangeProject(projectId);
  const [notice, setNotice] = useNotice();

  async function removeUnused() {
    setBusy(true);
    setNotice(null);
    try {
      const result = await removeUnusedWorkingCopies(client, projectId);
      const removed = result?.removed?.length ?? 0;
      // Unused, but it holds work that is on no branch: kept, and said.
      const held = (result?.kept ?? []).filter((copy) => copy.holds).map((copy) => `Kept ${copy.slug}: it holds ${copy.holds}.`);
      const nothing = held.length ? "Nothing removed." : "Nothing to remove: every working copy is in use.";
      setNotice({
        error: false,
        text: [removed ? `Removed ${plural(removed, "working copy", "working copies")}.` : nothing, ...held].join(" "),
      });
      list.reload();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setBusy(false);
    }
  }

  const data = list.data;
  const forTasks = data ? data.copies.filter((copy) => !copy.is_integration).length : null;
  const unusedCount = data
    ? data.copies.filter((copy) => !copy.is_integration && (!copy.exists || !copy.task_id || FINISHED.has(copy.task_status))).length
    : 0;
  return (
    <section className="settings-section" aria-labelledby="settings-copies">
      <SectionHeading
        id="settings-copies"
        title="Working copies"
        count={forTasks ?? undefined}
        note={
          data
            ? data.limit > 0
              ? `for tasks, of at most ${data.limit} at once. Each task is worked on in its own copy of the repository.`
              : "for tasks. Each task is worked on in its own copy of the repository."
            : null
        }
        actions={
          !canChange ? null : (
          <Button
            disabled={busy || !data || unusedCount === 0}
            title={data && unusedCount === 0 ? "Every working copy is in use." : undefined}
            onClick={removeUnused}
          >
            {busy ? "Removing…" : "Remove unused"}
          </Button>
          )
        }
      />
      {list.error ? (
        <p className="notice notice--error" role="alert">
          {list.error}
        </p>
      ) : null}
      {notice ? (
        <p className="notice notice--error" role="alert">
          {notice.text}
        </p>
      ) : null}
      {data && data.copies.length > 0 ? (
        <Table caption="Working copies" columns={COLUMNS} rows={data.copies} rowKey={(copy) => copy.slug} />
      ) : null}
      {data && data.copies.length === 0 ? (
        <p className="empty">None yet. The first one is made when a task starts.</p>
      ) : null}
    </section>
  );
}

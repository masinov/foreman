import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { getFileDiff } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { CopyButton } from "../../ui/CopyButton";
import { Icon } from "../../ui/Icon";
import { LinesChanged } from "../../ui/LinesChanged";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";
import { formatCount, plural, shortSha } from "../../ui/format";
import { parseDiff } from "./diff";

const STATUS_WORDS = { added: "added", deleted: "deleted", renamed: "renamed", modified: "" };

// Folders are offered as a way to narrow the list once it is long enough to
// need one.
export const FOLDERS_FROM = 10;

/**
 * The files under `dir` (a path prefix ending in "/", or "" for all), and the
 * folders directly inside it with what changed in each.
 */
export function scopeOf(files, dir) {
  const inside = files.filter((file) => file.path.startsWith(dir));
  const folders = new Map();
  for (const file of inside) {
    const rest = file.path.slice(dir.length);
    const slash = rest.indexOf("/");
    if (slash === -1) continue;
    const name = rest.slice(0, slash);
    const folder = folders.get(name) ?? { name, path: `${dir}${name}/`, files: 0, added: 0, deleted: 0 };
    folder.files += 1;
    folder.added += file.added || 0;
    folder.deleted += file.deleted || 0;
    folders.set(name, folder);
  }
  return { files: inside, folders: [...folders.values()] };
}

/** "a/b/" as the steps of a breadcrumb: [{ name: "a", path: "a/" }, { name: "b", path: "a/b/" }]. */
function stepsOf(dir) {
  const names = dir.split("/").filter(Boolean);
  return names.map((name, index) => ({ name, path: `${names.slice(0, index + 1).join("/")}/` }));
}

function FolderCrumbs({ dir, onPick }) {
  const steps = stepsOf(dir);
  return (
    <nav className="folder-crumbs" aria-label="Folder">
      <ol className="folder-crumbs__list">
        <li className="folder-crumbs__item">
          {dir ? (
            <button type="button" className="folder-crumbs__step" onClick={() => onPick("")}>
              All files
            </button>
          ) : (
            <span aria-current="true">All files</span>
          )}
        </li>
        {steps.map((step, index) => (
          <li className="folder-crumbs__item" key={step.path}>
            {index === steps.length - 1 ? (
              <Mono aria-current="true">{step.name}</Mono>
            ) : (
              <button type="button" className="folder-crumbs__step" onClick={() => onPick(step.path)}>
                <Mono>{step.name}</Mono>
              </button>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

// How many lines are laid out together. The browser leaves out the blocks that
// are not in sight, so a diff of thousands of lines opens as fast as a short one.
export const LINES_TOGETHER = 100;

// A line of these alone is as wide as its characters are many. Any other (Chinese,
// emoji, a combining accent) is as wide as the browser draws it.
const PLAIN = /^[\t\x20-\x7e]*$/;

/** How many characters wide a line is, a tab taking it to the next multiple of eight. */
function widthOf(text) {
  let width = 0;
  for (const character of text) width += character === "\t" ? 8 - (width % 8) : 1;
  return width;
}

/** How wide the widest of `lines` is drawn in `diff`'s face, in its characters; 0 where nothing is drawn. */
function drawnWidthOf(lines, diff) {
  const ruler = document.createElement("div");
  ruler.className = "diff__ruler";
  const text = document.createElement("span");
  text.textContent = lines.join("\n");
  const character = document.createElement("span");
  character.textContent = "0";
  ruler.append(text, character);
  diff.parentElement.append(ruler);
  const one = character.getBoundingClientRect().width;
  const width = text.getBoundingClientRect().width;
  ruler.remove();
  return one ? Math.ceil(width / one) : 0;
}

export function DiffLines({ rows }) {
  const ref = useRef(null);
  // A block out of sight does not say how wide it is, and cuts what goes past
  // it: the longest line gives the width of them all from the start.
  useLayoutEffect(() => {
    let shown = true;
    const lines = rows.map((row) => row.text);
    const other = lines.filter((line) => !PLAIN.test(line));
    const widest = (some) => some.reduce((most, line) => Math.max(most, widthOf(line)), 0);
    const counted = widest(lines.filter((line) => PLAIN.test(line)));
    function measure() {
      const drawn = other.length ? drawnWidthOf(other, ref.current) || widest(other) : 0;
      ref.current.style.setProperty("--diff-longest", String(Math.max(counted, drawn)));
    }
    measure();
    // Measured in a face that is still on its way, they are measured again in it.
    if (other.length && document.fonts?.status === "loading") {
      document.fonts.ready.then(() => {
        if (shown) measure();
      });
    }
    return () => {
      shown = false;
    };
  }, [rows]);
  const blocks = [];
  for (let at = 0; at < rows.length; at += LINES_TOGETHER) blocks.push(rows.slice(at, at + LINES_TOGETHER));
  return (
    // A line longer than the page is wide scrolls in here, by the keyboard too.
    <div className="diff-scroll" role="group" aria-label="Diff" tabIndex={0}>
      <table className="diff" ref={ref}>
        <caption className="visually-hidden">Lines changed. A plus sign marks an added line, a minus sign a removed one.</caption>
        {blocks.map((block, index) => (
          <tbody key={index} className={block.length === LINES_TOGETHER ? "diff__block" : undefined}>
            {block.map((row, line) => (
              <tr key={line} className={`diff__line diff__line--${row.kind}`}>
                <td className="diff__number">{row.oldLine ?? ""}</td>
                <td className="diff__number">{row.newLine ?? ""}</td>
                <td className="diff__sign">{row.sign}</td>
                <td className="diff__text">{row.text}</td>
              </tr>
            ))}
          </tbody>
        ))}
      </table>
    </div>
  );
}

/** What was changed in a file: "+41 −12", or that it has no lines. */
function FileLines({ file }) {
  if (file.binary) return <span className="quiet">binary</span>;
  return <LinesChanged added={file.added} removed={file.deleted} />;
}

/** A path in one line. Where there is no room its folders are cut, not the file's name. */
function FilePath({ path }) {
  const name = path.lastIndexOf("/") + 1;
  return (
    <span className="file-path">
      {name ? <span className="file-path__folders">{path.slice(0, name)}</span> : null}
      <span className="file-path__name">{path.slice(name)}</span>
    </span>
  );
}

// The diff is read again when the branch's head moves, not on every event of
// a running task: the lines only change when a commit does.
function FileDiff({ taskId, file, head, onBack }) {
  const diff = useResource(["task-diff", taskId, file.path, head], (client, options) =>
    getFileDiff(client, taskId, file.path, options),
  );
  const text = diff.data?.diff ?? null;
  const rows = useMemo(() => (text === null ? [] : parseDiff(text)), [text]);
  return (
    <>
      <div className="task-diff__head">
        {/* Where the list is over the diff, the way back to it. */}
        <Button small variant="ghost" icon="up" className="task-diff__back" onClick={onBack}>
          Files
        </Button>
        <h2 className="task-diff__path" id="task-diff" tabIndex={-1}>
          <Mono>{file.path}</Mono>
        </h2>
        <span className="task-diff__lines">
          <FileLines file={file} />
        </span>
        <CopyButton small variant="ghost" icon="link" text={file.path} label="Copy path" />
      </div>
      {file.old_path ? (
        <p className="task-diff__said quiet">
          renamed from <Mono>{file.old_path}</Mono>
        </p>
      ) : null}
      {diff.error ? (
        <p className="notice notice--error" role="alert">
          {diff.error}
        </p>
      ) : null}
      {diff.data?.truncated ? (
        <p className="notice" role="status">
          This diff is {formatCount(diff.data.total_chars)} characters long; the first {formatCount(diff.data.cap_chars)} are shown.
        </p>
      ) : null}
      {diff.data && rows.length === 0 ? (
        <p className="empty">
          {file.binary ? "A binary file. There are no lines to show." : "No line changed in this file; only its name or mode did."}
        </p>
      ) : null}
      {rows.length ? <DiffLines rows={rows} /> : null}
    </>
  );
}

/** Which commits are compared, after the number of files. */
function Compared({ changes }) {
  const base = changes.base;
  const head = shortSha(changes.head?.sha);
  if (!head || !base?.branch) return null;
  if (changes.merged_as) {
    return (
      <>
        , merged into {base.branch} as <Mono>{head}</Mono>
      </>
    );
  }
  return (
    <>
      {" "}
      at <Mono>{head}</Mono>, against {base.branch}
      {base.sha ? (
        <>
          {" "}
          at <Mono>{shortSha(base.sha)}</Mono>
        </>
      ) : null}
    </>
  );
}

/**
 * Changes: the files the branch changed, hanging from the tabs' line, and the
 * picked one's diff in the rest of the page. The first file is selected until
 * another is picked. Where there is no room for the two side by side the list
 * comes first: picking a file goes to its diff, and Files goes back.
 */
export function ChangesTab({ task, changes, sawDiff }) {
  const [picked, setPicked] = useState(null);
  const [dir, setDir] = useState("");
  // Grows with every pick a person makes; the page then goes to the diff.
  const [picks, setPicks] = useState(0);
  const listRef = useRef(null);
  const diffRef = useRef(null);
  const data = changes.data;
  // Opening the diff is looking at the branch at the head it was read at: an
  // approval from this page names that commit (`useSeenGateVersion`). Once
  // per opening; a later reload does not change what was looked at.
  const reported = useRef(false);
  const readAt = data?.merged_as ? null : (data?.head?.sha ?? null);
  useEffect(() => {
    if (reported.current || !readAt) return;
    reported.current = true;
    sawDiff?.(readAt);
  }, [readAt, sawDiff]);
  // The first file is picked once and then stays picked. While an agent is
  // still committing, the list changes under the reader; what they are
  // looking at must not.
  const first = data?.files?.[0]?.path ?? null;
  useEffect(() => {
    if (picked === null && first !== null) setPicked(first);
  }, [picked, first]);
  useEffect(() => {
    const list = listRef.current;
    const diff = diffRef.current;
    if (!picks || !list || !diff) return;
    const at = diff.getBoundingClientRect();
    const under = at.left === list.getBoundingClientRect().left;
    // Beside the list, only a diff scrolled past its start is brought back to it.
    if (!under && at.top >= 0) return;
    diff.scrollIntoView?.({ block: "start" });
    if (under) diff.querySelector("h2")?.focus({ preventScroll: true });
  }, [picks]);

  function pick(path) {
    setPicked(path);
    setPicks((count) => count + 1);
  }

  /** From the diff to the file it is of, in the list over it; to the list where a folder hides it. */
  function backToFiles() {
    const button = listRef.current?.querySelector('.file-pick[aria-pressed="true"]');
    (button ?? listRef.current)?.scrollIntoView?.({ block: button ? "center" : "start" });
    (button ?? listRef.current?.querySelector("button"))?.focus({ preventScroll: true });
  }

  if (!data) {
    return changes.error ? (
      <p className="notice notice--error" role="alert">
        {changes.error}
      </p>
    ) : null;
  }
  if (data.files.length === 0) {
    return <p className="empty">{data.empty_reason || "The branch changes no file yet."}</p>;
  }
  const selected = data.files.find((file) => file.path === picked) ?? data.files[0];
  const scope = scopeOf(data.files, dir);
  // A folder that no longer has a changed file in it falls back to everything.
  const shown = scope.files.length ? scope : scopeOf(data.files, "");
  const here = scope.files.length ? dir : "";
  const offerFolders = shown.folders.length > 0 && (here !== "" || data.files.length >= FOLDERS_FROM);

  const columns = [
    {
      key: "file",
      header: "File",
      fill: true,
      render: (file) => (
        <button
          type="button"
          className="file-pick task-files__pick"
          aria-pressed={file === selected}
          aria-label={file.path.slice(here.length)}
          title={file.path}
          onClick={() => pick(file.path)}
        >
          <FilePath path={file.path.slice(here.length)} />
        </button>
      ),
    },
    {
      key: "status",
      header: "Status",
      className: "task-files__status",
      render: (file) => STATUS_WORDS[file.status] || null,
    },
    {
      key: "lines",
      phone: "end",
      header: "Lines changed",
      numeric: true,
      className: "task-files__lines",
      render: (file) => <FileLines file={file} />,
    },
  ];

  return (
    <div className="task-changes">
      <Section className="task-changes__files" id="task-files" title="Files" hideTitle ref={listRef}>
        <p className="task-changes__compared">
          {plural(data.files.length, "file")}
          <Compared changes={data} />
        </p>
        {offerFolders || here ? <FolderCrumbs dir={here} onPick={setDir} /> : null}
        {offerFolders ? (
          <ul className="folder-list" aria-label="Folders">
            {shown.folders.map((folder) => (
              <li key={folder.path}>
                <button type="button" className="folder-pick" onClick={() => setDir(folder.path)}>
                  <Icon name="folder" />
                  <span className="folder-pick__name">{folder.name}</span>
                  <span className="quiet">{plural(folder.files, "file")}</span>
                  <LinesChanged className="folder-pick__lines" added={folder.added} removed={folder.deleted} />
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <Table
          caption="Files changed"
          className="task-files"
          compact
          columns={columns}
          rows={shown.files}
          rowKey={(file) => file.path}
          selected={(file) => file === selected}
          onRowClick={(file) => pick(file.path)}
          hideHeader
        />
      </Section>
      <section className="task-changes__diff" aria-labelledby="task-diff" ref={diffRef}>
        <FileDiff key={selected.path} taskId={task.id} file={selected} head={data.head?.sha ?? null} onBack={backToFiles} />
      </section>
    </div>
  );
}

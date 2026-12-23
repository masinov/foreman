import { listBacklog } from "./backlog";
import { getFinding, listFindings } from "./findings";
import { getNote, listNotes } from "./notes";
import { listProjectTasks } from "./projects";
import { getTask } from "./tasks";

// Finding a thing by its key, or by words of its title, from the routes there
// are (navigation question 18). Every one answers only what the person may
// see, and `projects` is the workspace's list, which is theirs too: a key of
// another project answers as one that does not exist.

export const FOUND = { task: "task", sprint: "sprint", finding: "finding", note: "note" };

/** The fewest characters that are searched as words. */
export const LEAST_WORDS = 2;

const KEY = /^[a-z0-9]+-([fn]?)\d+$/i;
const SPRINT = /^sprint\s+(\d+)$/i;
const PAGE = 200;
const BACKLOG_STATUSES = ["filed", "accepted", "declined"];

/** What a text names by its key: `{ kind, key }`, or null when it is not a key. */
export function readKey(text) {
  const key = String(text ?? "").trim();
  const thing = KEY.exec(key);
  if (thing) return { kind: { f: FOUND.finding, n: FOUND.note }[thing[1].toLowerCase()] ?? FOUND.task, key: key.toUpperCase() };
  const sprint = SPRINT.exec(key);
  return sprint ? { kind: FOUND.sprint, key: `Sprint ${sprint[1]}` } : null;
}

/** What tells one found thing from every other. */
export const foundId = ({ kind, id }) => `${kind}:${id}`;

const taskFound = (projectId, task) => ({
  kind: FOUND.task,
  id: task.id,
  key: task.task_key ?? task.key,
  title: task.title,
  status: task.status,
  projectId,
});
const sprintFound = (projectId, sprint) => ({ kind: FOUND.sprint, id: sprint.id, key: null, title: sprint.title, status: sprint.status, projectId });
const findingFound = (projectId, finding) => ({
  kind: FOUND.finding,
  id: finding.id,
  key: finding.finding_key,
  title: finding.title,
  status: finding.state_words,
  projectId,
});
// A note has no title: its text stands for one.
const noteFound = (projectId, note) => ({ kind: FOUND.note, id: note.id, key: note.note_key, title: note.text, status: note.state, projectId });

function orNothing(error) {
  if (error?.status === 404) return null;
  throw error;
}

/** Every row of a paged list. */
async function everyPage(load) {
  const rows = [];
  for (;;) {
    const { items, total } = await load({ limit: PAGE, offset: rows.length });
    rows.push(...items);
    if (!items.length || rows.length >= total) return rows;
  }
}

// What is found for the same words: a title that begins with them, then one
// that has them together, then one that has each somewhere.
function closeness(title, phrase) {
  const at = title.toLowerCase().indexOf(phrase);
  if (at === 0) return 0;
  return at > 0 ? 1 : 2;
}
const KIND_ORDER = [FOUND.sprint, FOUND.task, FOUND.finding, FOUND.note];
const numberOf = (found) => Number(/(\d+)$/.exec(found.key ?? "")?.[1] ?? 0);

/**
 * Looks things up in `projects` (`[{ id }]`, in the order the answers come).
 * What it reads whole (a project's tasks, backlog and notes) it reads once, so
 * keep one for as long as a person types and make a new one the next time.
 */
export function createFinder(client, projects) {
  const read = new Map();
  function once(name, load) {
    if (!read.has(name)) {
      const answer = load();
      answer.catch(() => read.delete(name));
      read.set(name, answer);
    }
    return read.get(name);
  }
  const tasksOf = (projectId) => once(`tasks:${projectId}`, () => listProjectTasks(client, projectId));
  const notesOf = (projectId) => once(`notes:${projectId}`, () => listNotes(client, projectId));
  const backlogOf = (projectId) =>
    once(`backlog:${projectId}`, () => everyPage((page) => listBacklog(client, projectId, { statuses: BACKLOG_STATUSES, ...page })));
  const findingsOf = (projectId, q) =>
    once(`findings:${projectId}:${q}`, () => everyPage((page) => listFindings(client, projectId, { q, ...page })));

  async function inEach(find) {
    return (await Promise.all(projects.map(({ id }) => find(id)))).flat().filter(Boolean);
  }

  /** A key two of the person's projects carry: the server names no task for it. */
  function tasksOfEach(key) {
    const same = (task) => (task.task_key ?? task.key)?.toUpperCase() === key;
    return inEach(async (id) => {
      const [{ tasks }, backlog] = await Promise.all([tasksOf(id), backlogOf(id)]);
      return [...tasks, ...backlog].filter(same).map((task) => taskFound(id, task));
    });
  }

  async function byKey(text, options) {
    const named = readKey(text);
    if (!named) return [];
    const { kind, key } = named;
    if (kind === FOUND.finding) {
      return inEach((id) => getFinding(client, id, key, options).then((finding) => findingFound(id, finding), orNothing));
    }
    if (kind === FOUND.note) return inEach((id) => getNote(client, id, key, options).then((note) => noteFound(id, note), orNothing));
    if (kind === FOUND.sprint) {
      const title = new RegExp(`^${key}\\b`, "i");
      return inEach(async (id) => (await tasksOf(id)).sprints.filter((sprint) => title.test(sprint.title)).map((sprint) => sprintFound(id, sprint)));
    }
    try {
      const task = await getTask(client, key, options);
      return [taskFound(task.project_id, task)];
    } catch (error) {
      if (error?.code === "invalid_request") return tasksOfEach(key);
      return orNothing(error) ?? [];
    }
  }

  /**
   * What in one project has every word of `text` in its title, the closest
   * first. The backlog is the slowest to read: without `backlog` the rest is
   * answered before it has come.
   */
  async function byWords(text, projectId, { backlog: withBacklog = true } = {}) {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    const phrase = words.join(" ");
    // A finding comes with all its text, so the server picks them. It looks for
    // one run of characters: the longest word leaves the least to read.
    const q = words.reduce((longest, word) => (word.length > longest.length ? word : longest), "");
    const slowest = backlogOf(projectId);
    const [{ sprints, tasks }, { notes }, findings, backlog] = await Promise.all([
      tasksOf(projectId),
      notesOf(projectId),
      findingsOf(projectId, q),
      withBacklog ? slowest : [],
    ]);
    return [
      // Newest first, as their keys put the others.
      ...sprints.map((sprint) => sprintFound(projectId, sprint)).reverse(),
      ...[...tasks, ...backlog].map((task) => taskFound(projectId, task)),
      ...findings.map((finding) => findingFound(projectId, finding)),
      ...notes.map((note) => noteFound(projectId, note)),
    ]
      .filter(({ title }) => words.every((word) => title.toLowerCase().includes(word)))
      .sort(
        (a, b) =>
          closeness(a.title, phrase) - closeness(b.title, phrase) ||
          KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind) ||
          numberOf(b) - numberOf(a),
      );
  }

  return { byKey, byWords };
}

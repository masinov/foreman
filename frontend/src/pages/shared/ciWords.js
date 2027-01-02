// What CI said of the default branch, in words. A job's name is text from
// outside Foreman: it is in quotes, shown as text, and never a link of its own.

/** The jobs that failed, the first few by name: `"tests" and "lint"`, `"a", "b", "c" and 2 more`. */
export function jobNames(jobs, shown = 3) {
  const names = (jobs ?? []).slice(0, shown).map((job) => `"${job.name}"`);
  const more = (jobs?.length ?? 0) - names.length;
  if (more > 0) names.push(`${more} more`);
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : (names[0] ?? "A job");
}

/** The tasks merged with a commit, the first few by key and title, or that there is none. */
export function mergedWith(tasks, shown = 3) {
  if (!tasks?.length) return "No task was merged with it";
  const names = tasks.slice(0, shown).map((task) => [task.task_key, task.title].filter(Boolean).join(" "));
  if (tasks.length > shown) names.push(`${tasks.length - shown} more`);
  return `Merged with ${names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0]}`;
}

import { queryString, segment } from "./client";

/** Severities, states and escape check layers from ADR-0045. */
export const FINDING_SEVERITIES = ["S1", "S2", "S3", "S4"];

export const UNDECIDED_FINDING_STATES = new Set(["open", "open_again"]);

export const MISSED_BY_OPTIONS = [
  { value: "criteria", label: "Criteria or plan" },
  { value: "tests", label: "Tests" },
  { value: "review", label: "Review" },
  { value: "caught_by_review", label: "A review already caught it, in a finding that did not stop the merge" },
  { value: "person", label: "A person's gate" },
  { value: "no_check", label: "No check exists yet" },
];

/**
 * List a project's findings, open first and then by severity. Returns `{ items,
 * total, meta }` for `usePagedList`; `meta.toDecide` is how many of the
 * matches wait for a person, `first` the S1 and S2 and `later` the rest. The
 * long texts (detail and evidence) are left out: `getFinding` has them.
 */
export function listFindings(
  client,
  projectId,
  { states = [], severities = [], onlyEscapes = false, q = "", limit, offset, ...options } = {},
) {
  const qs = queryString({
    state: states.length ? states.join(",") : undefined,
    severity: severities.length ? severities.join(",") : undefined,
    only_escapes: onlyEscapes ? "true" : undefined,
    q: q || undefined,
    brief: "true",
    limit,
    offset,
  });
  return client.get(`/projects/${segment(projectId)}/findings${qs}`, options).then((payload) => ({
    items: payload?.findings ?? [],
    total: payload?.total ?? 0,
    meta: {
      counts: payload?.counts ?? {},
      toDecide: payload?.to_decide ?? { first: 0, later: 0 },
      canDecide: payload?.can_decide !== false,
    },
  }));
}

/** One finding with its detail, sightings, duplicates and events. */
export function getFinding(client, projectId, findingRef, options) {
  return client.get(`/projects/${segment(projectId)}/findings/${segment(findingRef)}`, options);
}

/** Report a finding; an exact repeat lands as a sighting on the existing one. */
export function reportFinding(client, projectId, body, options) {
  return client.post(`/projects/${segment(projectId)}/findings`, body, options);
}

/** Accept one or more findings into one new fix task (FOR-136: always a new task). */
export function acceptFindings(client, projectId, { findings, title, labels } = {}, options) {
  const body = { findings };
  if (title) body.title = title;
  if (labels?.length) body.labels = labels;
  return client.post(`/projects/${segment(projectId)}/findings/accept`, body, options);
}

export function declineFinding(client, projectId, findingRef, { reason }, options) {
  return client.post(`/projects/${segment(projectId)}/findings/${segment(findingRef)}/decline`, { reason }, options);
}

export function markDuplicate(client, projectId, findingRef, { of }, options) {
  return client.post(`/projects/${segment(projectId)}/findings/${segment(findingRef)}/duplicate`, { of }, options);
}

export function correctSeverity(client, projectId, findingRef, { severity }, options) {
  return client.post(
    `/projects/${segment(projectId)}/findings/${segment(findingRef)}/severity`,
    { severity },
    options,
  );
}

export function undoFindingDecision(client, projectId, findingRef, options) {
  return client.post(`/projects/${segment(projectId)}/findings/${segment(findingRef)}/undo`, {}, options);
}

export function setFindingEscape(client, projectId, findingRef, body, options) {
  return client.post(`/projects/${segment(projectId)}/findings/${segment(findingRef)}/escape`, body, options);
}

export function recordFindingCheck(client, projectId, findingRef, body, options) {
  return client.post(`/projects/${segment(projectId)}/findings/${segment(findingRef)}/check`, body, options);
}

export function clearFindingCheck(client, projectId, findingRef, options) {
  return client.post(`/projects/${segment(projectId)}/findings/${segment(findingRef)}/check/clear`, {}, options);
}

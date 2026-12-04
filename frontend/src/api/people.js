import { segment } from "./client";

/**
 * People (ADR-0050): the accounts of the server, which an administrator
 * manages, and the owners and members of one project, which its owners and
 * administrators manage. Each write is the operation the CLI has
 * (`foreman user`, `foreman member`) on the same service.
 */

/** What a person is in a project, as `your_role` and a member's `role` say it. */
export const PROJECT_ROLES = {
  administrator: "administrator",
  owner: "owner",
  member: "member",
};

/**
 * Whether the person may change what only a project's owners and
 * administrators change (its settings, people, tokens and channels). Only a
 * member is held back: a project read before roles existed says nothing.
 */
export function canChangeProject(project) {
  return project?.your_role !== PROJECT_ROLES.member;
}

const person = (personId) => `/people/${segment(personId)}`;
const members = (projectId) => `/projects/${segment(projectId)}/members`;

/** Every account, for an administrator. Anyone else is refused with status 403. */
export function listPeople(client, options) {
  return client.get("/people", options).then((payload) => payload?.people ?? []);
}

/**
 * Make an account. Answers `{ person, link_path, expires_at }`: the link is
 * where the person sets their password, works once and is never shown again.
 */
export function addPerson(client, { login, name, isAdministrator = false }, options) {
  return client.post("/people", { login, name, is_administrator: isAdministrator }, options);
}

/** End a person's sessions and make a new link, in the shape `addPerson` answers. */
export function resetPassword(client, personId, options) {
  return client.post(`${person(personId)}/reset-password`, undefined, options);
}

/** Answers `{ person }`. Refused for the only administrator and for a project's only owner. */
export function disablePerson(client, personId, options) {
  return client.post(`${person(personId)}/disable`, undefined, options);
}

/** Answers `{ person }`. */
export function enablePerson(client, personId, options) {
  return client.post(`${person(personId)}/enable`, undefined, options);
}

/** Answers `{ person }`. Refused when it would leave no administrator who can sign in. */
export function setAdministrator(client, personId, isAdministrator, options) {
  return client.post(`${person(personId)}/administrator`, { is_administrator: isAdministrator }, options);
}

function listing(payload) {
  return {
    members: payload?.members ?? [],
    roles: payload?.roles ?? [],
    yourRole: payload?.your_role ?? null,
    canManage: Boolean(payload?.can_manage),
  };
}

/**
 * A project's people, owners first: `{ members, roles, yourRole, canManage }`.
 * Every change below answers the same listing, as it is after the change.
 */
export function listMembers(client, projectId, options) {
  return client.get(members(projectId), options).then(listing);
}

export function addMember(client, projectId, { login, role }, options) {
  return client.post(members(projectId), { login, role }, options).then(listing);
}

export function setMemberRole(client, projectId, personId, role, options) {
  return client.patch(`${members(projectId)}/${segment(personId)}`, { role }, options).then(listing);
}

export function removeMember(client, projectId, personId, options) {
  return client.delete(`${members(projectId)}/${segment(personId)}`, options).then(listing);
}

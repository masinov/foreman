import { segment } from "./client";

// Proposals: changes the manager proposes; nothing happens until a person
// confirms (ADR-0022). A proposal is
//   { id, project_id, state, proposed_by, reason, operations, leaves, names,
//     created_at, decided_by, decided_at, outcome, on_behalf_of, mandate_id, waits }
// with `state` one of proposed, confirmed, declined, failed, and `outcome`
// (once decided) carrying a `sentence` that says what happened. While the
// manager is in charge of the project, what it may decide alone is applied at
// once (`decided_by` "agent:manager", under `mandate_id`, for `on_behalf_of`),
// and `waits.sentence` says what made any other wait.

export function getProposal(client, proposalId, options) {
  return client.get(`/proposals/${segment(proposalId)}`, options);
}

/** Apply it as the person confirming. Answers the proposal, `confirmed` or `failed`. */
export function confirmProposal(client, proposalId, options) {
  return client.post(`/proposals/${segment(proposalId)}/confirm`, {}, options);
}

/** Decline it; nothing changes. Answers the proposal, `declined`. */
export function declineProposal(client, proposalId, options) {
  return client.post(`/proposals/${segment(proposalId)}/decline`, {}, options);
}

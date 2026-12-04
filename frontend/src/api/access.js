import { segment } from "./client";

/**
 * Who is acting, what can reach Foreman and where it speaks: the reads and
 * writes behind workspace settings. Each write is the operation the CLI has
 * (`foreman token`, `foreman notify`) on the same service. Signing in and out,
 * and setting a password from a link, are here too.
 */

/**
 * Who is signed in: `{ authentication: "account", person_id, login, name,
 * is_administrator, can_sign_out, identity_provider }`. Rejects with status
 * 401 when nobody is.
 */
export function getSession(client, options) {
  return client.get("/session", options);
}

/** `{ database_path, version, address }` of the machine the server runs on. */
export function getMachine(client, options) {
  return client.get("/machine", options);
}

/** The agent backends found on this machine and the models roles ask them for. */
export function listRunners(client, options) {
  return client.get("/runners", options).then((payload) => payload?.runners ?? []);
}

/** Every role definition, with the file it is read from. */
export function listRoles(client, options) {
  return client.get("/roles", options).then((payload) => payload?.roles ?? []);
}

/** API tokens across projects, newest first, and the scopes a token may carry. */
export function listTokens(client, options) {
  return client
    .get("/tokens", options)
    .then((payload) => ({ tokens: payload?.tokens ?? [], scopes: payload?.scopes ?? [] }));
}

/**
 * Create a token. The answer carries `secret`, which the server never shows
 * again. `responsible` (a person's id or login) is who the work it files is
 * the responsibility of; left out, that is the project's owners.
 */
export function createToken(client, projectId, { name, scopes, responsible }, options) {
  const body = { name, scopes };
  if (responsible) body.responsible = responsible;
  return client.post(`/projects/${segment(projectId)}/tokens`, body, options);
}

export function revokeToken(client, tokenId, options) {
  return client.post(`/tokens/${segment(tokenId)}/revoke`, undefined, options);
}

/** Notification channels across projects, and the kinds a channel may be. */
export function listChannels(client, options) {
  return client
    .get("/notification-channels", options)
    .then((payload) => ({ channels: payload?.channels ?? [], kinds: payload?.kinds ?? [] }));
}

export function createChannel(client, projectId, { name, url, kind, secretEnv }, options) {
  const body = { name, url };
  if (kind) body.kind = kind;
  if (secretEnv) body.secret_env = secretEnv;
  return client.post(`/projects/${segment(projectId)}/notification-channels`, body, options);
}

export function deleteChannel(client, channelId, options) {
  return client.delete(`/notification-channels/${segment(channelId)}`, options);
}

/**
 * The signed-in person's own tokens, newest first, revoked and expired ones
 * included: `{ id, name, kind, created_at, expires_at, last_used_at,
 * revoked_at }`. `kind` is "personal" (made here, for a script) or "cli" (a
 * sign-in of the command line).
 */
export function listOwnTokens(client, options) {
  return client.get("/session/tokens", options).then((payload) => payload?.tokens ?? []);
}

/** Make a token for a script. The answer carries `secret`, which the server never shows again. */
export function createOwnToken(client, { name, expiresInDays }, options) {
  const body = { name };
  if (expiresInDays !== undefined && expiresInDays !== null) body.expires_in_days = expiresInDays;
  return client.post("/session/tokens", body, options);
}

export function revokeOwnToken(client, tokenId, options) {
  return client.post(`/session/tokens/${segment(tokenId)}/revoke`, undefined, options);
}

const deviceCode = (userCode) => `/auth/device/codes/${segment(userCode)}`;

/**
 * The sign-in of a command line that waits under a code: `{ user_code,
 * client_name, created_at, expires_at }`. Rejects with status 404 when no
 * sign-in waits with it (wrong, run out or already answered).
 */
export function getDeviceSignIn(client, userCode, options) {
  return client.get(deviceCode(userCode), options);
}

/** Let the command line sign in as the signed-in person. */
export function approveDeviceSignIn(client, userCode, options) {
  return client.post(`${deviceCode(userCode)}/approve`, undefined, options);
}

/** Refuse it: the command line is not signed in. */
export function refuseDeviceSignIn(client, userCode, options) {
  return client.post(`${deviceCode(userCode)}/deny`, undefined, options);
}

// The requests below are made by someone who is not signed in yet, so a 401
// among their answers is theirs to show, not a session that ended.
const SIGNED_OUT = { ownRefusal: true };

/**
 * Sign in. Resolves with the session (the server sets its cookie on the
 * answer); rejects with the API's sentence when the login or the password is
 * wrong, or after too many wrong attempts.
 */
export function signIn(client, { login, password }, options) {
  return client.post("/auth/sign-in", { login, password }, { ...options, ...SIGNED_OUT });
}

/** End this browser's session. */
export function signOut(client, options) {
  return client.post("/auth/sign-out", undefined, options);
}

/**
 * Who a link to set a password is for: `{ login, name, has_password }`.
 * Rejects with status 404 when the link has been used, has expired or never
 * existed.
 */
export function getPasswordLink(client, secret, options) {
  return client.get(`/auth/password-links/${segment(secret)}`, { ...options, ...SIGNED_OUT });
}

/** Set the password the link is for. Resolves with the session: the person is signed in. */
export function setPasswordWithLink(client, secret, password, options) {
  return client.post(`/auth/password-links/${segment(secret)}`, { password }, { ...options, ...SIGNED_OUT });
}

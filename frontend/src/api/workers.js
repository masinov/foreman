/**
 * The server's workers, for an administrator (ADR-0047 section 4): each with
 * the step it runs now, what it offers and when it was last heard from. Anyone
 * else is refused with status 403.
 */
export function listWorkers(client, options) {
  return client.get("/workers", options).then((payload) => payload?.workers ?? []);
}

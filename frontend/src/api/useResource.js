import { useCallback, useEffect, useRef, useState } from "react";

import { useApiClient, useDataRefresh } from "./ApiProvider";
import { errorSentence } from "./client";

function keyOf(key) {
  return typeof key === "string" ? key : JSON.stringify(key);
}

// What each resource last loaded, per API client. A page that mounts with a
// key another page already loaded starts from that value and refreshes it,
// so moving between pages does not blank what is already known (a project's
// name, a sprint's title) while the same request is repeated.
const caches = new WeakMap();

function cacheOf(client) {
  let cache = caches.get(client);
  if (!cache) {
    cache = new Map();
    caches.set(client, cache);
  }
  return cache;
}

// The requests started in the pass that is running now, per API client. The
// frame, its bar and the page often show the same thing (the workspace, a
// sprint), and are drawn and refreshed together: they share one request.
// Only within one pass: a later reload always asks again, so an answer from
// before a change is never taken for one after it.
const started = new WeakMap();

/** Load `key`, or join the request for it that this pass already started. `leave()` aborts it when the last one leaves. */
function join(client, key, load) {
  let requests = started.get(client);
  if (!requests) {
    requests = new Map();
    started.set(client, requests);
  }
  let request = requests.get(key);
  if (!request) {
    const controller = new AbortController();
    request = { users: 0, controller, answer: Promise.resolve().then(() => load(client, { signal: controller.signal })) };
    requests.set(key, request);
    const mine = request;
    queueMicrotask(() => {
      if (requests.get(key) === mine) requests.delete(key);
    });
  }
  const joined = request;
  joined.users += 1;
  return {
    answer: joined.answer,
    leave() {
      joined.users -= 1;
      if (joined.users > 0) return;
      joined.controller.abort();
      if (requests.get(key) === joined) requests.delete(key);
    },
  };
}

/**
 * Forget what was loaded for each of the given keys (and any key that
 * continues one), so the next page to ask starts with nothing, not with a
 * figure from before a change. Use it after a change that makes a cached
 * page wrong (a deleted task's sprint counts), just before moving there.
 */
export function useForgetResources() {
  const client = useApiClient();
  return useCallback(
    (...keys) => {
      const cache = cacheOf(client);
      for (const key of keys) {
        const exact = keyOf(key);
        const continued = typeof key === "string" ? null : `${exact.slice(0, -1)},`;
        for (const stored of [...cache.keys()]) {
          if (stored === exact || (continued && stored.startsWith(continued))) cache.delete(stored);
        }
      }
    },
    [client],
  );
}

/**
 * Load one resource and keep it current.
 *
 * `key` names the resource (`["project", id]`); a new key starts a new
 * request. `load(client, { signal })` returns a promise of the data.
 *
 * Returns `{ data, error, loading, reload }`:
 * - `data` is the last value loaded for this key, kept while a reload runs,
 *   and available at once when anything loaded the same key before;
 * - `error` is a sentence from the API's error envelope, or null;
 * - a response that arrives after a newer request was started is ignored;
 * - `reload()` starts a new request for the same key, and so does every
 *   `refresh()` from `useDataRefresh` (after a change the page did not make
 *   through this resource, such as confirming a manager's proposal).
 *
 * Parts of one page that ask for the same key at the same moment share the
 * request, so `load` must be the same for the same key.
 */
export function useResource(key, load, { enabled = true } = {}) {
  const client = useApiClient();
  const { generation } = useDataRefresh();
  const resourceKey = keyOf(key);
  const loadRef = useRef(load);
  loadRef.current = load;
  const latestRequest = useRef(0);
  const [reloads, setReloads] = useState(0);
  const cache = cacheOf(client);
  const [state, setState] = useState(() => ({
    key: resourceKey,
    data: cache.get(resourceKey) ?? null,
    error: null,
    loading: enabled,
  }));

  useEffect(() => {
    if (!enabled) {
      setState({ key: resourceKey, data: null, error: null, loading: false });
      return undefined;
    }
    const request = latestRequest.current + 1;
    latestRequest.current = request;
    setState((previous) =>
      previous.key === resourceKey
        ? { ...previous, loading: true }
        : { key: resourceKey, data: cache.get(resourceKey) ?? null, error: null, loading: true },
    );

    const { answer, leave } = join(client, resourceKey, loadRef.current);
    answer.then(
      (data) => {
        if (latestRequest.current !== request) return;
        cache.set(resourceKey, data);
        setState({ key: resourceKey, data, error: null, loading: false });
      },
      (error) => {
        if (latestRequest.current !== request || error?.name === "AbortError") return;
        setState((previous) => ({
          key: resourceKey,
          data: previous.key === resourceKey ? previous.data : null,
          error: errorSentence(error),
          loading: false,
        }));
      },
    );

    return leave;
  }, [client, cache, resourceKey, reloads, generation, enabled]);

  const reload = useCallback(() => setReloads((count) => count + 1), []);

  const current = state.key === resourceKey;
  return {
    // Before the effect for a new key has run, the cached value stands in.
    data: current ? state.data : (cache.get(resourceKey) ?? null),
    error: current ? state.error : null,
    loading: current ? state.loading : enabled,
    reload,
  };
}

/**
 * True once `active` has stayed true for `delayMs`. Placeholder rows use it so
 * a fast load never flashes them (design README: only after 200 ms).
 */
export function useDelayedFlag(active, delayMs = 200) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    if (!active) {
      setShown(false);
      return undefined;
    }
    const timer = setTimeout(() => setShown(true), delayMs);
    return () => clearTimeout(timer);
  }, [active, delayMs]);
  return active && shown;
}

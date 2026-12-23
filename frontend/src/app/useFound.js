import { useEffect, useRef, useState } from "react";

import { useApiClient } from "../api/ApiProvider";
import { errorSentence } from "../api/client";
import { createFinder, FOUND, LEAST_WORDS, readKey } from "../api/find";

/** How long the typing rests before anything is asked. */
export const FIND_DELAY_MS = 150;
/** The most that is listed of one project; more words narrow it. */
export const FOUND_CAP = 8;

const NOTHING = { text: "", byKey: false, groups: [], error: null, done: false };

/** Found things by project, in the order of `projects`, each cut to the cap. */
function grouped(projects, found) {
  return projects
    .map((project) => ({ project, all: found.filter((entry) => entry.projectId === project.id) }))
    .filter(({ all }) => all.length)
    .map(({ project, all }) => ({ project, items: all.slice(0, FOUND_CAP), total: all.length }));
}

/**
 * What `text` finds in the projects a person sees, `current` first:
 * `{ text, byKey, groups, error, done }`. `text` is what the answer is for,
 * which is behind what is typed until `done`. The current project's matches
 * are shown as they come, and the others' come under them.
 */
export function useFound(text, projects, current) {
  const client = useApiClient();
  const wanted = text.trim().replace(/\s+/g, " ");
  const asked = wanted.length >= LEAST_WORDS && projects ? wanted : "";
  const [found, setFound] = useState(NOTHING);

  const ordered = [...(projects ?? [])].sort((a, b) => (b.id === current?.id) - (a.id === current?.id));
  // The workspace is read again on a timer: only another list of projects asks again.
  const idsKey = JSON.stringify(ordered.map((project) => project.id));
  const inOrder = useRef(ordered);
  inOrder.current = ordered;
  // One finder for as long as something is typed: it reads a project's tasks once.
  const finder = useRef(null);

  useEffect(() => {
    finder.current = null;
  }, [client, idsKey]);

  useEffect(() => {
    if (!asked) {
      finder.current = null;
      setFound(NOTHING);
      return undefined;
    }
    const controller = new AbortController();
    const { signal } = controller;
    const within = inOrder.current;
    const show = (answer) => {
      if (!signal.aborted) setFound({ ...NOTHING, text: asked, ...answer });
    };

    async function find() {
      finder.current ??= createFinder(client, within);
      const { byKey, byWords } = finder.current;
      const named = readKey(asked);
      if (named) {
        const things = await byKey(asked, { signal });
        // "Sprint 5" may also be words of a title; FOR-5 is only ever a key.
        if (things.length || named.kind !== FOUND.sprint) {
          show({ byKey: true, groups: grouped(within, things), done: true });
          return;
        }
      }
      const [first] = within;
      if (!first) {
        show({ done: true });
        return;
      }
      for (const backlog of [false, true]) {
        const own = await byWords(asked, first.id, { backlog });
        if (own.length) show({ groups: grouped(within, own) });
        // Something else is typed by now: what it needs is asked for by its own search.
        if (signal.aborted) return;
      }
      const all = await Promise.all(within.map((project) => byWords(asked, project.id)));
      show({ groups: grouped(within, all.flat()), done: true });
    }

    const timer = setTimeout(() => {
      find().catch((error) => {
        if (signal.aborted || error?.name === "AbortError") return;
        // What was found before the failure stays, with the reason under it.
        setFound((previous) => ({ ...(previous.text === asked ? previous : { ...NOTHING, text: asked }), error: errorSentence(error), done: true }));
      });
    }, FIND_DELAY_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [client, asked, idsKey]);

  return { wanted, asked, found };
}

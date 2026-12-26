import React from "react";

import { FOUND, foundId } from "../api/find";
import { humanize } from "../ui/format";
import { Figures } from "../ui/Figures";
import { paths } from "./paths";
import { Link } from "./router";

/** Where a found thing is shown: its page, or its place in the list it is in. */
export function placeOfFound(found) {
  if (found.kind === FOUND.sprint) return paths.sprint(found.id);
  if (found.kind === FOUND.finding) return paths.projectFindings(found.projectId, { finding: found.key });
  if (found.kind === FOUND.note) return paths.projectNote(found.projectId, found.key);
  return paths.task(found.id);
}

const KIND_WORDS = { [FOUND.sprint]: "Sprint", [FOUND.task]: "Task", [FOUND.finding]: "Finding", [FOUND.note]: "Note" };
// What waits to be accepted is "filed" everywhere else on the dashboard.
const STATUS_WORDS = { triage: "filed", todo: "to do" };

/** What a found thing is and how it stands: "Task, done". */
export function foundWords({ kind, status }) {
  const word = STATUS_WORDS[status] ?? humanize(status).toLowerCase();
  return word ? `${KIND_WORDS[kind]}, ${word}` : KIND_WORDS[kind];
}

/**
 * Found things as links, each with its key, its title and what it is. `here` is the address of the page;
 * `placeOf` where each leads, when not to its page or its place in a list.
 */
export function FoundList({ items, here = null, placeOf = placeOfFound, label, labelledBy }) {
  return (
    <ul className="found" aria-label={label} aria-labelledby={labelledBy}>
      {items.map((found) => {
        const href = placeOf(found);
        return (
          <li key={foundId(found)}>
            <Link className="found__link" data-found={foundId(found)} href={href} aria-current={href === here ? "page" : undefined}>
              <span className="found__title">
                {found.key ? <Figures quiet>{found.key}</Figures> : null} {found.title}
              </span>
              <span className="visually-hidden">, </span>
              <span className="found__what">{foundWords(found)}</span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

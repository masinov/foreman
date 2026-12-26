import React from "react";

import { Mono } from "./Mono";
import { shortSha } from "./format";

/**
 * A sentence that names commits, each of them in mono as every commit is
 * (docs/design/look/README.md, Type). `commits` are the ones it names, as they
 * are recorded: nothing is taken for a commit by its shape.
 */
export function WithCommits({ text, commits = [] }) {
  const names = [...new Set(commits.map(shortSha).filter(Boolean))];
  if (!text || !names.length) return <>{text}</>;
  // A commit's short name is hexadecimal; anything else would not be safe in a pattern.
  const safe = names.filter((name) => /^[\da-z]+$/i.test(name));
  if (!safe.length) return <>{text}</>;
  return (
    <>
      {String(text)
        .split(new RegExp(`\\b(${safe.join("|")})\\b`))
        .map((part, index) => (index % 2 ? <Mono key={index}>{part}</Mono> : part))}
    </>
  );
}

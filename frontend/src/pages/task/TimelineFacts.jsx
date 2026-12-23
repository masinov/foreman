import React from "react";

import { Disclosure } from "../../ui/Disclosure";
import { LongText } from "../../ui/LongText";
import { Mono } from "../../ui/Mono";
import { formatDayTime, humanize, plural, shortSha } from "../../ui/format";
import { outcomeTone, outcomeWord } from "../shared/activityWords";
import {
  checkedWords,
  checkWords,
  commitWord,
  countWords,
  criteriaWords,
  exitWords,
  LEVEL_WORDS,
  personWord,
  valueWords,
} from "./timelineWords";

/** Who established a fact, as a word before it: never only a colour. */
export function Level({ level }) {
  return <span className={`timeline-level timeline-level--${level}`}>{LEVEL_WORDS[level] ?? humanize(level)}</span>;
}

const Sha = ({ sha }) => (sha ? <Mono title={sha}>{shortSha(sha)}</Mono> : <span className="quiet">a commit not on record</span>);

/** Someone's own words, folded when they are long. */
export function Quote({ children }) {
  return (
    <LongText short className="timeline__quote">
      “{String(children).trim()}”
    </LongText>
  );
}

function CommandResult({ fact }) {
  const value = fact.value;
  const passed = value.exit_code === 0 && !value.timed_out;
  const counted = countWords(value);
  return (
    <>
      <Mono>{value.command}</Mono> at <Sha sha={fact.subject.commit} /> ·{" "}
      <span className={passed ? "tone-passed" : "tone-failed"}>{exitWords(value)}</span>
      {counted ? ` · ${counted}` : ""}
      {value.uncommitted ? " · in a tree with uncommitted changes, so not a result of the commit alone" : ""}
      {value.output_tail ? (
        <Disclosure className="timeline__output" summary="The end of its output">
          <pre className="run-output__text">{value.output_tail}</pre>
        </Disclosure>
      ) : null}
    </>
  );
}

function ReviewTests({ checks }) {
  if (!checks.length) return "it names no test it ran";
  return checks.map((check, index) => (
    <span key={index} className="timeline__line">
      ran <Mono>{check.command}</Mono>: {check.said ? humanize(check.said).toLowerCase() : "no result given"}{" "}
      <span className={check.check === "contradicted" ? "tone-failed" : "quiet"}>({checkedWords(check)})</span>
    </span>
  ));
}

function Claims({ value }) {
  const criteria = value.criteria ?? [];
  const missing = value.not_verified ?? [];
  return (
    <>
      {value.summary ? <Quote>{value.summary}</Quote> : <span className="timeline__line">a report with no summary on record</span>}
      {criteria.length ? (
        <span className="timeline__line">{criteriaWords(criteria, (item) => (item.verified ? "verified" : "not verified"))}</span>
      ) : null}
      {missing.length ? <span className="timeline__line">{plural(missing.length, "thing")} it says it did not verify</span> : null}
    </>
  );
}

/** What a fact says, in words, by its name; one with no words of its own is shown field by field. */
function FactValue({ fact }) {
  const value = fact.value ?? {};
  switch (fact.name) {
    case "tests.result":
    case "command.result":
      return <CommandResult fact={fact} />;
    case "step.changes":
      return (
        <>
          commit <Sha sha={value.to_sha} />, {plural(value.files_total, "file")}{" "}
          <Mono>
            <span className="tone-passed">+{value.added}</span> <span className="tone-failed">−{value.removed}</span>
          </Mono>
        </>
      );
    case "review.command":
      return (
        <>
          ran <Mono>{value.command}</Mono> · {exitWords(value)}
        </>
      );
    case "review.verdict":
      return (
        <>
          verdict{value.review_kind && value.review_kind !== "none" ? ` of the ${value.review_kind} review` : ""}:{" "}
          <span className={`tone-${outcomeTone(value.outcome)}`}>{outcomeWord(value.outcome).toLowerCase()}</span>
          {fact.subject.commit ? (
            <>
              {" "}
              at <Sha sha={fact.subject.commit} />
            </>
          ) : null}
        </>
      );
    case "review.criteria":
      return Array.isArray(value) && value.length
        ? criteriaWords(value, (item) => (item.status ? humanize(item.status).toLowerCase() : "with no status given"))
        : "no criteria listed";
    case "review.tests":
      return <ReviewTests checks={fact.checks ?? []} />;
    case "report.claims":
      return <Claims value={value} />;
    case "gate.decision":
      return (
        <>
          {personWord(fact.actor)}: <span className={`tone-${outcomeTone(value.decision)}`}>{outcomeWord(value.decision).toLowerCase()}</span> at{" "}
          <Sha sha={fact.subject.commit} />
          {value.note ? <Quote>{value.note}</Quote> : null}
        </>
      );
    case "merge.landed":
      return (
        <>
          {fact.level === "person_said" ? `${personWord(fact.actor)}: ` : ""}merged into <Mono>{value.target}</Mono> as <Sha sha={value.sha} />
          {value.carried_by ? (
            <>
              , carried by <Sha sha={value.carried_by} />
            </>
          ) : null}
        </>
      );
    default:
      return `${humanize(fact.name.replace(/\./g, " ")).toLowerCase()}: ${valueWords(value)}`;
  }
}

export function FactLine({ fact }) {
  return (
    <li className="timeline__fact">
      <Level level={fact.level} />{" "}
      <div className="timeline__fact-value">
        <FactValue fact={fact} />
      </div>
    </li>
  );
}

/** How a requirement of the merge was met: by the engine, by what was said, or by a policy. */
function MetBy({ item }) {
  if (item.level === "policy") {
    return (
      <>
        by the policy <Mono>{item.actor}</Mono>
      </>
    );
  }
  if (!item.level) return item.source ? `by evidence from before facts were kept (${humanize(item.source).toLowerCase()})` : "how is not on record";
  return (
    <>
      <Level level={item.level} />
      {item.level === "person_said" ? personWord(item.actor) : ""}
    </>
  );
}

function Requirement({ word, tone, name, children }) {
  return (
    <li className="timeline__requirement">
      <span className={tone}>{word}</span> · {checkWords(name)}
      {children ? <> · {children}</> : null}
    </li>
  );
}

/**
 * What the merge requires and how each was met. What a person passed over is
 * never shown as met.
 */
export function MergeGuard({ fact }) {
  const guard = fact.guard ?? {};
  const met = [...(guard.met_by_engine ?? []), ...(guard.met_by_said ?? [])];
  const other = fact.value?.other_refusals ?? [];
  const over = [...(guard.passed_over ?? []), ...other.filter((item) => item.status === "passed_over").map((item) => ({ ...item, name: item.check }))];
  const unmet = [...(guard.unmet ?? []), ...other.filter((item) => item.status === "unmet").map((item) => ({ ...item, name: item.check }))];
  const none = !met.length && !over.length && !unmet.length && !guard.not_applicable?.length;
  return (
    <ul className="timeline__facts">
      {met.map((item) => (
        <Requirement key={`met-${item.name}`} word="Met" tone="tone-passed" name={item.name}>
          {item.subject ? (
            <>
              at <Sha sha={item.subject} />,{" "}
            </>
          ) : null}
          <MetBy item={item} />
        </Requirement>
      ))}
      {over.map((item) => (
        <Requirement key={`over-${item.name}`} word="Passed over" tone="tone-attention" name={item.name}>
          by the override of {item.passed_over_by ? personWord(item.passed_over_by) : "a person not on record"}
        </Requirement>
      ))}
      {unmet.map((item) => (
        <Requirement key={`unmet-${item.name}`} word="Not met" tone="tone-failed" name={item.name}>
          {item.reason}
        </Requirement>
      ))}
      {(guard.not_applicable ?? []).map((item) => (
        <Requirement key={`na-${item.name}`} word="Does not apply" tone="quiet" name={item.name}>
          {item.reason}
        </Requirement>
      ))}
      {none ? <li className="quiet">It lists no requirement.</li> : null}
      <li className="quiet">
        Read at <Mono>{commitWord(fact.subject.commit)}</Mono>, {formatDayTime(fact.at)}
      </li>
    </ul>
  );
}

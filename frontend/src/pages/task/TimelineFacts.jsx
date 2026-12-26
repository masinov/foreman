import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Disclosure } from "../../ui/Disclosure";
import { LongText } from "../../ui/LongText";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { formatDayTime, humanize, plural, shortSha } from "../../ui/format";
import { outcomeTone, outcomeWord } from "../shared/activityWords";
import {
  againWords,
  checkedWords,
  checkWords,
  commitWord,
  countWords,
  criteriaWords,
  exitWords,
  seenOnce,
  LEVEL_WORDS,
  personWord,
  valueWords,
} from "./timelineWords";

/** Who established a fact, as a word before it: never only a colour. */
export function Level({ level }) {
  return <span className={`timeline-level timeline-level--${level}`}>{LEVEL_WORDS[level] ?? humanize(level)}</span>;
}

const Sha = ({ sha }) => (sha ? <Mono title={sha}>{shortSha(sha)}</Mono> : <span className="quiet">a commit not on record</span>);

/** The lines a command keeps before it is cut. */
const COMMAND_LINES = 2;

/** Someone's own words, folded when they are long. */
export function Quote({ children }) {
  return (
    <LongText short className="timeline__quote">
      “{String(children).trim()}”
    </LongText>
  );
}

/**
 * A command and what came of it. A long command is cut after its second line,
 * and what came of it is under it, never cut with it.
 */
function Command({ command, ran = false, times = 1, children }) {
  return (
    <div className="timeline__command">
      <LongText lines={COMMAND_LINES}>
        {ran ? "ran " : ""}
        <Mono>{command}</Mono>
        {ran ? ":" : ""}
      </LongText>{" "}
      <span>
        {children}
        {times > 1 ? ` · ${againWords(times)}` : ""}
      </span>
    </div>
  );
}

function CommandResult({ fact, facts }) {
  const value = fact.value;
  const outputs = facts.map((item) => item.value.output_tail).filter(Boolean);
  const passed = value.exit_code === 0 && !value.timed_out;
  const counted = countWords(value);
  return (
    <>
      <Command command={value.command} times={facts.length}>
        at <Sha sha={fact.subject.commit} /> · <span className={passed ? "tone-passed" : "tone-failed"}>{exitWords(value)}</span>
        {counted ? ` · ${counted}` : ""}
        {value.uncommitted ? " · in a tree with uncommitted changes, so not a result of the commit alone" : ""}
      </Command>
      {outputs.map((output, index) => (
        <Disclosure
          key={index}
          className="timeline__output"
          summary={outputs.length > 1 ? `The end of its output, ${index + 1} of ${outputs.length}` : "The end of its output"}
        >
          <pre className="run-output__text">{output}</pre>
        </Disclosure>
      ))}
    </>
  );
}

function ReviewTests({ checks }) {
  if (!checks.length) return "it names no test it ran";
  const lines = seenOnce(checks, (check) => [check.command, check.said, check.check, checkedWords(check)]);
  return lines.map(([check, ...again], index) => (
    <Command key={index} ran command={check.command} times={again.length + 1}>
      {check.said ? humanize(check.said).toLowerCase() : "no result given"}{" "}
      <span className={check.check === "contradicted" ? "tone-failed" : "quiet"}>({checkedWords(check)})</span>
    </Command>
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
function FactValue({ fact, facts }) {
  const value = fact.value ?? {};
  switch (fact.name) {
    case "tests.result":
    case "command.result":
      return <CommandResult fact={fact} facts={facts} />;
    case "step.changes":
      return (
        <>
          commit <Sha sha={value.to_sha} />, {plural(value.files_total, "file")}{" "}
          <Figures>
            <span className="tone-added">+{value.added}</span> <span className="tone-failed">−{value.removed}</span>
          </Figures>
        </>
      );
    case "review.command":
      return (
        <Command ran command={value.command} times={facts.length}>
          {exitWords(value)}
        </Command>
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
    case "merge.corrected":
      return (
        <>
          {personWord(fact.actor)}: corrected the recorded merge
          {value.earlier?.sha ? (
            <>
              {" "}
              from <Sha sha={value.earlier.sha} />
            </>
          ) : null}{" "}
          to <Sha sha={value.sha} />
          <Quote>{value.reason}</Quote>
        </>
      );
    case "tasks.created":
      return (
        <>
          created{" "}
          {(value.tasks ?? []).map((task, index) => (
            <React.Fragment key={task.id}>
              {index ? ", " : ""}
              <Link className="timeline__link" href={paths.task(task.id)}>
                {task.key || task.title}
              </Link>
            </React.Fragment>
          ))}
          {value.cap ? ` · ${(value.created_before ?? 0) + (value.tasks ?? []).length} of at most ${value.cap}` : ""}
          {value.failed_step ? ` · from the failure of ${humanize(value.failed_step)}` : ""}
        </>
      );
    case "sprint.tag":
      return (
        <>
          tagged <Mono>{value.tag}</Mono> at <Sha sha={value.sha} />
          {value.remote ? `, pushed to ${value.remote}` : ""}
        </>
      );
    case "sprint.commit":
      return (
        <>
          committed <Sha sha={value.sha} />: <Mono>{(value.paths ?? []).join(", ")}</Mono>
        </>
      );
    default:
      return `${humanize(fact.name.replace(/\./g, " ")).toLowerCase()}: ${valueWords(value)}`;
  }
}

/** One line of a visit: a fact, or a command's facts when it was seen more than once (`factLines`). */
export function FactLine({ facts }) {
  const [fact] = facts;
  return (
    <li className="timeline__fact">
      <Level level={fact.level} />{" "}
      <div className="timeline__fact-value">
        <FactValue fact={fact} facts={facts} />
      </div>
    </li>
  );
}

/** How a requirement of the merge was met: by the engine, by what was said, or by a policy. */
function MetBy({ item }) {
  if (item.level === "policy") {
    return (
      <>
        by the policy <span>{item.actor}</span>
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

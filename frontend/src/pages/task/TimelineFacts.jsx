import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Disclosure } from "../../ui/Disclosure";
import { LongText } from "../../ui/LongText";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { formatCount, formatDayTime, humanize, plural, shortSha } from "../../ui/format";
import { checkBeforeWords, checksBeforeWords, outcomeTone, outcomeWord, passedLaterSentences, planChecksWords, planCheckWords, testKey } from "../shared/activityWords";
import {
  againWords,
  checkedWords,
  checkWords,
  commandsWords,
  commitWord,
  countWords,
  criteriaWords,
  exitWords,
  factLines,
  seenOnce,
  LEVEL_WORDS,
  pastTone,
  personWord,
  valueWords,
} from "./timelineWords";

/** Who established a fact, as a word before it: never only a colour. */
export function Level({ level }) {
  return <span className="timeline-level">{LEVEL_WORDS[level] ?? humanize(level)}</span>;
}

/** One line of what happened: who established it at the left, what it is beside it. */
export function FactItem({ level, children }) {
  return (
    <li className="timeline__fact">
      <Level level={level} /> <div className="timeline__fact-value">{children}</div>
    </li>
  );
}

const Sha = ({ sha }) => (sha ? <Mono title={sha}>{shortSha(sha)}</Mono> : <span className="quiet">a commit not on record</span>);

const upperFirst = (text) => text.charAt(0).toUpperCase() + text.slice(1);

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
function Command({ command, times = 1, children, more = null }) {
  return (
    <div className="timeline__command">
      <LongText lines={COMMAND_LINES}>
        <Mono code>{command}</Mono>
      </LongText>{" "}
      <div className="timeline__result">
        <span>
          {children}
          {times > 1 ? `, ${againWords(times)}` : ""}
        </span>{" "}
        {more}
      </div>
    </div>
  );
}

/** Commands in one line that says how they ended, each of them one press away. One alone is shown as it is. */
function Commands({ words, warning = null, children }) {
  const items = React.Children.toArray(children);
  if (items.length === 1) return items[0];
  return (
    <div className="timeline__result">
      <span>
        {words}
        {warning}
      </span>{" "}
      <Disclosure className="timeline__more" summary="Show commands">
        <div className="timeline__commands">{items}</div>
      </Disclosure>
    </div>
  );
}

function CommandResult({ fact, facts }) {
  const value = fact.value;
  const outputs = facts.map((item) => item.value.output_tail).filter(Boolean);
  const passed = value.exit_code === 0 && !value.timed_out;
  const counted = countWords(value);
  return (
    <Command
      command={value.command}
      times={facts.length}
      more={outputs.map((output, index) => (
        <Disclosure
          key={index}
          className="timeline__more"
          summary={outputs.length > 1 ? `The end of its output, ${index + 1} of ${outputs.length}` : "The end of its output"}
        >
          <pre className="run-output__text">{output}</pre>
        </Disclosure>
      ))}
    >
      {counted ? `${counted}, at ` : "At "}
      <Sha sha={fact.subject.commit} />, <span className={passed ? undefined : "tone-failed"}>{exitWords(value)}</span>
      {value.uncommitted ? ", in a tree with uncommitted changes, so not a result of the commit alone" : ""}
    </Command>
  );
}

/** How a command ended: true when it passed, false when it did not, null when that is not on record. */
const ended = (value) => (value.timed_out ? false : value.exit_code === null || value.exit_code === undefined ? null : value.exit_code === 0);

/** The commands the engine saw a review run, in one line for each who saw them. */
export function ReviewCommands({ facts }) {
  return seenOnce(facts, (fact) => fact.level).map((seen) => (
    <FactItem key={seen[0].level} level={seen[0].level}>
      <Commands words={commandsWords("the review ran", seen.map((fact) => ended(fact.value)))}>
        {factLines(seen).map((again) => (
          <Command key={again[0].id} command={again[0].value.command} times={again.length}>
            {upperFirst(exitWords(again[0].value))}
          </Command>
        ))}
      </Commands>
    </FactItem>
  ));
}

function ReviewTests({ checks }) {
  if (!checks.length) return "It names no test it ran";
  const lines = seenOnce(checks, (check) => [check.command, check.said, check.check, checkedWords(check)]);
  const against = checks.filter((check) => check.check === "contradicted").length;
  const unseen = checks.filter((check) => !check.engine_saw).length;
  return (
    <Commands
      words={commandsWords(
        "it says it ran",
        checks.map((check) => (check.said ? outcomeTone(check.said) === "passed" : null)),
      )}
      warning={
        <>
          {against ? <span className="tone-failed">. The engine’s record contradicts {against}</span> : null}
          {unseen ? `. The engine did not see ${unseen} run` : ""}
        </>
      }
    >
      {lines.map(([check, ...again], index) => (
        <Command key={index} command={check.command} times={again.length + 1}>
          {check.said ? humanize(check.said) : "No result given"}{" "}
          <span className={check.check === "contradicted" ? "tone-failed" : "quiet"}>({checkedWords(check)})</span>
        </Command>
      ))}
    </Commands>
  );
}

const claimed = (item) => (item.verified ? "verified" : "not verified");

/** What an agent's report claims: its words, then its count of the criteria and of what it did not verify. */
function Claims({ fact }) {
  const value = fact.value ?? {};
  const criteria = value.criteria ?? [];
  const missing = value.not_verified ?? [];
  const counted = [
    criteria.length ? `${upperFirst(criteriaWords(criteria, claimed))}.` : "",
    missing.length ? `${plural(missing.length, "thing")} it says it did not verify.` : "",
  ].filter(Boolean);
  return (
    <>
      <FactItem level={fact.level}>{value.summary ? <Quote>{value.summary}</Quote> : "A report with no summary on record"}</FactItem>
      {counted.length ? <FactItem level={fact.level}>{counted.join(" ")}</FactItem> : null}
    </>
  );
}

const past = (outcome, children) => <span className={pastTone(outcome) ? "tone-failed" : undefined}>{children}</span>;

/** What a fact says, in words, by its name; one with no words of its own is shown field by field. */
function FactValue({ fact, facts }) {
  const value = fact.value ?? {};
  switch (fact.name) {
    case "tests.result":
    case "command.result":
      return <CommandResult fact={fact} facts={facts} />;
    case "tests.passed_later":
      return [...passedLaterSentences(value), (value.changed_tests ?? []).map(testKey).join(", ")].filter(Boolean).join(" ");
    case "tests.plan_checks": {
      const { tone, text, checks } = planChecksWords(value) ?? { text: "The plan has no test check", checks: [] };
      return (
        <>
          <span className={tone === "failed" ? "tone-failed" : undefined}>{text}</span>
          {checks.map((check, index) => (
            <div key={index}>
              <Mono>{check.how}</Mono> {planCheckWords(check)}
            </div>
          ))}
        </>
      );
    }
    case "tests.plan_checks_before": {
      const { text, checks } = checksBeforeWords(value) ?? { text: "The plan has no test check", checks: [] };
      return (
        <>
          <span>{text}</span>
          {checks.map((check, index) => (
            <div key={index}>
              <Mono>{check.how}</Mono> {checkBeforeWords(check)}
            </div>
          ))}
        </>
      );
    }
    case "step.changes":
      return (
        <>
          Commit <Sha sha={value.to_sha} />, {plural(value.files_total, "file")},{" "}
          <Figures>
            <span className="tone-added">+{formatCount(value.added)}</span> <span className="tone-failed">−{formatCount(value.removed)}</span>
          </Figures>
        </>
      );
    case "review.verdict":
      return (
        <>
          {past(value.outcome, outcomeWord(value.outcome))}
          {fact.subject.commit ? (
            <>
              {" "}
              at <Sha sha={fact.subject.commit} />
            </>
          ) : null}
          , the verdict{value.review_kind && value.review_kind !== "none" ? ` of the ${value.review_kind} review` : ""}
        </>
      );
    case "review.criteria":
      return Array.isArray(value) && value.length
        ? upperFirst(criteriaWords(value, (item) => (item.status ? humanize(item.status).toLowerCase() : "with no status given")))
        : "No criteria listed";
    case "review.tests":
      return <ReviewTests checks={fact.checks ?? []} />;
    case "gate.decision":
      return (
        <>
          {personWord(fact.actor)}: {past(value.decision, outcomeWord(value.decision).toLowerCase())} at <Sha sha={fact.subject.commit} />
          {value.note ? <Quote>{value.note}</Quote> : null}
        </>
      );
    case "merge.landed":
      return (
        <>
          {fact.level === "person_said" ? `${personWord(fact.actor)}: merged` : "Merged"} into <Mono>{value.target}</Mono> as <Sha sha={value.sha} />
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
          Created{" "}
          {(value.tasks ?? []).map((task, index) => (
            <React.Fragment key={task.id}>
              {index ? ", " : ""}
              <Link className="timeline__link" href={paths.task(task.id)}>
                {task.key || task.title}
              </Link>
            </React.Fragment>
          ))}
          {value.cap ? `, ${(value.created_before ?? 0) + (value.tasks ?? []).length} of at most ${value.cap}` : ""}
          {value.failed_step ? `, from the failure of ${humanize(value.failed_step)}` : ""}
        </>
      );
    case "sprint.tag":
      return (
        <>
          Tagged <Mono>{value.tag}</Mono> at <Sha sha={value.sha} />
          {value.remote ? `, pushed to ${value.remote}` : ""}
        </>
      );
    case "sprint.commit":
      return (
        <>
          Committed <Sha sha={value.sha} />: <Mono>{(value.paths ?? []).join(", ")}</Mono>
        </>
      );
    default:
      return `${humanize(fact.name.replace(/\./g, " "))}: ${valueWords(value)}`;
  }
}

/** One line of a visit: a fact, or a command's facts when it was seen more than once (`factLines`). */
export function FactLine({ facts }) {
  const [fact] = facts;
  if (fact.name === "report.claims") return <Claims fact={fact} />;
  if (fact.name === "review.command") return <ReviewCommands facts={facts} />;
  if (fact.name === "merge.guard") return <MergeGuard fact={fact} />;
  return (
    <FactItem level={fact.level}>
      <FactValue fact={fact} facts={facts} />
    </FactItem>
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
      {item.level === "person_said" ? ` ${personWord(item.actor)}` : ""}
    </>
  );
}

function Requirement({ word, tone, name, children }) {
  return (
    <li>
      <span className={tone}>{word}</span>: {checkWords(name)}
      {children ? <>, {children}</> : null}
    </li>
  );
}

/**
 * What the merge requires and how each was met. What a person passed over is
 * never shown as met.
 */
function MergeGuard({ fact }) {
  const guard = fact.guard ?? {};
  const met = [...(guard.met_by_engine ?? []), ...(guard.met_by_said ?? [])];
  const other = fact.value?.other_refusals ?? [];
  const over = [...(guard.passed_over ?? []), ...other.filter((item) => item.status === "passed_over").map((item) => ({ ...item, name: item.check }))];
  const unmet = [...(guard.unmet ?? []), ...other.filter((item) => item.status === "unmet").map((item) => ({ ...item, name: item.check }))];
  const none = !met.length && !over.length && !unmet.length && !guard.not_applicable?.length;
  return (
    <FactItem level={fact.level}>
      What the merge requires, read at <Mono>{commitWord(fact.subject.commit)}</Mono>, {formatDayTime(fact.at)}
      <ul className="timeline__requirements" aria-label="What the merge requires, and how each was met">
        {met.map((item) => (
          <Requirement key={`met-${item.name}`} word="Met" name={item.name}>
            {item.subject ? (
              <>
                at <Sha sha={item.subject} />,{" "}
              </>
            ) : null}
            <MetBy item={item} />
          </Requirement>
        ))}
        {over.map((item) => (
          <Requirement key={`over-${item.name}`} word="Passed over" tone="timeline__stress" name={item.name}>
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
      </ul>
    </FactItem>
  );
}

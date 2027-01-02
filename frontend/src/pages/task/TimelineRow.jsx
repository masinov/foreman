import React from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Disclosure } from "../../ui/Disclosure";
import { LongText } from "../../ui/LongText";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Spend } from "../../ui/Spend";
import { formatDayTime, humanize, plural } from "../../ui/format";
import { factWords, whenWords } from "../settings/workflowWords";
import { MANAGER_ACTOR } from "../shared/activityWords";
import { FactItem, FactLine, Quote, ReviewCommands } from "./TimelineFacts";
import { Given } from "./TimelineGiven";
import {
  againWords,
  checkWords,
  commitWord,
  factLines,
  hasNoAgent,
  moveReason,
  moveWord,
  notKept,
  pastTone,
  personWord,
  recordActor,
  recordWords,
  replacesOutcome,
  restedOnLines,
  stepWord,
  visitName,
  visitCost,
  whenRan,
  whereTo,
  whoRan,
  overrideWord,
} from "./timelineWords";

const upperFirst = (text) => text.charAt(0).toUpperCase() + text.slice(1);

/** The conditions a move's route was chosen by, after who made it. */
function RouteWords({ conditions }) {
  if (!conditions) return null;
  if (!conditions.default_taken) return <>, on the route for “{whenWords(conditions.held.map((item) => item.condition))}”</>;
  if (!conditions.not_held.length) return <>, on the default route</>;
  const steps = (conditions.not_taken ?? []).map((route) => stepWord(route.step));
  return steps.length ? (
    <>, on the default route; the route to {steps.join(" and to ")} did not hold</>
  ) : (
    <>, on the default route; a route with a condition did not hold</>
  );
}

/** What a person's move rested on: their reason, where the outcome led, and the checks passed over. */
function Override({ move }) {
  const reason = moveReason(move);
  const led = move.led_to;
  return (
    <>
      {reason ? <Quote>{reason}</Quote> : <p className="timeline__detail">No reason is on record.</p>}
      {replacesOutcome(move) ? (
        <p className="timeline__detail">
          {led ? (
            <>
              The outcome {led.outcome ? <span>{led.outcome}</span> : "(not on record)"} would have led to {stepWord(led.step)}
              {led.status === "blocked" ? ", blocked" : ""}.{" "}
            </>
          ) : (
            "Where the outcome would have led is not on record. "
          )}
          {move.passed_over.length ? (
            <>
              Passed over:{" "}
              {move.passed_over.map((check, index) => (
                <React.Fragment key={check.check}>
                  {index ? "; " : ""}
                  <em>{checkWords(check.check)}</em>, at <Mono title={check.commit}>{commitWord(check.commit)}</Mono>
                </React.Fragment>
              ))}
              .{move.revoked ? " Withdrawn since." : ""}
            </>
          ) : (
            "It passed over no check."
          )}
        </p>
      ) : null}
    </>
  );
}

/**
 * A move: how the step ended and where the task went, and who sent it there
 * when it was not the step itself: a policy, or a person, with why. With
 * `why`, a step's move says its reason too.
 */
function Move({ move, visit = null, ended = false, stays = false, why = false }) {
  const override = move.made_by === "override";
  const to = stays ? "stayed here" : `then ${whereTo(move, { ended })}`;
  return (
    <div className="timeline__move">
      <p className="quiet">
        {override ? (
          <>
            <span className="timeline__to">{overrideWord(move.outcome)}</span> {to}, by an override: {personWord(move.actor)}, {formatDayTime(move.at)}
          </>
        ) : (
          <>
            <span className={pastTone(move.outcome) ? "timeline__to tone-failed" : "timeline__to"} title={`The outcome is “${move.outcome}”`}>
              {moveWord(move, visit)}
            </span>{" "}
            {to}
            {move.made_by === "policy" ? (
              <>
                , by a policy: {move.actor}, for commit <Mono>{commitWord(move.subject === "no-commit" ? null : move.subject)}</Mono>
              </>
            ) : (
              <>
                {move.actor ? `, given by ${personWord(move.actor)}` : ""}
                <RouteWords conditions={move.conditions} />
                {why && move.reason ? `; ${move.reason}` : ""}
              </>
            )}
          </>
        )}
      </p>
      {override ? <Override move={move} /> : null}
    </div>
  );
}

/** What a move out names as what its outcome was read from, each with its level, who and the commit: folded, since the facts are in the row. */
function RestedOn({ visit }) {
  const lines = restedOnLines(visit.move_out);
  if (!lines?.length) return <p className="timeline__detail">It names no fact it rested on.</p>;
  return (
    <Disclosure
      className="timeline__more"
      summary={
        <span>
          What it rested on, {plural(lines.length, "fact")}
          <span className="visually-hidden"> for {visitName(visit)}</span>
        </span>
      }
    >
      <ul className="timeline__facts" aria-label="What it rested on">
        {lines.map(([item, ...more]) =>
          item.on_record ? (
            <FactItem key={item.id} level={item.level}>
              {upperFirst(recordWords(item))}, by {recordActor(item)},{" "}
              {item.subject.commit ? (
                <>
                  at <Mono title={item.subject.commit}>{commitWord(item.subject.commit)}</Mono>
                </>
              ) : (
                "about no commit"
              )}
              {item.step && (item.step !== visit.step || item.visit !== visit.visit) ? <span className="quiet"> ({visitName(item)})</span> : null}
              {more.length ? `, ${againWords(more.length + 1)}` : ""}
            </FactItem>
          ) : (
            <li key={item.id} className="quiet">
              <Figures>{item.id}</Figures>, not on record
            </li>
          ),
        )}
      </ul>
    </Disclosure>
  );
}

/**
 * What the record does not hold of a visit: nothing the engine established,
 * nothing said, or neither. A gate or a closing step establishes nothing, and
 * has nobody to say anything.
 */
function missingWords(visit) {
  const [engine, said] = [visit.engine.length, visit.said.length];
  const agent = !hasNoAgent(visit);
  if (engine && (said || !agent)) return "";
  if (!engine && !said) return agent ? (visit.open ? "Nothing yet: it has not ended." : "Nothing is on record.") : "";
  if (visit.open) return "";
  return engine ? "Nothing an agent or a person said is on record." : "Nothing the engine established is on record.";
}

/** A visit's facts, each after who established it: what the engine did first, then what was said, then the commands a review ran. */
function Facts({ visit }) {
  const commands = visit.engine.filter((fact) => fact.name === "review.command");
  const engine = visit.engine.filter((fact) => fact.name !== "review.command");
  const missing = missingWords(visit);
  return (
    <>
      {engine.length || visit.said.length || commands.length ? (
        <ul className="timeline__facts" aria-label="What is on record">
          {factLines([...engine, ...visit.said]).map((facts) => (
            <FactLine key={facts[0].id} facts={facts} />
          ))}
          {commands.length ? <ReviewCommands facts={commands} /> : null}
        </ul>
      ) : null}
      {missing ? <p className="timeline__detail">{missing}</p> : null}
    </>
  );
}

/** The shape every row has: what and when at the left, what happened beside it. */
function Row({ title, tone = "", now = false, over = false, notes, children }) {
  return (
    <li className={over ? "timeline__row timeline__row--over" : "timeline__row"} aria-current={now ? "step" : undefined}>
      <div className="timeline__at">
        <h3 className={tone ? `timeline__step tone-${tone}` : "timeline__step"}>
          {title}
          {now ? <span className="timeline__now tone-running"> now</span> : null}
        </h3>
        {notes}
      </div>
      <div className="timeline__what">{children}</div>
    </li>
  );
}

function VisitRow({ row, rows, task, ended, atNow }) {
  const { visit } = row;
  const cost = visitCost(visit);
  const lost = notKept(visit);
  // The run a reader would open: the visit's last, while it is still kept.
  const run = [...visit.runs].reverse().find((item) => item.id && item.kept?.run);
  return (
    <Row
      title={visitName(visit)}
      now={visit.open}
      notes={
        <>
          <span className="secondary">
            {whoRan(visit)}
            {visit.runs.length > 1 ? `, ${visit.runs.length} runs` : ""}
          </span>
          <Figures quiet>
            {whenRan(visit)}
            {cost ? ", " : ""}
            {cost ? <Spend amount={cost} where="row" /> : null}
          </Figures>
        </>
      }
    >
      {visit.move_out ? (
        <Move move={visit.move_out} visit={visit} ended={ended} why={!task} />
      ) : (
        <p className="quiet">{visit.open ? "Still at this step." : "How it left this step is not on record."}</p>
      )}
      {visit.moves.map((move) => (
        <Move key={move.id} move={move} visit={visit} stays />
      ))}
      {visit.open ? atNow : null}
      <Facts visit={visit} />
      {lost ? <p className="timeline__detail">{lost}</p> : null}
      {visit.shares_number ? (
        <p className="timeline__detail">Another visit of this step has the same number.</p>
      ) : null}
      <div className="timeline__foot">
        {visit.move_out ? <RestedOn visit={visit} /> : null}
        {visit.given ? (
          <Given visit={visit} rows={rows} task={task} />
        ) : visit.runs.length && !hasNoAgent(visit) ? (
          <p className="timeline__detail">What it was given is not on record.</p>
        ) : null}
        {run && task ? (
          <Link className="timeline__open" href={paths.taskRun(task.id, run.id)}>
            In Activity
            <span className="visually-hidden"> ({visitName(visit)})</span>
          </Link>
        ) : null}
      </div>
    </Row>
  );
}

const PATH_FACT = /^(?:not:)?changed(?:_only)?:/;

function PathList({ paths: listed = [], total = 0, none }) {
  if (!total) return none;
  const more = total - listed.length;
  return (
    <LongText short>
      <Mono>{listed.join(", ")}</Mono>
      {more > 0 ? ` and ${more} more` : ""}
    </LongText>
  );
}

/** A step a condition passed over: it did not run, and this is what was read to decide it. */
function PassedOverRow({ row }) {
  const { move, why, held, step } = row;
  const { changes } = move.conditions;
  const asksPaths = why.some((item) => PATH_FACT.test(item.condition));
  const conditions = why.map((item) => factWords(item.condition)).join(" and ").replace(/^it /, "the task ");
  const changed = changes ? [...(changes.paths ?? []), ...(changes.other_paths ?? [])] : [];
  const facts = asksPaths && changes
    ? [
        ["Commit", <Mono key="commit" title={changes.head}>{commitWord(changes.head)}</Mono>],
        ["Changed paths", <PathList key="paths" paths={changed} total={(changes.paths_total ?? changes.paths?.length ?? 0) + (changes.other_paths_total ?? 0)} none="none" />],
        ...Object.entries(changes.groups ?? {}).map(([name, patterns]) => [
          `Group ${name}`,
          patterns.length ? <Mono key={name}>{patterns.join(", ")}</Mono> : "it named no path then",
        ]),
        ["Matched", <PathList key="matched" paths={changes.paths} total={changes.paths_total ?? changes.paths?.length ?? 0} none="none" />],
      ]
    : why.map((item) => [<Mono key={item.condition}>{item.condition}</Mono>, <Mono key="value">{JSON.stringify(item.value ?? null)}</Mono>]);
  return (
    <Row
      over
      title={step === undefined ? "A step not on record" : step ? humanize(step) : "The end"}
      notes={
        <>
          <span className="secondary">Passed over, not run</span>
          <Figures quiet>{formatDayTime(move.at)}</Figures>
        </>
      }
    >
      <p className="secondary">
        {held
          ? `The default route goes here. It was passed over because ${conditions}.`
          : `Its route holds when ${conditions}.${step === undefined ? " Which step it leads to is not on record." : ""}`}{" "}
        As recorded then:
      </p>
      <dl className="timeline__conditions">
        {facts.map(([term, value], index) => (
          <div key={index} className="timeline__condition">
            <dt>{term}</dt>
            <dd>{value}</dd>
          </div>
        ))}
        <div className="timeline__condition">
          <dt>Went to</dt>
          <dd>
            {stepWord(move.to_step)}, on {held ? "the route that held" : "the default route"}
          </dd>
        </div>
      </dl>
      {asksPaths && !changes ? <p className="timeline__detail">What had changed is not on record.</p> : null}
    </Row>
  );
}

function BlockRow({ block }) {
  const { started, ended } = block;
  const by = (side) =>
    side.level === "person_said" || side.actor === MANAGER_ACTOR ? personWord(side.actor) : side.actor === "foreman" ? "Foreman" : humanize(side.actor);
  return (
    <Row
      title="Blocked"
      tone={ended ? "" : "failed"}
      notes={
        <>
          <span className="secondary">
            {block.block_kind === "person" && started?.actor === MANAGER_ACTOR ? "By the manager" : humanize(block.block_kind)}
            {started?.step ? `, at ${humanize(started.step)}` : ""}
          </span>
          <Figures quiet>{started ? formatDayTime(started.at) : "Start not on record"}</Figures>
        </>
      }
    >
      {started ? (
        <ul className="timeline__facts">
          <FactItem level={started.level}>
            {by(started)}: {started.reason ? <Quote>{started.reason}</Quote> : "no reason on record"}
          </FactItem>
        </ul>
      ) : null}
      <p className="secondary">
        {ended
          ? `Ended ${formatDayTime(ended.at)} by ${by(ended)}${ended.how ? `: ${humanize(ended.how).toLowerCase()}` : ""}.`
          : "It has not ended."}
      </p>
    </Row>
  );
}

function MoveRow({ move, ended }) {
  return (
    <Row
      title={move.from_step ? humanize(move.outcome) : "Start"}
      notes={
        <>
          <span className="secondary">{move.from_step ? `From ${humanize(move.from_step)}, outside a visit` : "From no step"}</span>
          <Figures quiet>{formatDayTime(move.at)}</Figures>
        </>
      }
    >
      <Move move={move} ended={ended} />
    </Row>
  );
}

function FactRow({ fact }) {
  return (
    <Row
      title="On record outside a visit"
      notes={<Figures quiet>{formatDayTime(fact.at)}</Figures>}
    >
      <ul className="timeline__facts">
        <FactLine facts={[fact]} />
      </ul>
    </Row>
  );
}

/** What the manager decided while it was in charge of the project, why, and on whose behalf. */
function DecisionRow({ decision }) {
  return (
    <Row
      title="Manager decided"
      notes={
        <>
          <span className="secondary">On behalf of {personWord(decision.on_behalf_of)}</span>
          <Figures quiet>{formatDayTime(decision.at)}</Figures>
        </>
      }
    >
      <p>{decision.what}</p>
      <p className="secondary" title={`Under mandate ${decision.mandate_id}`}>
        Why: {decision.why}
      </p>
    </Row>
  );
}

/**
 * One row of the timeline, by what it is. A sprint's rows have no `task`:
 * their runs have no page of their own. `atNow` is shown in the visit that is open.
 */
export function TimelineRow({ row, rows, task = null, ended, atNow = null }) {
  switch (row.kind) {
    case "visit":
      return <VisitRow row={row} rows={rows} task={task} ended={ended} atNow={atNow} />;
    case "passed-over":
      return <PassedOverRow row={row} />;
    case "block":
      return <BlockRow block={row.block} />;
    case "decision":
      return <DecisionRow decision={row.decision} />;
    case "move":
      return <MoveRow move={row.move} ended={ended} />;
    default:
      return <FactRow fact={row.fact} />;
  }
}

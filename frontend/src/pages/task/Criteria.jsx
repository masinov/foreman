import React from "react";

import { Icon } from "../../ui/Icon";
import { InlineMarkdown } from "../../ui/Markdown";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Status } from "../../ui/Status";
import { shortSha } from "../../ui/format";
import { FrozenFiles } from "./FrozenFiles";
import { criteriaItems, criterionKey } from "./Plan";
import { REVIEW_STATUSES, reviewVerdict } from "./ReviewVerdict";

const CHECK_WORDS = { test: "Test", command: "Command", judgement: "Reviewer's judgement" };

/** The entries by their criterion's words, the first of each. An empty key matches nothing: it would stand for every empty criterion. */
function byCriterion(entries) {
  const found = new Map();
  for (const entry of entries) {
    const key = criterionKey(entry.criterion);
    if (key && !found.has(key)) found.set(key, entry);
  }
  return found;
}

/**
 * The latest review's word on each criterion: `{ statuses, commit }`, or null
 * when no review recorded any. `commit` is the one it reviewed, when the branch of
 * an unfinished task has moved since.
 */
function latestReview(task, checks) {
  const reviewed = (task.runs ?? [])
    .filter((run) => reviewVerdict(run.record)?.criteria.length)
    .sort((a, b) => String(a.started_at || a.created_at || "").localeCompare(String(b.started_at || b.created_at || "")));
  const run = reviewed[reviewed.length - 1];
  if (!run) return null;
  const claim = (checks?.claims?.reviews ?? []).find((review) => review.run_id === run.id);
  const moved = task.status !== "done" && claim?.current === false;
  return { statuses: byCriterion(reviewVerdict(run.record).criteria), commit: moved ? shortSha(claim.commit || run.commit_sha) : "" };
}

/** What the review said of a criterion: a tick for a verified one, else in words. */
function ReviewWord({ status }) {
  const { tone, word } = REVIEW_STATUSES[status];
  return <Status tone={tone}>{word}</Status>;
}

/**
 * The acceptance criteria, a row each (docs/design/look/04-task.html): the
 * task's own, as filed and as a person or the plan added them, or the plan's
 * where the task lists none. Beside each is what the latest review said of it,
 * matched by its words (case and punctuation ignored); under it, the check the
 * plan gives it and who wrote it. A criterion the review or the plan does not
 * name says nothing of them.
 */
export function Criteria({ task, checks = null, onChanged }) {
  const planned = task.plan?.criteria ?? [];
  const own = criteriaItems(task.acceptance_criteria);
  const items = own.length ? own : planned.map((item) => item.criterion);
  const plan = byCriterion(planned);
  const review = latestReview(task, checks);
  const rows = items.map((text) => {
    const key = criterionKey(text);
    return { text, check: plan.get(key), status: review?.statuses.get(key)?.status ?? null };
  });
  const said = rows.some((row) => row.status);
  const verified = rows.filter((row) => row.status === "verified").length;
  return (
    <Section
      id="task-criteria"
      title="Acceptance criteria"
      count={said ? `${verified} of ${rows.length} verified` : rows.length || undefined}
      note={said && review.commit ? <>at <Mono>{review.commit}</Mono>, the branch has moved since</> : null}
    >
      {rows.length ? (
        <ul className={verified ? "criteria criteria--marked" : "criteria"} aria-label="Criteria">
          {rows.map(({ text, check, status }, index) => (
            <li key={index} className={status === "verified" ? "criteria__item criteria__item--verified" : "criteria__item"}>
              {verified ? <span className="criteria__mark">{status === "verified" ? <Icon name="check" /> : null}</span> : null}
              <div className="criteria__words">
                <InlineMarkdown text={text} />
                {check ? <span className="quiet"> ({check.origin === "planner" ? "planner" : "filed"})</span> : null}
                {check ? (
                  <div className="quiet plan-check">
                    {CHECK_WORDS[check.check] ?? check.check}:{" "}
                    {check.check === "judgement" ? <InlineMarkdown text={check.how} /> : <Mono quiet>{check.how}</Mono>}
                  </div>
                ) : null}
              </div>
              {status === "verified" ? <span className="visually-hidden">Verified</span> : status ? <ReviewWord status={status} /> : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">No acceptance criteria were filed.</p>
      )}
      {task.frozen?.files?.length ? <FrozenFiles task={task} onChanged={onChanged} /> : null}
    </Section>
  );
}

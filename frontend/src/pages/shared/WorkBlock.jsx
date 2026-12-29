import React, { useId } from "react";

import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { LongText } from "../../ui/LongText";
import { Markdown } from "../../ui/Markdown";
import { Status } from "../../ui/Status";
import { stateOf } from "../sprint/taskStage";
import { runningWords, stepDoing } from "./doingWords";

import "../../styles/work.css";

// How much of what an agent said is shown before "Show all".
const SAID_LINES = 3;

/** What a running step says of itself: its agent's last message or, while it has said nothing, what it is doing. */
function Said({ task, said }) {
  if (said) {
    return (
      <LongText lines={SAID_LINES} className="work__said">
        <Markdown text={said.text} />
      </LongText>
    );
  }
  const doing = stepDoing(task);
  return doing ? <p className="work__said">{doing}</p> : null;
}

/**
 * Work that goes on (docs/design/look/README.md, "The work"): on a project's
 * page its current sprint, on Projects a project. Its name, which leads to it,
 * what is said `about` it (a goal, a sprint) and its `figures` are one heading, on a
 * band of their own, larger than any other block's. Under it each task
 * that runs, with where and for how long. With `saidBy` (useLastSaid) a task has
 * the last thing its agent said too. `children` say what there is instead of tasks.
 */
export function WorkBlock({ title, href, about = null, figures, actions = null, tasks = [], engine = null, saidBy = null, children = null }) {
  const id = useId();
  return (
    <section className="section work" aria-labelledby={id}>
      <div className="work__band">
        <div className="work__about">
          <h2 className="work__name" id={id}>
            <Link className="row-link" href={href}>
              {title}
            </Link>
          </h2>
          {about}
          <p className="work__figures">{figures}</p>
        </div>
        {actions ? <div className="section-heading__actions">{actions}</div> : null}
      </div>
      {children}
      {tasks.length ? (
        <ul className="work__tasks" aria-label="Running tasks">
          {tasks.map((task) => {
            const { tone, word, title: why } = stateOf(task, engine);
            return (
              <li key={task.id} className={tone === "running" ? "work__task work__task--running" : "work__task"}>
                <h3 className="work__title">
                  <Link className="row-link" href={paths.task(task.id)}>
                    {task.title}
                  </Link>{" "}
                  <span title={why || undefined}>
                    <Status tone={tone}>{word}</Status>
                  </span>
                </h3>
                <p className="work__where">{runningWords(task)}</p>
                {saidBy ? <Said task={task} said={saidBy(task)} /> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}

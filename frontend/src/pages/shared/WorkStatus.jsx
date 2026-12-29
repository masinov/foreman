import React, { useState } from "react";

import { Status } from "../../ui/Status";
import { workWords } from "./workWords";

/**
 * The state of some work in a word, in its colour (ADR-0043 §6). Which task, who,
 * why and when are its detail: on hover, and on a tap, which is how a phone
 * reaches them.
 */
export function StateWord({ tone, text, detail = "" }) {
  const [open, setOpen] = useState(false);
  const words = <Status tone={tone}>{text}</Status>;
  return (
    <span className="work-status">
      {detail ? (
        <button
          type="button"
          className="work-status__toggle"
          title={detail}
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
        >
          {words}
        </button>
      ) : (
        words
      )}
      {open && detail ? <span className="work-status__detail">{detail}</span> : null}
    </span>
  );
}

/** The state of a sprint's work, and of its project's. */
export function WorkStatus({ work }) {
  const { tone, text, detail } = workWords(work);
  return <StateWord tone={tone} text={text} detail={detail} />;
}

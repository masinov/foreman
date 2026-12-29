import React from "react";

import { Section } from "../../ui/Section";

/**
 * What a task waits for a person to decide: Needs you, over the tabs of its page, with
 * the question, its facts and the answers in it. The question is a heading with the id `task-question`.
 */
export function NeedsDecision({ className = "", children }) {
  return (
    <Section needs id="task-decision" title="Needs you" count={1} attention>
      <section className={["decision", className].filter(Boolean).join(" ")} aria-labelledby="task-question">
        {children}
      </section>
    </Section>
  );
}

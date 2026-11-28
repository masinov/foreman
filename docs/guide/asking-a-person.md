# Asking a person: what the answer does and its limits

ADR-0041 section 4 defines the question and the wait. These are the rules
the engine keeps around it (FOR-112).

- **The step goes on with the answer.** A step whose role keeps a session
  resumes it with the question, the answer and what the task carried while it
  waited (a refreshed branch's notice) as the next message. If the backend
  refuses the session id, the runner starts a fresh session with the step's
  whole prompt plus the answer (`AgentRunConfig.fallback_prompt`).
- **Asks are bounded.** An ask gives its visit back, so `max_visits` never
  applies. A step that asks `MAX_ASKS_IN_A_ROW` (3) questions in a row, with no
  other outcome and no commit in between, is blocked; the reason and a
  `workflow.questions_exceeded` event name the step. Guidance and unblock
  take it from there.
- **Answers are task context.** Every agent prompt of the task (a later round
  of the step, the reviewer) carries a section listing the questions already
  answered, so it does not ask them again or fault work that follows them.
  The answer being delivered now is its own section, once.

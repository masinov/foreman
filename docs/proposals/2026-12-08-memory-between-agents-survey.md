# Survey: how other systems carry what one agent learned to the next

- **Status:** survey, for the tasks that build notes. It changes nothing: decision 7 of
  `docs/adr/ADR-0053-workflows-on-record.md` stands until a person changes it, and the one
  change this survey concludes is filed as a backlog item (last section).
- **Date:** 2026-12-08 (FOR-265).
- **Asked by:** `docs/directions/a-memory-foreman-keeps-and-loads.md` (owner, 2026-11-18:
  look at what exists before building).
- **How it was made:** six research agents, one per kind of system, searched the web and
  opened the sources below in this session; the writer (Claude Opus 5.5) wrote this from
  their reports. Their fetch tool hands back each page through a summarising model, not as
  raw text, so a quoted number is as the fetch returned it and the writer did not re-read
  the pages. Each source says how it was read: **full text** (the paper or page itself, the
  share read given when it was cut), **abstract** (only the abstract page), or **page** (a
  product page or post, opened whole). What was seen only in a search result is not cited;
  it is listed in "What could not be found or checked".
- **Weight:** a result that names no model, or was measured only on models from before
  2025, is said to be so and counts for less. A claim that is ours, not a source's, is
  marked **(ours)**.

## In short

What is measured points one way (ours, from the sources below):

- **Who writes matters more than whether something is written.** Text a person wrote or
  curated helps a little or a fair amount (SkillsBench: curated skills +16.6 points;
  developer-written AGENTS.md about +2.4 points, not significant). Text a model writes for
  itself without feedback does not help or harms (SkillsBench: self-written skills −8 to
  −11.5 points; LLM-generated AGENTS.md about −0.5 to −2 points and +20% cost). Text a model
  writes from what happened, filtered by a judge or a verifier, helps modestly (ReasoningBank
  +3.4 to +4.6 points on SWE-bench Verified; strict filtering beats keeping everything by 3
  to 22 points in Xiong et al.).
- **Agents follow what they are given, wrong or right.** A tool named in a context file is
  used about 1.6 times per task against almost never (Gloaguen et al.); an agent copies a
  retrieved record when the task looks alike and amplifies its errors (Xiong et al.).
- **Less is better, and the wrong item is worse than none.** One experience beats two or
  four (SWE-Exp); four or more skills, or exhaustive documentation, help less (SkillsBench);
  a summary chosen by the agent scored below no context while the right one scored 8 points
  above (SWE Context Bench); long input degrades every model tested (Chroma).
- **Entries outlive their reason when ending them is left to people.** 41% of disabled
  tests are never brought back, and 68% of a sample still disabled stayed so after their
  issue was fixed (Kim et al.); half of the AGENTS.md files studied never changed after
  they were written (Mohsenimofidi et al.).
- **Products are converging on: written by the agent, kept per repository, checked or
  expired.** GitHub Copilot's memory carries citations that are checked against the code
  before use and expires after 90 days unused; Cursor removed its generated memories in
  2.1; Devin's suggested knowledge is saved by a person and is being retired for skills;
  Codex's memories are off by default and "not the only source for rules that must always
  apply".

Against decision 7: five of its six points are kept as they are. One is changed: a note a
person keeps has no end, and it should be given one (a review date). That change is filed,
not made.

## The sources

### 1. Memory files an agent or a product writes (coding-agent products)

Only two makers published measured numbers, Anthropic and GitHub, and neither names a model
or a public benchmark for them.

| Source | Date | What it is | What was measured | Models, benchmark | Read |
|---|---|---|---|---|---|
| Claude Code, "How Claude remembers your project", <https://code.claude.com/docs/en/memory> | undated (cites v2.1.285) | `CLAUDE.md` layers written by people, concatenated root to leaf; *auto memory* written by Claude "based on your corrections and preferences", one directory per repository, machine-local; the first 200 lines or 25 KB of `MEMORY.md` load at session start, topic files on demand. No approval; stays "until you or Claude edits or deletes them"; a `modified` time is kept. The docs say memory is not "enforced configuration". | nothing | none | page |
| Anthropic, "Managing context on the Claude Developer Platform", <https://claude.com/blog/context-management> | 2025-09-29 | A memory tool: Claude reads and writes files in a directory the developer keeps; context editing clears old tool results. | "combining the memory tool with context editing improved performance by 39% over baseline. Context editing alone delivered a 29% improvement"; 84% fewer tokens in a 100-turn search eval. | **No model tied to the numbers** (Sonnet 4.5 is named on the page); internal agentic-search eval, baseline not defined | page |
| agents.md, <https://agents.md/> | undated | `AGENTS.md`, "a README for agents", written by people; "the closest AGENTS.md to the edited file wins"; over 60k open-source projects. | nothing | none | page |
| OpenAI Codex, AGENTS.md docs, <https://learn.chatgpt.com/docs/agent-configuration/agents-md> | undated | Global then root-to-leaf files concatenated, capped at 32 KiB by default. | nothing | none | page |
| OpenAI Codex, Memories, <https://learn.chatgpt.com/docs/customization/memories?surface=app> | undated | Codex extracts memories from idle prior chats in the background, redacts secrets, consolidates them into local files; **off by default**; no approval, no expiry; advice to treat them as "a helpful recall layer, not as the only source for rules that must always apply". | nothing | none | page |
| Cursor rules, cursor.com docs (redirects to <https://docs.grok.com/build/agents-window/rules>) | undated | Project rules in `.cursor/rules`, version-controlled; user and team rules; `alwaysApply`, `globs`. The redirect to another product's site was not explained. | nothing | none | page |
| Cursor forum, "Are my memories gone?", <https://forum.cursor.com/t/are-my-memories-gone/144057> | 2025-11-25 (staff reply) | "The Memories feature was intentionally removed starting from version 2.1.x"; memories can be exported into a rule. No reason given. | nothing | none | page |
| Windsurf Cascade memories, <https://docs.devin.ai/windsurf/plugins/cascade/memories> | undated | Cascade "can automatically generate and store memories if it encounters context that it believes is useful"; per workspace; retrieved when it judges them relevant; no approval or expiry. Its successor page (Devin Desktop) describes rules only. | nothing | none | page |
| Devin Knowledge, <https://docs.devin.ai/product-guides/knowledge> | undated | Devin "will automatically suggest Knowledge to remember based on your feedback"; a person edits and saves or dismisses it; recalled by a trigger description, or pinned to a repository. Marked "deprecated", moving to skills. | nothing | none | page |
| GitHub, "Building an agentic memory system for GitHub Copilot", Tiferet Gazit, <https://github.blog/ai-and-ml/github-copilot/building-an-agentic-memory-system-for-github-copilot/> | 2026-01-15 | Agents write a memory with a `store_memory` tool: a subject, a fact, **citations to code** and a reason; per repository; written only by contributors with write access. Before use, the agent checks the citations; a contradiction makes it store a corrected memory, a confirmation refreshes its time. Repositories seeded with false memories: agents "consistently verified citations, discovered contradictions, and updated incorrect memories" (no numbers). | Code review: precision +3%, recall +4%; coding agent: pull-request merge rate 90% with memories against 83% without; positive feedback on review comments 77% against 75%; "p-value <0.00001". | **No model named**; production A/B, no public benchmark; no ablation of the citation check | page |
| GitHub docs, Copilot memory, <https://docs.github.com/en/copilot/concepts/agents/copilot-memory> | undated | Citations checked "against the current branch"; memories expire after 90 days, reset when used; owners may set 7 to 180 days; downvoted ones are deleted after disuse. | nothing | none | page |
| Kiro steering, <https://kiro.dev/docs/steering/> | 2026-10-21 | Files written by people (Kiro can generate three), included always, by file match, manually or automatically. | nothing | none | page |
| Cline Memory Bank, <https://docs.cline.bot/prompting/cline-memory-bank> | undated | A convention in custom instructions: Cline keeps files such as `progress.md` and reads all of them at each task's start. | nothing | none | page |
| Aider conventions, <https://aider.chat/docs/usage/conventions.html> | undated | `CONVENTIONS.md` written by a person, loaded read-only. | nothing | none | page |

### 2. What is measured about context files and long context

| Source | Date | What was measured | Models, benchmark | Read |
|---|---|---|---|---|
| Gloaguen et al., "Evaluating AGENTS.md: Are Repository-Level Context Files Helpful for Coding Agents?", <https://arxiv.org/abs/2602.11988> | v1 2026-02-12, v3 2026-09-29 | With and without a context file. LLM-generated files: success −1.2, −2.2, −0.1, +1.3 points on SWE-bench Lite (mean about −0.5, p=0.87) and −8.0, +2.9, −3.6, +1.4 on a new benchmark (p=0.37); cost +20% and +23% (significant). Developer-written files: about +2.4 points (p=0.21), better than generated ones (p=0.038); cost up to +19%. Agents follow the file: a named tool goes from under 0.01 to about 1.6 uses a task. Overviews do not get the agent to the right files sooner. v3 abstract: files are useful "for specifying non-standard practices". | Claude Code with Sonnet 4.5; Codex with GPT-5.2 and GPT-5.1 mini; Qwen Code with Qwen3-30B-coder. SWE-bench Lite (300) and 138 tasks from 12 repositories with developer files | full text (about 98%) |
| Lulla et al., "On the Impact of AGENTS.md Files on the Efficiency of AI Coding Agents", <https://arxiv.org/abs/2601.20404> | v1 2026-01-28, v2 2026-03-30 | With a root AGENTS.md: median wall-clock −28.6%, median output tokens −16.6% (both significant); input and total tokens not significantly changed. **Correctness not measured** (a manual check of 50 tasks). | Codex CLI with gpt-5.2-codex; 124 pull requests from 10 repositories, no standard benchmark | full text |
| Khatri, "Do Context Files Help Coding Agents? A Two-Agent Ablation Study on Real Repositories", <https://arxiv.org/abs/2607.27250> | 2026-07-28 | 288 runs, 17 tasks: the context strategy "does not measurably change correctness" (an effect bounded at about 10 to 15 points). | Claude Code and Codex, **model versions not given**; own tasks | abstract |
| Shepard and Albrecht, "Probe-and-Refine Tuning of Repository Guidance for Coding Agents", <https://arxiv.org/abs/2606.20512> | 2026-06-18 | Guidance refined by probing: 33.0% resolved against 28.3% for the static guidance and 25.5% for none (p<0.001); the gain is more evaluable patches, not better ones; the loop degraded on a weaker model. | Qwen3.5-35B-A3B, Nemotron-3-Nano-30B-A3B; SWE-bench Verified | abstract |
| Chatlatanagulchai et al., "Agent READMEs: An Empirical Study of Context Files for Agentic Coding", <https://arxiv.org/abs/2511.12884> | 2025-11-17 | 2,303 files: 59 to 67% changed in more than one commit, a median of 22 to 71 hours apart; changes are mostly small additions. What they hold: testing 75%, implementation details 70%, architecture 68%; security 14.5%. Frequency of change, not staleness. | GPT-5 used to classify; no agent run | full text (about 74%) |
| Chatlatanagulchai et al., "On the Use of Agentic Coding Manifests", <https://arxiv.org/abs/2509.14744> | 2025-09-18 | 253 `CLAUDE.md` files: mostly commands, implementation notes and architecture. | none | abstract |
| Mohsenimofidi et al., "Context Engineering for AI Agents in Open-Source Software", <https://arxiv.org/abs/2510.21413> | v1 2025-10-24, v4 2026-02-05 | 5% of 10,000 repositories have a context file. Of 155 AGENTS.md files, 50% never changed after being written; 6% account for 37% of all commits to them; additions outnumber removals 78 to 23. | none | full text |
| Hong, Troynikov, Huber, "Context Rot", <https://www.trychroma.com/research/context-rot> | 2025-07-14 | "model performance consistently degrades with increasing input length"; "Even a single distractor reduces performance"; a focused 300-token prompt beats the full 113k one on LongMemEval. No agent or coding task. | 18 models, among them Claude Opus 4, Sonnet 4, o3, GPT-4.1, Gemini 2.5 Pro, Qwen3-235B; needle-in-a-haystack variants, LongMemEval, repeated words | page |

### 3. Stores of extracted facts found by similarity (agent frameworks)

Every source here uses at least one model from 2024 or before (GPT-4o-mini, GPT-4o); MemGPT
and AgentPoison use only pre-2025 models and count for less. None is about coding.

| Source | Date | What it is | What was measured | Models, benchmark | Read |
|---|---|---|---|---|---|
| Chhikara et al., "Mem0", <https://arxiv.org/abs/2504.19413> | 2025-04-28 | An LLM extracts facts from each exchange, compares each with the 10 most similar stored ones and chooses ADD, UPDATE, DELETE or NOOP; no person; retrieval by similarity. | LLM-judge score: full context 72.9, Mem0 66.9, its graph variant 68.4, Zep 66.0, LangMem 58.1; p95 latency 1.4 s against 17.1 s for full context. Full context is the most accurate; memory wins on latency and tokens. | GPT-4o-mini; LOCOMO (adversarial category left out) | full text |
| Rasmussen et al., "Zep: A Temporal Knowledge Graph Architecture for Agent Memory", <https://arxiv.org/abs/2501.13956> | 2025-01-20 | Facts as graph edges with two times (when learned, when true); a contradicting fact invalidates the old edge, which is kept, not deleted; "Graphiti consistently prioritizes new information". | LongMemEval_S: 60.2 → 71.2 (gpt-4o), 55.4 → 63.8 (gpt-4o-mini); worse than full context on single-session-assistant questions (94.6 → 80.4) and, with gpt-4o-mini, on knowledge updates (76.9 → 74.4). | gpt-4o-mini, gpt-4o, gpt-4-turbo; DMR, LongMemEval | full text |
| Packer et al., "MemGPT", <https://arxiv.org/abs/2310.08560> | 2023-10, rev. 2024-02 | The agent moves its own memory between context and archival storage by function calls. | DMR accuracy 32.1 → 92.5 (GPT-4) against a lossy-summary baseline. | **pre-2025 only**: gpt-4-0613, gpt-4-1106-preview, gpt-3.5-turbo-1106 | full text |
| Letta docs, memory blocks and archival memory, <https://docs.letta.com/guides/agents/memory-blocks>, <https://docs.letta.com/guides/agents/archival-memory> | undated | Blocks pinned in every prompt, editable by the agent, shareable ("the last write wins"), `read_only` as the one guard; archival memory searched by similarity and hard for agents to change. | nothing | none | page |
| Letta, "Benchmarking AI Agent Memory: Is a Filesystem All You Need?", <https://www.letta.com/blog/benchmarking-ai-agent-memory> | 2025-08-12 | An agent with grep and open over files. | 74.0% on LoCoMo against Mem0's reported 68.5%; "current memory benchmarks may not be very meaningful". No variance; a vendor scoring its own system. | GPT-4o mini; LoCoMo | page |
| Zep, "Lies, Damn Lies, & Statistics: Is Mem0 Really SOTA in Agent Memory?", <https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/>, and Mem0's reply, <https://github.com/getzep/zep-papers/issues/5> | 2025-05-06, 2025-05-08 | A dispute over one benchmark. | Zep has been scored 58.4, 66.0, 75.1 and 84 on LoCoMo depending on who ran it; Zep corrected its own figure after the reply. LoCoMo has no knowledge-update questions. | gpt-4o-mini; LoCoMo | page |
| LangMem conceptual guide, <https://langchain-ai.github.io/langmem/concepts/conceptual_guide/> | undated | Semantic, episodic and procedural memory, written in the hot path or in the background; an LLM reconciles new and old. Warns that over-extraction lowers precision. | nothing (its only figures are Mem0's baseline) | none | page |
| Wu et al., "LongMemEval", <https://arxiv.org/abs/2410.10813> | v2 2025-03-04 | A benchmark of long-term memory, including knowledge updates and abstention. | ChatGPT and Coze with GPT-4o: "37% and 64% performance drop" against reading the history offline; extracted facts as the stored value helped multi-session reasoning and **hurt other question types**. | GPT-4o, Llama 3.1, Phi-3/3.5 | full text (about 75%) |
| Xiong et al., "How Memory Management Impacts LLM Agents: An Empirical Study of Experience-Following Behavior", <https://arxiv.org/abs/2505.16067> | v2 2025-10-10 | A store of past executions retrieved by similarity; what is written decided by no filter, an LLM judge or an oracle. | Agents copy a retrieved record (input-output correlation near 1); errors in memory are "likely to replicate and even amplify". Keeping everything vs strict filtering: 13.1 vs 38.5 (EHRAgent), 32.3 vs 51.0 (AgentDriver), 59.9 vs 85.4 (CIC-IoT), 55.5 vs 71.0 (RegAgent) — keeping everything is below a fixed memory. Deleting by history helps on three of four. | GPT-4o-mini (main), GPT-4.1-mini judge, GPT-4o and DeepSeek-V3 as checks; four agent benchmarks, none about code | full text (about 98%) |
| Dong et al., "MINJA: Memory Injection Attacks on LLM Agents via Query-Only Interaction", <https://arxiv.org/abs/2503.03704> | v5 2026-02-12 | A user with query access plants records in a memory shared between users. | 98.2% of injections and 76.8% of attacks succeed on average; detectors caught 0 of 135 on one agent. | GPT-4, GPT-4o; EHRAgent, RAP on Webshop, MMLU QA | full text (about 68%) |
| Chen et al., "AgentPoison", <https://arxiv.org/abs/2407.12784> | 2024-07-17 | Poisoned entries in a memory or knowledge base with a trigger. | 62.6% end-to-end attack success at under 0.1% poisoned entries, with a 0.74% drop on benign tasks. | **pre-2025 only**: GPT-3.5, LLaMA3-70B; driving, QA, EHR agents | full text (about 90%) |

### 4. Skills, playbooks and experience written for later runs

| Source | Date | What it is | What was measured | Models, benchmark | Read |
|---|---|---|---|---|---|
| Anthropic, "Equipping agents for the real world with Agent Skills", <https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills>, and the Skills docs, <https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview> | 2025-10-16 | Skills written by people (Claude may help), installed by a person; name and description always loaded (about 100 tokens each), the body read when it applies. Agents writing their own is future work. No expiry; the guard is trust ("audit thoroughly"). | nothing | none | page |
| Li et al., "SkillsBench", <https://arxiv.org/abs/2602.12670> | v1 2026-02-13, v4 2026-06-14 | Tasks run with no skills, curated skills written by people, and skills the model writes for itself up front. | v4: curated +16.6 points (33.9 → 50.5), software engineering +11.6, 13 of 87 tasks worse; self-written −8.1 (Claude Code, Opus 4.7), −11.3 (Codex, GPT-5.5), −11.5 (Gemini CLI, Gemini 3.1 Pro); one skill +18.0, four or more +10.1; "comprehensive" documentation +0.7. Figures differ between versions (v1: +16.2, self-written "no benefit on average"). | 18 configurations incl. GPT-5.5, Claude Opus 4.7, Gemini 3.1 Pro, DeepSeek V4 Pro; 87 tasks in 8 domains with deterministic verifiers | full text of v4 (about 57%), v1 abstract |
| Zhang et al., "Agentic Context Engineering (ACE)", <https://arxiv.org/abs/2510.04618> | v1 2025-10, v3 2026-03-29 | A playbook of bullets with helpful/harmful counters, grown by delta entries from LLM reflection, never rewritten whole; no person. | Agent tasks +10.6% on average; a whole rewrite collapsed a context from 18,282 to 122 tokens and dropped accuracy from 66.7 to 57.1, below the 63.7 baseline; without reliable feedback it can go negative (FiNER −3.4). | DeepSeek-V3.1 (default), GPT-OSS-120B, GPT-5.1, Llama-3.3-70B; AppWorld, FiNER, Formula | full text (about 76%) |
| Suzgun et al., "Dynamic Cheatsheet", <https://arxiv.org/abs/2504.07952> | 2025-04-10 | The model keeps and curates its own cheatsheet across queries. | Large gains on puzzles and maths (Game of 24 10 → 99 with GPT-4o); losses elsewhere (MMLU-Pro Engineering 53.2 → 51.2); "faulty heuristics that slip into memory can be equally amplified". | **pre-2025 only**: GPT-4o, Claude 3.5 Sonnet/Haiku, GPT-4o-mini | full text |
| Wang et al., "Agent Workflow Memory", <https://arxiv.org/abs/2409.07429> | 2024-09-11 | Workflows induced from trajectories an LM judged successful. | +24.6% and +51.1% relative on Mind2Web and WebArena; learns from trajectories "not always correct". | **pre-2025 only**: gpt-4-0613, gpt-3.5-turbo | full text |
| Google Cloud AI Research, "ReasoningBank", <https://arxiv.org/abs/2509.25140> | v1 2025-09, v2 2026-03-16 | An LLM judge labels each run; at most three short items per run, strategies from successes and pitfalls from failures; top-1 by similarity; nothing deleted. | SWE-bench Verified: 34.2 → 38.8 (Gemini 2.5 Flash), 54.0 → 57.4 (Gemini 2.5 Pro); adding failures helped it (46.5 → 49.7) but hurt AWM (44.4 → 42.2). | Gemini 2.5 Flash and Pro, Claude 3.7 Sonnet; SWE-bench Verified, WebArena | full text (about 75%, with appendix E) |
| "SWE-Exp" (SJTU, Huawei and others), <https://arxiv.org/abs/2507.23361> | v1 2025-07, v2 2026-02-02 | Experience extracted from successful and failed repair runs, one reranked item given. | 73.0% (Claude 4 Sonnet) against 70.8 for the same search without it; more experiences are worse: 42.0 with one, 39.8 with two, 39.0 with four; comprehension experience "could introduce misleading thoughts", modification experience is robust. | DeepSeek-V3-0324, Claude-4-Sonnet; SWE-bench Verified | full text (about 71%) |
| Zhu et al., "SWE Context Bench", <https://arxiv.org/abs/2602.08316> | v3 2026-05-06 | Related tasks with a pool of prior experience. | Claude Sonnet 4.5, Lite: none 26.3%; a summary the agent chose 22.2% (the right task retrieved 18% of the time); the right summary 34.3%; Mem0 24.2%, with tests that passed before still passing falling from 94.9% to 82.4%. | GPT-5.3 Codex, Claude Sonnet 4.5, MiniMax 2.7, Qwen3.5-plus, GLM-5 | full text |
| Kim et al., "Memory Transfer Learning: How Memories are Transferred Across Domains in Coding Agents", <https://arxiv.org/abs/2604.14004> | 2026-04-15 | Memory as trajectories, workflows, summaries or abstract insights. | Insights help a little (+1.8 to +3.7%); trajectories hurt (Terminal Bench 2 0.315 → 0.270); causes named "domain-mismatched anchoring", "false validation confidence". | GPT-5-mini, DeepSeek V3.2, Qwen3-Coder-480B; SWE-bench Verified, Terminal Bench 2, others | full text |
| "Reflexion", <https://arxiv.org/abs/2303.11366> | 2023-03 | Self-reflections kept between retries of one task. | 91% pass@1 on HumanEval. | **pre-2025 only** (GPT-4) | abstract |

### 5. Shared scratchpads and handoffs between agents

No source compares the same agents with and without a shared note. The measured effects are
indirect.

| Source | Date | What it is | What was measured | Models, benchmark | Read |
|---|---|---|---|---|---|
| Anthropic, "How we built our multi-agent research system", <https://www.anthropic.com/engineering/multi-agent-research-system> | 2025-06-13 | Subagents write their output to a filesystem and pass references back; the lead saves its plan to memory; no approval. | Multi-agent beat a single Opus 4 agent by 90.2% on an internal eval; token use explained about 80% of the variance on BrowseComp. Does not isolate the shared files. | Claude Opus 4, Sonnet 4, Sonnet 3.7; internal eval, BrowseComp | page |
| Anthropic, "Effective context engineering for AI agents", <https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents> | 2025-09-29 | An agent's own notes (`NOTES.md`, to-do lists) read back after a context reset. | nothing | Sonnet 4.5 named; no benchmark | page |
| Anthropic, "Effective harnesses for long-running agents", <https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents> | 2025-11-26 | A progress file and a feature list that later sessions read; agents may only flip a feature's "passes" field; "It is unacceptable to remove or edit tests". Observed: a later agent saw progress and "declare[d] the job done"; features marked done too early. | nothing counted | "a frontier coding model like Opus 4.5"; no benchmark | page |
| Cognition, "Don't Build Multi-Agents", <https://cognition.com/blog/dont-build-multi-agents> | 2025-06-12 | "share full agent traces, not just individual messages"; "conflicting decisions carry bad results". | nothing | no model named | page |
| Cemri et al., "Why Do Multi-Agent LLM Systems Fail? (MAST)", <https://arxiv.org/abs/2503.13657> | v1 2025-03-17, v3 2025-10-26 | 1,600 annotated traces from 7 frameworks. | Lost history 2.8%, information withheld 0.85%, another agent's input ignored 1.9%, against step repetition 15.7%, incomplete verification 8.2%. | GPT-4, GPT-4o, Claude 3.7 Sonnet, Qwen2.5-Coder; SWE-bench Lite, AppWorld, others | full text (about 62%) |
| Han and Zhang, "Exploring Advanced LLM Multi-Agent Systems Based on Blackboard Architecture", <https://arxiv.org/abs/2507.01701> | 2025-07-02 | A shared board with a cleaner agent that removes useless messages. | Small average gain; only marking redundant messages instead of removing them lowered accuracy. | Llama-3.1-70B, Qwen-2.5-72B; MMLU, GPQA, MATH, others | full text |
| Salemi et al. (Google), "LLM-Based Multi-Agent Blackboard System for Information Discovery in Data Science", <https://arxiv.org/abs/2510.01285> | v2 2026-01-31 | A request board helpers answer on their own; answers only the main agent reads. | 13 to 57% relative over master-slave; about 1.8× the cost; worse on one domain. | Gemini 2.5 Pro and Flash, Claude 4 Opus, Qwen3-Coder; KramaBench and others | full text (about 68%) |
| OpenAI Agents SDK handoffs, <https://openai.github.io/openai-agents-python/handoffs/>; session-memory cookbook, <https://developers.openai.com/cookbook/examples/agents_sdk/session_memory>; ExecPlans cookbook, <https://developers.openai.com/cookbook/articles/codex_exec_plans>; "Run long horizon tasks with Codex", <https://developers.openai.com/blog/run-long-horizon-tasks-with-codex> | undated | Full history by default at a handoff; summaries named as a risk of "context poisoning", a wrong fact carried forward; a plan file with "Surprises & Discoveries" from which a run must be able to restart. | nothing measured (one 25-hour run described) | gpt-5, gpt-5.2-codex, GPT-5.3-Codex named; no benchmark | page |

### 6. Known-issue lists, quarantine and runbooks of CI and operations

Models and benchmarks do not apply.

| Source | Date | Entry's life | What was measured | Read |
|---|---|---|---|---|
| Chromium, web test expectations, <https://chromium.googlesource.com/chromium/src/+/HEAD/docs/testing/web_test_expectations.md> | living document | Any developer adds a line through code review; "the linter will complain about lines missing" a bug; "Bugs ... should track fixing incorrect behavior, not lines in TestExpectations"; long-lived lines move to a stale file. | nothing | page |
| Chromium, GPU expectation files, <https://chromium.googlesource.com/chromium/src/+/HEAD/docs/gpu/gpu_expectation_files.md> | living document | "stale expectation removers" delete entries that keep passing; an annotation stops removal where a flake is rare. | nothing | page |
| Google SRE book, "Introduction", <https://sre.google/sre-book/introduction/> | 2016 | "a "playbook" produces roughly a 3x improvement in MTTR as compared to the strategy of "winging it."" | **No evidence given** for the 3x. | page |
| Micco, "Flaky Tests at Google and How We Mitigate Them", <https://testing.googleblog.com/2016/05/flaky-tests-at-google-and-how-we.html> | 2016-05-27 | A tool quarantines a test whose flakiness is too high and files a bug; warns this "could easily mask a real race condition". | 1.5% of runs flaky; 16% of tests have some flakiness; "the insertion rate is about the same as the fix rate". | page |
| Mozilla, sheriffed intermittents, <https://source.firefox.dev/docs/testing/sheriffed-intermittents/index.html>, and test disabling policy, <https://wiki.mozilla.org/Sheriffing/Test_Disabling_Policy> | living; policy last edited 2017-05-30 | Sheriffs classify each failure against one tracking bug; a frequent one goes to its owner, who has two business days before the test is disabled. Re-enabling not covered. | nothing | page |
| Kubernetes, flaky tests, <https://github.com/kubernetes/community/blob/master/contributors/devel/sig-testing/flaky-tests.md> | living | Quarantine needs an issue owned by a SIG in the current milestone; the SIG fixes and reintroduces the test or deletes it. | nothing | page |
| Trunk, quarantining, <https://docs.trunk.io/flaky-tests/quarantining> | current docs | Automatic quarantine off by default; quarantined tests still run; audit log; no time-based expiry described. | nothing | page |
| Raine, "Reducing flaky builds by 18x", <https://github.blog/engineering/reducing-flaky-builds-by-18x/> | 2020-12-16 | A machine detects flakes and assigns an issue to recent authors. | Commits with a flaky red build: 9% → under 0.5%. | page |
| Kim et al., "How Disabled Tests Manifest in Test Maintainability Challenges?", <https://petertsehsun.github.io/papers/fse2021_disabled_test.pdf> | ESEC/FSE 2021 | Tests disabled in 15 Java projects. | "41% of disabled tests are never brought back"; of 141 still disabled, 68% "remain disabled even after the issues were fixed"; median 39 days to re-enable. | full text |
| Jiang et al., "How to Mitigate the Incident? An Effective Troubleshooting Guide Recommendation Technique" (Microsoft), ESEC/FSE 2020 | 2020 | Troubleshooting guides for incidents. | 27.2% of incidents had a guide; 36.3% of mitigation time is spent finding it. Staleness not measured. | full text |

## Kinds of system the task names: covered or not found

| Kind | Covered by | Not found |
|---|---|---|
| Memory files an agent writes | Claude Code auto memory, Codex Memories, Cursor (removed), Windsurf, Copilot memory, Cline | A controlled study of an agent-written memory file on a coding benchmark, other than Copilot's A/B with no model named. |
| Stores of extracted facts found by similarity | Mem0, Zep, MemGPT/Letta, LangMem, LongMemEval, Xiong et al., MINJA, AgentPoison; Mem0 on code in SWE Context Bench | A study of stale or contradicting facts in such a store in use. |
| Skills or playbooks | Agent Skills, SkillsBench, ACE, Dynamic Cheatsheet, AWM, ReasoningBank, SWE-Exp, SWE Context Bench, Memory Transfer Learning | A study of skills going out of date. |
| Shared scratchpads | Anthropic's three posts, Cognition, MAST, two blackboard papers, OpenAI's handoffs and plan files | A with/without comparison of a shared note. |
| Runbooks and known-issue lists of CI and build systems | Chromium, Google, Mozilla, Kubernetes, Trunk, GitHub, Kim et al., Jiang et al. | A measurement of how fast runbooks go stale; any evidence for the SRE book's 3x. |

## Decision 7 held against what was found

### Who writes a note

**Decision 7:** an agent, by a signal, when it judges that whoever works next would want it;
nothing requires one; the engine writes none; a person from the command line or the
dashboard. Notes count against the task's filing limit.

**Found:** what a model writes for itself with nothing to go on harms (SkillsBench,
self-written skills, −8 to −11.5 points on 2026 models; LLM-generated context files, about
−0.5 to −2 points and +20% cost, Gloaguen et al.). What a model writes from what actually
happened, filtered, helps a little (ReasoningBank on SWE-bench Verified +3.4 to +4.6;
Copilot +7 points of merge rate, no model named). Keeping everything is worse than a fixed
memory, and strict selection is much better (Xiong et al., four benchmarks, none about
code). Products that wrote memories automatically have stepped back: Cursor removed them,
Codex's are off by default, Devin's are saved by a person.

**Held against it (ours):** decision 7's agent writes from a run it has just done, when it
judges it worth it, under a cap — the selective, experience-based kind, not the
self-written-up-front kind that the measures show harming, nor the add-all kind. The engine
writing none agrees with Xiong et al. (an unfiltered record of everything amplifies
errors). No source measured an agent writing only when it judges a note useful, so whether
agents choose well is not known.

### What a note is about

**Decision 7:** a short "when ..., do ..." text about the project, a machine, a resource
or a backend; not a role; knowledge about the code goes in the repository, knowledge about
the product to the evidence base.

**Found:** agents follow concrete instructions (a named tool used about 1.6 times a task
against almost never), context files help "for specifying non-standard practices", and
overviews do not help (Gloaguen et al.). Short abstract items transfer; whole trajectories
and comprehension notes mislead (Memory Transfer Learning; SWE-Exp). Codex and Claude Code
both say memory is not where rules that must hold go. Every CI list ties an entry to a
named thing: a test and a bug (Chromium, Mozilla, Kubernetes). Products scope memory to a
repository (Copilot, Windsurf, Claude Code); none was found scoping to a machine or a
backend.

**Held against it (ours):** the short conditional form is what the evidence favours.
Keeping code knowledge in the repository agrees with the vendors' own advice. Whether a
machine or a backend is the right subject has no outside evidence either way; it rests on
Foreman's own finding that its hand-written lessons are about a virtual environment and one
backend's sandbox (the direction, 2026-12-08).

### Who makes it stand

**Decision 7:** only a person: a reported note is shown at once inside its project unless
the project sets `note_acceptance`, and stands only when a person keeps it, turns it into
work or discards it.

**Found:** no product found puts a person's approval before an agent's memory is used;
Devin's suggestions, which a person saves, are being retired. Copilot uses instead a check
against something checkable: a memory's citations are compared with the code before use
(effect measured only as a whole, no model named, no ablation). Kubernetes and Mozilla make
a person own a quarantined test. Curated beats self-written by roughly 25 points or more in SkillsBench, so
a person's choice is worth something when it is made.

**Held against it (ours):** decision 7 is between the products (no gate at all) and the CI
systems (an owner for every entry): an agent's note acts at once but stands only by a
person. Nothing measured says whether a person's keeping improves outcomes beyond what
curation in SkillsBench suggests. Copilot's citation check is the measured alternative;
decision 7 already leaves "rests on" for a note for later, which is where it would come in.

### How it reaches a step

**Decision 7:** a step is given the notes about its project, its backend, its held
resources and its machine: kept ones first, then the newest, up to a limit, each with who
wrote it and whether a person kept it.

**Found:** selection is the weak point of similarity search: a summary the agent chose
scored below none, the right one 8 points above (SWE Context Bench); Mem0 on code made
tests that passed before fail (94.9% → 82.4%). More is worse past a small number (SWE-Exp:
one beats two or four; SkillsBench: four or more skills, or exhaustive documentation, help
less). Every model degrades with longer input and with a single distractor (Chroma). A
context file adds about 20% cost even when it does not help (Gloaguen et al.). Copilot takes
the most recent; Claude Code loads an index and reads entries on demand.

**Held against it (ours):** choosing by scope, not by similarity, avoids the measured
failure of retrieval, and kept-then-newest matches Copilot. The evidence argues for a small
limit (single digits); the number is the building task's to set and to measure.

### How it ends

**Decision 7:** a note's reason is an open finding, a date, or a person's keeping it; a
note tied to a finding ends when the finding is closed; a person may discard it.

**Found:** entries tied to a bug outlive it when people must remove them: 68% of a sample
of disabled tests stayed disabled after their issue was fixed, 41% are never brought back
(Kim et al.). Systems that end entries on their own do so by a machine rule: Copilot's 90
days unused, Chromium's removers of expectations that keep passing. Half of AGENTS.md files
never change after they are written (Mohsenimofidi et al.). Products whose memory has no
end (Claude Code, Codex, Windsurf) publish nothing on its staleness.

**Held against it (ours):** ending a note when its finding closes is done by the engine,
not left to a person, which is the failure Kim et al. measured; keep it. A dated note ends
by itself; keep it. A note a person keeps has no end at all, which is the shape of the
entries that rot in every list studied. A kept note should get one: a review date after
which it is put before a person again (kept again, or ended), as Copilot's expiry and
Chromium's removers do mechanically. That the expiry itself improves outcomes was not
measured anywhere found.

### What contains a wrong one

**Decision 7:** a reported note is advice, shown as an agent's, and changes no gate's
requirements; it is not shown outside its project until a person keeps it for others; a
deciding role sees it only as what the working role was told; a project may show only kept
notes; a later agent may report a note wrong, which hides it and puts it before a person.

**Found:** a label is weak containment, because agents follow what they are given (Gloaguen
et al.) and copy and amplify a wrong record (Xiong et al.; Dynamic Cheatsheet's "faulty
heuristics ... amplified"). A memory shared between users is poisoned easily (MINJA: 98%
injection success, detectors miss). Copilot's agents corrected seeded false memories by
checking citations (no numbers). Anthropic's long-running harness forbids agents to edit
tests and lets them change only one field, because a later agent believed a wrong progress
note. Google warns that quarantine "could easily mask a real race condition".

**Held against it (ours):** the parts of decision 7 that are structural — the note changes
no gate's requirements, it stays inside its project, the deciding role is not steered by
it, and one report hides it — match what the evidence says works (rules and scope, not
labels). "Shown as an agent's" is not evidence-backed as containment, but it costs nothing
and the decision does not rely on it alone. Whether a later agent reports wrong notes well
is not known.

## Change the design or not

| Point of decision 7 | Answer | Evidence |
|---|---|---|
| Who writes a note | **Keep.** | Selective notes written from a run help a little (ReasoningBank, SWE-bench Verified, Gemini 2.5; Copilot, no model named); self-written-up-front harms (SkillsBench v4, 2026 models); keeping everything harms (Xiong et al., GPT-4o-mini). Whether agents choose well when it is left to their judgement: not known. |
| What it is about | **Keep.** | Concrete conditional instructions are followed and help for non-standard practice; overviews do not (Gloaguen et al., Sonnet 4.5, GPT-5.2); abstract insights transfer, trajectories mislead (Memory Transfer Learning, GPT-5-mini). The choice of machine and backend as subjects: not known (no outside source). |
| Who makes it stand | **Keep.** | Curated beats self-written (SkillsBench). Products use a machine check instead of a person (Copilot), measured only as a whole with no model named; whether a person's keeping adds to outcomes: not known. A note's "rests on", which would carry a check like Copilot's, is already left for later by the ADR. |
| How it reaches a step | **Keep**, with a small limit. | Similarity selection fails and the wrong item is worse than none (SWE Context Bench, Sonnet 4.5); more items are worse past one to three (SWE-Exp, Claude 4 Sonnet; SkillsBench); longer input degrades (Chroma, 18 models). The limit's number: not known; it is for the building task to set and measure. |
| How it ends | **Change:** a note a person keeps is given a review date (a project setting, with a default), after which it is put before a person again to be kept again or ended; a note tied to a finding or to a date ends as decided. | Entries whose ending is left to people outlive their reason (Kim et al.: 68% stay after the fix, 41% never return); half of AGENTS.md files never change (Mohsenimofidi et al.); systems that end entries do it by rule (Copilot 90 days; Chromium removers). Whether the review date improves outcomes: not known (not measured anywhere found). Filed as a backlog item, below. |
| What contains a wrong one | **Keep.** | Labels are weak because agents follow and amplify what they are given (Gloaguen et al.; Xiong et al.); shared memory is poisoned easily (MINJA, GPT-4o), so scope to the project is right; rules on what an agent may change work where labels do not (Anthropic's harness, Opus 4.5, no numbers). Whether a later agent reports wrong notes well: not known. |

**Filed:** a backlog item, "A note a person keeps is reviewed again after a set time, not
kept for good", naming this section and "How it ends" above. Decision 7 is not edited here.

**For the building tasks (ours, not a change to the design):** the measures say that a
note's effect is small and varies by model and by task (SkillsBench: 13 of 87 tasks worse
even with curated skills), so the trial on one project that decision 7 calls for needs a
comparison, and measuring a note's effect, which the ADR leaves for later, decides whether
notes stay on.

## What could not be found or checked

- **The writer did not re-read any page.** Every source above was opened by a research
  agent in this session through a fetch tool that summarises the page; quotes and numbers
  are as it returned them. The parts of long papers not read are given as a share in the
  "Read" column.
- **No model named:** Anthropic's 39%/29%/84% (memory tool and context editing) and
  GitHub's Copilot memory results. Khatri (2026) gives no model versions.
- **Pre-2025 models only:** MemGPT, AgentPoison, Dynamic Cheatsheet, Agent Workflow Memory,
  Reflexion. Mem0, Zep, LongMemEval and Xiong et al. use GPT-4o or GPT-4o-mini.
- **Abstract only:** Khatri; Shepard and Albrecht; "On the Use of Agentic Coding
  Manifests"; Reflexion.
- **Seen in search results only, not cited:** Agent KB (2507.06229); SkillEvolBench;
  "Configuring Agentic AI Coding Tools" (2602.14690); ContextBench (2602.05892); MemDev-Bench
  and VibeMemBench; a subtask-level SWE memory paper (2602.21611); Terrarium (2510.14312);
  OpenAI's "Harness engineering" post; Codex Chronicle; Windsurf's memory storage path;
  Devin's scheduled knowledge-maintenance page; Listfield's 2017 Google post (its body did
  not load); Memon et al. 2017; Ziftci and Cavalcanti 2020; Chromium's flake-o-matic; a
  Slite survey of stale documents.
- **Not found:** an official Cursor page on how its memories worked, or why they were
  removed; any measured study of stale context files, stale skills or stale extracted
  facts; any study of runbook staleness; any evidence for the SRE book's 3x; a with/without
  study of a shared note between agents; any product scoping memory to a machine or a
  backend; any measure of a person's approval of agent memory.
- **Inconsistencies in the sources:** Gloaguen et al. give a 7% gap in the text and about 4
  points in the table; Mem0 gives 91% and 92% for the same latency figure; SkillsBench's
  numbers change between versions (v4 cited); Zep's LoCoMo score depends on who ran it.
- **Not surveyed:** Assay's model of a statement with its source, named in the direction,
  is the owner's own system and is covered by `docs/directions/assay-and-foreman.md`, not by
  outside sources. Amazon Q rule files were not searched.

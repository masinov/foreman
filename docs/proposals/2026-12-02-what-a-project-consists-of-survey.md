# Survey: what a software project consists of, and how to navigate it

- **Status:** survey; the decisions are in `docs/directions/what-a-project-consists-of.md`.
- **Date:** 2026-12-02
- **How it was made:** four research agents and one writer, from web sources and
  Foreman's records (read-only). Sources are cited inline. Where a source was not
  re-read, or was only a search summary, its research notes say so. Those notes
  are outside the repository.

**Superseded in part.** The owner settled the model after this survey, and the
direction file holds it. Read this survey for its evidence, not for its
proposal. In particular:
- there are no separate "areas": navigation uses the directory tree and path
  groups;
- "capability" is narrowed to a request an actor makes and the result it gets;
- constraints and qualities are rules;
- a feature is the name of a change;
- goals form one tree in which a task is a leaf.

---

## Derive Foreman's project map from its merges

A software project consists of four kinds of things and the work that changes them. **Structural elements** say where things are: areas, which are named sets of paths, then files, then symbols. **Capabilities** say what the system does: the owner's "functions" and long-lived features, including holistic qualities such as auditability. **Commitments** say what was decided or required: ADRs, spec sections and directions. **Work records** are goal, task, run, review, merge and finding. Every model surveyed (C4, Backstage, ArchiMate, SysML/Arcadia, OSLC, SPDX) converges on typed elements in a containment tree, typed directed relations with generated inverses, and views that are queries over one model. They split on whether facts are declared or derived. The facts that stay accurate are the ones derived from code and builds or checked on every change. Hand-declared facts decay, ownership and dependencies first. Foreman holds the one link that tools mining history recover only partly and with bias: the task that caused each merge, and the files that merge touched. Element history is therefore bookkeeping for Foreman, not inference. Claude's earlier proposal (goal, area, labels) is right in direction but incomplete. Goals should close. Areas should be declared as path patterns and computed per merge, never clustered. Labels should stay a declared vocabulary for routing and kind of work, never a stand-in for features. What it lacks is a **permanent capability axis** that goals advance and areas serve, and **lineage operations** that keep identity across renames, splits and merges. Maintenance needs no epic, because every merged task falls into areas automatically. Assay meets this ontology at one seam: capabilities and requirements are commitments, files and symbols at a merge commit are artifacts, a task's "rests on" entry with its commit is a binding with its snapshot (minus a role), and Foreman's "document changed" notice is a small, role-blind propagation finding. The first stage costs only SQL over records Foreman already keeps. Foreman's own project today has 111 recorded merges, 75 of which list their files, covering 688 distinct paths.

## Four kinds of things, and the work that changes them

### The models agree on structure and disagree on who writes it

C4 nests software system, container, component and code, with Person outside. Its own FAQ says system-context diagrams change slowly. Component diagrams "may change frequently", and code diagrams should not be made at all, or should be generated on demand ([C4 FAQ](https://c4model.com/diagrams/faq); [C4 abstractions](https://c4model.com/abstractions)). Structurizr turns C4 into a single model with many views. It derives "implied relationships" up the hierarchy, so a component's dependency is also its container's, and it attaches ADRs to elements only as documents ([Structurizr DSL](https://docs.structurizr.com/dsl/language)).

Backstage gives the cleanest split. People write a few `spec` fields in `catalog-info.yaml`: owner, system, provided and consumed APIs, `dependsOn`. Processors generate `relations` and `status`, which are read-only ([Backstage descriptor format](https://backstage.io/docs/features/software-catalog/descriptor-format); [well-known relations](https://backstage.io/docs/features/software-catalog/well-known-relations)). Backstage is also the best-documented case of hand-declared metadata decaying. Practitioners say ownership fields "go stale fastest because no one's job depends on keeping them accurate" ([tianpan.co forum](https://tianpan.co/forum/t/backstage-holds-89-market-share-but-only-10-internal-adoption-why/417), anecdotal). A 2026 essay argues each catalog fact should carry its provenance (observed, synthesized or declared) and a confidence, and that a gap should read "unknown" rather than be filled in. Its author sells a product in this space ([Economakis, Substack](https://thereliabilityengineering.substack.com/p/your-service-catalog-is-already-wrong)).

Architecture erosion research reaches the same conclusion from the other side. Developers detect erosion mostly through symptoms because tools are lacking, and its causes are largely non-technical ([Li et al., arXiv 2103.11392](https://arxiv.org/abs/2103.11392v1)). The one pattern with a built-in defence against decay is the fitness function: declare the intended boundaries once, derive the actual import graph on every change, and fail on the difference ([import-linter contract types](https://import-linter.readthedocs.io/en/stable/contract_types/)). Foreman already does this for its own code. `.importlinter` enforces the ADR-0032 layers contract.

None of the developer-facing models has a home for "function" or for "a feature spanning elements". In C4, a cross-container feature can only be a dynamic view or a tag filter. Backstage has no Feature, Function, Decision or Requirement kind. The vocabulary comes from elsewhere. ArchiMate separates **function** (internal behaviour grouped by competence), **process** (ordered behaviour that crosses functions) and **service** (the outward contract). Its core elements *realize* requirements ([Wikipedia: ArchiMate](https://en.wikipedia.org/wiki/ArchiMate)). Systems engineering *allocates* functions to components, so one function spans several components ([INCOSE Capella/SysML paper](https://mirror.umd.edu/eclipse/capella/publis/INCOSE_Capella_SysML_paper.pdf)). Enterprise capability maps name "what a business does … instead of how", with noun names, and practitioners value them because they stay stable while teams and applications change ([LeanIX](https://www.leanix.net/en/wiki/ea/best-practices-to-define-business-capabilities); [TOGAF Business Capabilities](https://pubs.opengroup.org/togaf-standard/business-architecture/business-capabilities.html)). The closest software-native version is OpenSpec. Its `openspec/specs/<capability>/spec.md` folders are a permanent source of truth organised by capability, and they are updated by merging the ADDED/MODIFIED/REMOVED deltas of each change when it is archived ([OpenSpec glossary](https://raw.githubusercontent.com/Fission-AI/OpenSpec/main/docs/glossary.md)).

### A proposed ontology for Foreman

Inference from the survey: Foreman needs four kinds of element and one set of work records, with relations typed and inverses generated as Backstage does. The table names each kind, gives an example from Foreman's own repository (illustrative, not a proposal for its actual list), and says who creates it.

| Kind | What it is | Example in Foreman | Lifetime | Created by |
|---|---|---|---|---|
| Area | A named set of path patterns, nested at most two deep | "Engine" = `foreman/engine/**`; "Task page" = `frontend/src/pages/task/**` | Permanent; renamed, split or merged by operation | Declared by a person; an agent may propose |
| File | A path at a merge commit | `foreman/store/migrations.py` | Follows git renames | Derived from git |
| Symbol | A function, class or method in a file | `merge_facts` in `foreman/engine/repo_facts.py` | Computed on demand | Derived by parser |
| Capability | What the system does, named as a noun phrase; kind `function` or `quality` | "Findings and the escape log"; "Auditability" (quality) | Permanent; few | Declared by a person; an agent may propose |
| Commitment document | A decision, requirement or direction, addressed by path and heading | ADR-0045; a spec section; `docs/directions/assay-and-foreman.md` | Superseded, never edited away | Written by people (and agents under review) |
| Goal | An outcome with a statement, resting on a document, that closes | "Findings can be triaged by an agent under policy" | Temporary | Declared at filing; an agent may propose |
| Work records | Task, run, review, merge, finding | FOR-147 and its merge | As now | Foreman |

Holistic features fit this shape without a special case. The systems-engineering reading is that performance, security or observability are functions allocated to many elements, or quality constraints, not code locations (inference from the Arcadia and capability-map sources above). In Foreman such a feature becomes a capability of kind `quality`, such as "Backend layering" or "One task at a time". Its evidence is the commitments it rests on (ADR-0032, ADR-0039) and the checks that enforce them (the import-linter contract, tests). Allocating it to every area is optional and usually pointless.

The relations, and where each comes from:

| Relation | From → to | Source | Exists today |
|---|---|---|---|
| part of | area → area | declared | no |
| contains | area → file | derived from declared patterns at each merge | path groups exist (ADR-0041 §1) but only route workflows |
| defines | file → symbol | derived (tree-sitter) | no |
| changed | merge → file | recorded at merge | yes: `engine.merge` payload lists up to 200 files with `files_total` (`foreman/engine/repo_facts.py`) |
| changed (rolled up) | merge → area, capability | derived | no |
| belongs to | task → goal (0 or 1) | declared at filing; agent may propose | no |
| advances | goal → capability | declared | no |
| allocated to | capability → area | proposed from merges, accepted by a person | no |
| rests on | task (later goal and capability) → document heading at a commit | declared | yes (ADR-0041 amendment FOR-93) |
| governs | commitment → area or capability | declared | no |
| concerns | finding → file | recorded | yes (`findings.path`) |
| introduced by, fixed by | finding → task | person; recorded | yes (escape log, ADR-0045) |
| verified by | capability or area → test | derived from imports and paths; proposed | no |
| co-changes with | area ↔ area | derived from merges | no |
| kind of work | task → feat, fix, refactor, docs, chore | derived from the commit prefix AGENTS.md requires, or from a finding origin | in commit text only |
| renamed from, split from, merged into | element → element | git for files; operations for areas and capabilities; refactoring detection for symbols | no |

The relation names can be taken from existing vocabularies rather than invented. OSLC RM gives `satisfies`, `implementedBy`, `validatedBy`, `trackedBy` and `affectedBy` ([OSLC RM 2.1 vocabulary](https://docs.oasis-open-projects.org/oslc-op/rm/v2.1/os/requirements-management-vocab.html)). SPDX 3 has 59 relationship types, including `hasRequirement`, `hasSpecification`, `hasEvidence` and `hasTest` ([SPDX 3.0.1 RelationshipType](https://spdx.github.io/spdx-spec/v3.0.1/model/Core/Vocabularies/RelationshipType/)). PROV-O fits the work records directly: a run is an Activity, a role is an Agent acting on behalf of the owner, and a merge generates a revision of each file it touched ([PROV-O](https://www.w3.org/TR/prov-o/)).

### Declared, proposed, derived

The rule that falls out of the survey is to **keep the declared part small and named, and derive everything observable**. People declare four things: capability names and their one-line meaning, area names and their path patterns, a goal's statement and its done condition, and which commitments govern which capability. Agents propose: a goal for a new task, a capability for a goal, an allocation of a capability to areas, an area rename or split when co-change shows the declared map no longer fits, and descriptions. Foreman derives from its own records: which areas, files and later symbols each merge changed, the history of every element, ownership by role and reviewer, defects per element, rollups from task to goal to capability, co-change coupling, and the kind of work.

The derived facts are the ones that decay when people declare them, as Backstage's ownership and dependency fields show. This is also where Foreman has its strongest evidence advantage. Mined links between commits and their reasons are incomplete and biased ([Bird et al., ESEC/FSE 2009](https://www.cs.ucdavis.edu/~filkov/papers/biasbusters.pdf)). Only about half the commits SZZ labels as bug-fixing really are ([EMSE 2021](https://link.springer.com/article/10.1007/s10664-021-10092-4)), and the best 2025 LLM-assisted linker reaches about 75% precision and 51% recall ([EasyLink, arXiv 2507.09199](https://arxiv.org/html/2507.09199v2)). Foreman records task → merge → files at the moment of change, so the link is right by construction for every change it makes. Each fact on an element page should still show which of the three it is, following the provenance labels of the Economakis essay. A proposed allocation must not look like a derived one.

### History and identity across renames and splits

None of the architecture models keeps history. C4, Backstage, arc42 and ArchiMate leave it to git on their source files, or model planned states rather than observed ones. History lives in the provenance and archive models: PROV, and Software Heritage, whose Merkle DAG of immutable snapshots had about 53.5 billion nodes in its October 2025 export ([SWH graph dataset](https://docs.softwareheritage.org/devel/swh-export/graph/dataset.html)). The transferable idea (inference) is that merges are immutable snapshots and elements are named, mutable views over them. **An element's history is the list of merges that touched its files**, each with its task, sprint, review verdict and findings. It is not a separate log anyone writes.

Identity needs stable identifiers that do not depend on a name or a path. OSLC AM defines its model element as one that keeps its identity through refactoring ([OSLC AM 3.0](https://docs.oasis-open-projects.org/oslc-op/am/v3.0/architecture-management-spec.html)), and Assay gives every record "a stable identifier that does not depend on any document". With stable identifiers in place, four cases need distinct handling.

A **rename** of an area or capability is a new revision of its name field. A **change of an area's patterns** is a new revision with the merge it takes effect from. An area **split** or **merge** is an operation, not a deletion. Here Assay's rule for claims transfers directly. On a merge, the absorbed identifier keeps resolving to the survivor. On a split, each dependent is assigned to one successor, and "a binding that cannot be assigned mechanically opens a finding" (Assay specification, Merge and split). For Foreman, the dependents are capability allocations and governing commitments.

**Files** follow git. `git log --follow` detects renames only for a single file, above a 50% similarity threshold by default, and `git log -L` does not follow a function into another file ([git-log docs](https://git-scm.com/docs/git-log)). Running rename detection once per recorded merge, between the commit before and the merge commit, gives file lineage incrementally. The per-merge file list bounds the cost.

**Symbols** are the hard case. For Java, refactoring-aware trackers reach precision and recall in the high 90s on curated oracles. The reported numbers have been revised as oracles were corrected ([HistoryFinder, arXiv 2507.14716](https://arxiv.org/html/2507.14716v1); [block tracking, arXiv 2409.16185](https://arxiv.org/abs/2409.16185v1)). No published accuracy figure was found for Python or TypeScript. Symbol lineage in Foreman's stacks (Python, JavaScript) should therefore be proposal-grade. Match symbols by name and path, then by body similarity, then by an LLM adjudicator for what remains ambiguous. Record the result as lineage edges (`renamed_from`, `moved_from`, `extracted_from`), because a split makes one element derived from several and a single stable ID cannot express that.

Reading old history against today's map needs one more step (inference). Map an old merge's paths forward through file lineage to their current paths, then apply the current area patterns. The area page then shows every merge that shaped today's area, including those from before a directory move. "The map as it stood at sprint N" is the other reading, and finished sprints are already tagged (ADR-0036). Both readings come from the same records.

## Goals close, areas and capabilities stay, labels route

### Trackers mix two kinds of grouping, and that is where epics fail

Every tracker has two kinds of grouping that teams conflate. **Time-bound outcome containers** should finish: Linear projects, which Linear wants to "have a clear start and end" ([Linear projects](https://linear.app/docs/projects)), Shape Up bets and scopes ([Shape Up ch. 12](https://basecamp.com/shapeup/3.3-chapter-12)), Jira epics and versions, and GitHub milestones. **Permanent classification axes** never close: Jira components, labels, teams and issue types. The best-documented failure is the "forever epic" used as a permanent bucket for QA or support, which clutters roadmaps ([Atlassian Community: Forever epics](https://community.atlassian.com/t5/Jira-discussions/Forever-Epics-Any-Alternatives/m-p/1689734)). Its twin is the "junk-drawer" epic that grows until nobody can judge its progress. The proposed fix is to define each epic by an outcome ([Heard, Medium](https://medium.com/@jheard_79734/youre-probably-doing-epics-wrong-7460f8909f5)). Closed epics also linger in Jira's picker, and a request to hide them was closed ([Atlassian Community](https://community.atlassian.com/forums/Jira-questions/Filter-Epic-List-Do-not-show-Closed-Epics/qaa-p/3199976)). Labels sprawl ("bugs" vs "Bugs", "frontend" vs "front-end") until a market of cleanup apps appears ([Atlassian Community](https://community.atlassian.com/forums/App-Central-articles/The-Hidden-Chaos-in-Jira-When-frontend-front-end-Front-end/ba-p/3143655)). All of this evidence comes from practitioners and vendors; no quantitative decay study was found.

The owner's instinct that Jira epics are the wrong abstraction is borne out. The epic collapses into one field a question that has at least three parts: what outcome this work is for, which part of the system it changes, and which lasting capability it serves.

### Claude's three-way proposal, judged against the evidence

The **goal** (a statement, resting on a document, that closes) matches the outcome container that works in Linear and Shape Up. Two refinements come from the failures above. First, a goal's done condition should be written when it is opened, so that it can close on evidence rather than on fatigue. Second, a task should belong to **at most one goal**, as a Linear issue belongs to one project. That keeps rollups exact, while the permanent axes stay many-to-many. Foreman should also flag a goal that has gone N sprints without a merge, and hide closed goals from pickers.

The **area computed from touched paths** is right on one condition: the area is declared as path patterns and only its membership is computed. Automatic clustering of a dependency graph into components is unreliable. In the reference comparison, even the best technique "has surprisingly low accuracy" against expert ground truths ([Garcia et al., ASE 2013](https://researchr.org/publication/GarciaIM13)). The working practice is code-maat's `regex => component` mapping file, which runs hotspot and coupling analyses at subsystem level ([code-maat](https://github.com/adamtornhill/code-maat)). Foreman's path groups already have this form. Co-change across merges should *propose* revisions to the map, not define it.

**Free labels** are the weak part if "free" means anyone can coin one. Foreman's labels are already a declared vocabulary: a project names each label with a one-line meaning (ADR-0041 §1). This is the guard Jira lacks, and it should stay. A check in Foreman's database for this report found that none of its 164 tasks carries a label. Labels so far are a routing mechanism and nothing more. They should stay one (routing facts such as `label:needs-docs`, and kinds of work that cannot be derived), and never become the feature axis.

What the proposal misses is the **capability**, the permanent "what for". A goal answers "what are we trying to finish now". An area answers "where in the code". Neither answers the owner's "which functions they fulfil", and neither survives as a lasting feature once the goal closes. Without capabilities, closed goals pile up into exactly the flat list the owner wants to avoid. With them, a closed goal collapses into the history of the capability it advanced. This is the separation of function from component, joined by allocation, that systems engineering and capability maps rely on.

### The resulting axes

| Axis | Answers | Lifetime | Per task | Set by | Guard against decay |
|---|---|---|---|---|---|
| Sprint | When | Fixed period | exactly 1 | Foreman | existing |
| Goal | Which outcome | Closes | 0 or 1 | person at filing; agent proposes | done condition; stale-goal flag; closed goals hidden |
| Capability | What for | Permanent, few | via goal, or declared directly | person; agent proposes | capability with no merge in N sprints shown; no capability without a meaning line |
| Area | Where | Permanent | derived, 1 or more | patterns declared by person | count of unmapped files; co-change against the declared map |
| Kind of work | What sort | n/a | derived, 1 | commit prefix or finding origin | derived, so it cannot drift |
| Label | Routing and exceptions | Permanent vocabulary | 0 or more | person, from the declared list | the declared list itself |

This answers "what is above the sprint" without a hierarchy of epics. A project of thousands of tasks reads as about ten to forty capabilities (inference: capability maps are kept short and stable). Each capability lists its goals, open first and closed folded, and each goal lists its tasks. Separately, an area tree lists merges. Sprints remain a time slice and no longer serve as the main way into the past.

### Maintenance needs no epic

Maintenance is where epics turn into forever epics. Areas remove the need for a maintenance bucket, because every merged task is placed in areas by its touched files whether or not anyone classified it. A dependency bump, a flaky-test fix or a defect fix from a finding belongs to no goal, and its kind of work comes from its `fix:` or `chore:` prefix or from the finding it closes. It still shows up in the history of the areas it touched. Linear's suggestions for ongoing work were a project without a target date, smaller time-boxed projects, or a "Maintenance" status ([Linear projects](https://linear.app/docs/projects)). Practitioners suggest quarterly epics closed on purpose ([Atlassian Community](https://community.atlassian.com/forums/Jira-Cloud-Admins-discussions/Best-practices-for-grouping-support-requests-in-Jira/td-p/2914513)). Foreman can do better with its own records.

Shape Up's "chowder" list holds loose tasks, and "if it gets longer than three to five items, something is fishy and there's probably a scope to be drawn" ([Shape Up ch. 12](https://basecamp.com/shapeup/3.3-chapter-12)). Foreman can apply that alarm mechanically (inference). When tasks without a goal that touched the same area pass a threshold within a window, the manager proposes a goal for them, such as "Stabilise the merge step". A person accepts or dismisses it. Ungoaled work stays legitimate, and a pattern in it gets surfaced.

## Assay meets this ontology at the binding, and nowhere else

### Precise correspondences

Assay's strata run source → rendition → assertion → claim → assessment → commitment → artifact. Its relation table says a commitment *rests on* an assessment and an artifact *depends on* a commitment, assessment or artifact through a declared binding. A binding records its target by identifier, period and conditions of use, a role (value, rule, assumption or background), the artifact revision from the change log, and "the working snapshot: the assessment and commitment versions the author was given" (Assay, *Evidence base specification*, Strata and relations; Bindings, propagation and findings). Against that, the software ontology maps as follows.

| Foreman | Assay | Fit |
|---|---|---|
| The owner's words in `docs/directions/` | Source and assertion | Close: a direction is already "who said what, exactly" |
| ADR (decision), spec section (requirement), working assumption | Commitment | Close: "decisions, requirements, design choices, working assumptions" |
| Capability | No class: a named group of commitments, held in Foreman | Foreman keeps the list. A capability may cite Assay commitment ids, and its defining spec section is what Assay's Publish drafts |
| Goal | No class: it is work | Foreman only |
| Area | No class: a navigation grouping over artifacts | Foreman only |
| File or symbol at a merge commit | Artifact revision | Close: "code unit … its revisions; its bindings". Assay wants a binding "next to the constant, rule or function", so symbol or file, not area |
| Task "rests on" (path, heading, commit) | Binding target plus working snapshot | Partial: the commit is the snapshot. There is no stable target id (a heading can be renamed) and no role |
| "Document changed" notice (ADR-0041, FOR-94) | Propagation finding | Partial: it fires per changed file for unfinished tasks, whatever the role and whatever changed in the file |
| Finding (a defect, ADR-0045) | Not Assay's finding. Closest: an agent's assertion about an artifact, or a failed check run | Same word, different meaning |
| Escape log's `missing_check`, test runs | Check, check run | Close: direction says test runs become check runs where a check is registered |
| Element page as of a sprint tag | View read as of a past date | Same idea; Foreman's version is computed from merges |
| Area kinds and starter capability lists | Project vocabulary and starter lists | Same pattern: start empty, register as needed, carry names (never content) to the next project of the same kind |

The four correspondences the brief asks for are therefore exact in some places and approximate in others. **Commitments ↔ features and functions** holds for requirements and decisions. A capability, though, is a grouping above commitments that Assay deliberately lacks, because Assay's views are queries and not curated groups. **Artifacts ↔ elements** holds for files and symbols at a commit, not for areas. **Bindings ↔ trace links** holds, and Foreman's rests-on is a binding missing two fields. **Findings ↔ suspect links** holds for Assay's findings and Foreman's notice, but not for Foreman's own findings, which are defects. The trace-tool literature uses the same mechanism under another name. IBM DOORS Next marks a link suspect when either end changes ([IBM link validity](https://www.ibm.com/docs/SSYMRC_7.2/com.ibm.jazz.vvc.doc/topics/c_linkval.html)), and Doorstop stores the parent's fingerprint on each link ([Doorstop item reference](https://doorstop.readthedocs.io/en/latest/reference/item.html)). Assay adds what no standard specifies: **propagation through every level of dependency, gated by the binding's role**. A change to a "background" binding is a note, while a change to a "value", "rule" or "assumption" binding is a finding.

### What belongs where

**Foreman keeps** the structure of the repository and the work: areas, files, symbols and their lineage; capabilities as a navigation list; goals, tasks, merges and defects; and everything derived from merges. None of this is evidence about a client's world, so none of it is Assay's. Assay's Entity class is "a thing in the client's world that claims describe", which a code area is not. **Assay keeps** the grounds: what was said, what is held, what was decided and why, the bindings registry and propagation. For a project with an Assay base, Foreman's capability record carries commitment ids instead of re-stating requirements. Its rests-on entries become real bindings at merge (artifact = file or symbol, revision = merge commit, snapshot = the briefing's snapshot id). Assay's propagation findings arrive through Foreman's intake as requests that never start on their own. This is the flow `docs/directions/assay-and-foreman.md` already fixes, and nothing in it requires Assay to know what an area or a goal is. That honours the owner's rule that Assay is never bent to Foreman. The owner's guess that the ontology is "tangential to Assay" is accurate: the two touch along the commitment-to-artifact edge (stratum 5 to 6) and nowhere else.

Three Assay rules should be copied into Foreman as ideas rather than as a dependency. First, **nothing is overwritten**: area and capability definitions are revisioned and append-only, so an element page can be read as of any sprint. Second, **renames, splits and merges are operations**, with unassignable dependents opening a review item. Third, **no digests**: an LLM-written summary of an area is a reading aid that no task, goal or binding may cite as its basis. This matches the strongest complaint about generated wikis, that their prose is not checked against the code (below).

Two naming collisions need a decision before code lands. "Rests on" in Assay joins a commitment to an assessment, while in Foreman it joins a task to a document. "Finding" in Assay is anything a person must look at, while in Foreman it is a defect. Inference: Foreman should call its suspect links something other than findings, such as "stale reference", and keep ADR-0045's meaning intact.

## Show entity pages and ranked lists, not maps

### What survived in practice and what did not

The products that lasted attach structure to a loop people already run. Standalone interactive maps did not. CodeSee was folded into GitKraken in 2024 ([GitKraken press release](https://gitkraken.com/press/gitkraken-acquires-codesee-launches-devex-platform)), and Sourcetrail was discontinued in 2021 and survives as a fork kept "at least buildable" ([Wikipedia: Sourcetrail](https://en.wikipedia.org/wiki/Sourcetrail); [petermost/Sourcetrail](https://github.com/petermost/Sourcetrail)). AI wikis have momentum but a trust problem. Google Code Wiki regenerates documentation after every change, and reviewers called the output an "educated guess… full of LLM-isms". One developer complained that "next day it's completely different" ([The Register](https://www.theregister.com/2025/11/17/google_previews_code_wiki/)). OpenWrt maintainers warned that users filed bugs based on DeepWiki text ([OpenWrt forum](https://forum.openwrt.org/t/important-consideration-deepwiki-ai-generated-docs-may-contain-inaccuracies/249471)). The best published rubric score for generated repository documentation is about 69% ([CodeWiki, arXiv 2510.24428](https://arxiv.org/html/2510.24428v5)).

Code cities have the field's best-known positive experiment: 24% more correct and 12% faster than Eclipse plus spreadsheets, with 41 participants ([Wettel et al., ICSE 2011](https://wettel.github.io/codecity-experiment.html)). They never reached practice, and 62% of proposed software visualizations carry no evaluation at all ([Merino et al., JSS 2018](https://scg.unibe.ch/research/softvis-eval)). For graphs above about twenty nodes, matrices beat node-link diagrams on most tasks except path finding ([Ghoniem et al., InfoVis 2004](https://ieeexplore.ieee.org/document/1382886)). Later results are mixed and favour node-link for following paths ([Okoe et al., arXiv 1709.00293](https://arxiv.org/pdf/1709.00293.pdf)). Backstage itself shows only directly related entities on the entity page and puts the full graph behind a separate page with a depth filter ([Backstage: viewing entity relationships](https://backstage.io/docs/getting-started/viewing-entity-relationships)).

How people find their way matters as much as what is drawn. In Ko et al.'s study, developers spent about 35% of their time on the mechanics of navigation ([Ko et al. 2006](https://faculty.washington.edu/ajko/papers/Ko2006SeekRelateCollect.pdf)). They follow "scent", meaning names and links that look relevant to the current goal, and their goals shift often enough that low-momentum, short-hop recommendations beat long tours ([Piorkowski et al. 2012](https://digitalcommons.memphis.edu/facpubs/3125)). These studies concern programmers in IDEs. No study of people who supervise agent-built software was found, so carrying them over to Foreman is inference.

### What to copy, judged for a restrained supervision dashboard

The test for every element of the page is a supervision question it answers. Each pattern below is tied to one.

| Supervision question | View | Taken from |
|---|---|---|
| What is this part, and what touches it? | **Entity page** per area, capability and goal: header facts, typed relation lists in both directions, open findings, stale references | Backstage entity page; Port's rule results as related entities ([Port](https://docs.port.io/scorecards/scorecards-as-blueprints)) |
| What shaped this part, and why? | **History as merges**: newest first, each with task key, sprint, verdict and findings, filterable by goal | Blame lifted to merge level (inference from Sourcegraph's file history, [docs](https://sourcegraph.com/docs/code-navigation/features)) |
| Where is risk concentrated? | **Ranked list**: areas by merges × findings × failed reviews, with inline bars | CodeScene hotspots ([docs](https://codescene.io/docs/guides/technical/hotspots.html)); polymetric marks ([Lanza & Ducasse 2003](https://scg.unibe.ch/archive/papers/Lanz03dTSEPolymetricSCG.pdf)) |
| Which parts move together, and did this merge forget one? | **Co-change list**, and an area × area matrix on desktop, excluding very large merges | CodeScene temporal coupling, which "predicts omissions" ([docs](https://docs.enterprise.codescene.io/versions/3.1.0/guides/technical/temporal-coupling.html)); DSM ([Sangal et al. 2005](https://groups.csail.mit.edu/sdg/pubs/2005/oopsla05-dsm.pdf)) |
| Which parts does each capability span? | **Capability × area matrix** | DSM idea applied to allocation |
| What is being built for each capability, next to what exists? | **Story-map arrangement**: capabilities across, goals beneath, done and in progress in one cell | Patton's story map ([Atlassian](https://www.atlassian.com/agile/product-management/story-mapping)) |
| How is this long-lived thing going? | **Short dated notes** per capability or goal, written by the manager agent | Linear project updates ([docs](https://linear.app/docs/project-updates)) |
| Same tree, different concern | **Lenses** over one area tree: recent change, open findings, in-progress work, stale references | IcePanel overlays ([dev.to](https://dev.to/icepanel/less-maintenance-of-software-diagrams-with-overlays-1kbb)) |
| Find X | **Search across element, capability, goal, task and finding, with type facets**, plus a "recently changed" list | Foraging evidence above |

A depth-1 neighbourhood graph belongs only on demand, from an entity page, for path questions. Generated descriptions of an area are worth having only in Swimm's shape: coupled to the code, flagged when what they reference changes ([Swimm docs](https://docs.swimm.io/)). Each description should be stamped with the commit it described, regenerated only when a merge touches that area, kept with its history, and cite the merges and tasks it rests on.

Foreman should avoid a whole-system force-directed graph as a main view, 3D cities, animated history (Gource) and survival cohort charts as navigation, a standalone "codebase map" page detached from the supervision loop, wholesale-regenerated wiki prose, and hand-maintained diagrams. Each of these is a failure or a gimmick in the record above.

### Where it sits in the four levels

Inference, to be settled in the design pass the views direction requires. Area, capability and goal pages are **project-level** pages like the backlog, not a fifth level. The left bar gets a project-level entry, "Map" or "Parts", which holds the views direction's open item "a view of the code". Its submenu holds capabilities and areas. Three existing pages gain short hops. The task page shows its goal, capability, areas touched and stale references. The sprint page can group its tasks by goal. The project page can show open goals and the top of the ranked list. Lists and entity pages work on a phone. Matrices do not, so they should be desktop-only or replaced by the ranked co-change list on narrow screens.

## Start with SQL over records Foreman already keeps

The stages run from cheapest and most certain to most expensive and least certain. Each stage is useful on its own, and each later one is optional until an earlier one shows a gap.

| Stage | Input | Gives | Certainty | Cost |
|---|---|---|---|---|
| 0. SQL over records | `task_merges`, `engine.merge` payloads, `findings.path` and escape log, `tasks.rests_on_json`, project path groups | file and path-group history; hotspot frequency; task-level co-change; defects per file and group; reverse index of what rests on each document; last task to touch each file; kind of work | exact for what was recorded | a few queries |
| 0b. git once per merge | each merge's commit and the commit before it | complete file lists past the 200-file cap; lists for older merges; file rename lineage | exact, except rename similarity is a threshold heuristic | one diff per merge |
| 1. Declared records | new tables: capability, goal, area (or promoted path groups), with revisions; task → goal | grouping, rollups, chowder alarm, stale-goal flag, unmapped-file count | as good as people keep them, with checks as guards | a schema slice and forms |
| 2. tree-sitter per merge commit | changed files before and after each merge | symbol inventory; symbols each task changed; imports; doc → symbol references; complexity proxy for hotspots; test → area links | definitions exact, references matched by name only | seconds per merge |
| 3. SCIP indexer per language | a build per merge commit | precise references, calls, inheritance | compiler-exact when the build is captured | build time per merge |
| 4. LLM proposals | records from stages 0–2 | area and capability names and descriptions; allocations; goals proposed from co-change; triage of stale references | proposals only; generated docs score about 65–69% on rubrics, doc-to-code trace recovery about 80% F1 | tokens per changed element |
| 5. Assay | Assay S4 API | bindings out at merge; briefing in; propagation findings to intake | as Assay | adapter on Foreman's side |

**Stage 0 is mostly available today.** In Foreman's own project the database holds 164 tasks, 21 sprints and 111 merges recorded since 2026-09-04. Of those merges, 82 carry a commit and 75 list the files they changed, covering **688 distinct paths** with a median of 16 files per merge and a maximum of 403. Thirty-six tasks rest on documents. The Assay project's 17 merges carry commits but no file lists. These counts were read from the live database for this report.

The file lists live in the `engine.merge` payload and are capped at 200 files per merge, with `files_total` recording the true count (`foreman/engine/repo_facts.py`). Big merges and older ones therefore need stage 0b: a diff between the recorded commit before and the merge commit, or the merge commit's first parent where the commit before was not recorded (inference: this holds when merges are true merge commits).

The data already shows why stage 0 needs exclusion rules. `docs/MANUAL.md` was touched by 43 of the 75 merges and `docs/ARCHITECTURE.md` by 33. Before ADR-0040, shared files were worse: of the last 300 merges counted on 2026-11-24, `CHANGELOG.md` was touched by 216 and `docs/STATUS.md` by 130 (`docs/directions/how-a-repository-is-organised.md`). Co-change and hotspot queries must drop generated files and very large changesets, as code-maat does with its default maximum changeset of 30 modules and minimum of 5 shared revisions ([code-maat README](https://github.com/adamtornhill/code-maat)). With 75 merges, few file pairs will pass those thresholds yet. Coupling becomes meaningful at area level well before file level.

Two stage-0 capabilities already exist and should be reused rather than rebuilt. The first is `foreman task list --rests-on PATH[#HEADING]`, the reverse index. The second is the FOR-94 "document changed" notice, which is a working suspect-link mechanism for unfinished tasks (ADR-0041 amendments).

**Stage 1 is the only stage that needs people**, and it is where the proposal's goal and the missing capability land. The cheapest certain step is to promote path groups to areas, or to give areas their own table with path patterns in the same validated form, then backfill area history from stage 0. Capability and goal tables follow, with a task → goal link set at filing. The checks that keep stage 1 honest are themselves stage-0 queries: files in no area, capabilities with no merge in N sprints, goals open with no merge in N sprints, and ungoaled tasks in one area past the chowder threshold. Port shows that relation-completeness rules such as "every service has a domain" can live as scorecard checks ([Port scorecard use cases](https://docs.port.io/scorecards/examples/scorecard-use-cases)).

**Stage 2 is the right parser layer**, because tree-sitter tags need no build and are incremental, at the price of matching references by name only ([tree-sitter code navigation](https://tree-sitter.github.io/tree-sitter/4-code-navigation.html)). Running it only at recorded merge commits gives a symbol-level diff per task, which is more meaningful and cheaper than indexing every commit. The same output feeds the owner's separate "code map for agents" direction, an Aider-style repo map ranked by references ([Aider repo map](https://aider.chat/docs/repomap.html)). That direction asks to measure reads before the first edit and tokens per step first, and the same measurement should gate stage 3.

**Stage 3** is worth adding only if name-matched references prove too noisy. SCIP indexers are the live option ([SCIP](https://github.com/sourcegraph/scip)). GitHub's stack graphs were archived on 2025-09-09 and must not be depended on ([github/stack-graphs](https://github.com/github/stack-graphs)). Glean suits only a central, multi-repository deployment ([Glean derived predicates](https://glean.software/docs/derived/)).

**Stage 4 has LLMs propose and never decide.** Documentation-to-code trace recovery reaches F1 of about 79–80% on two projects ([arXiv 2506.16440](https://arxiv.org/abs/2506.16440v1)). FeatX extracts epic-feature trees with code maps but is a 4-page prototype that states no limitations ([arXiv 2606.31206](https://arxiv.org/abs/2606.31206)). Accuracy at that level fits a proposal a person accepts, and Foreman's recorded links make every proposal auditable.

## Risks and open questions for the owner

### Risks

The largest risk is **decay of the declared layer**. Capabilities, area patterns and allocations are exactly the kind of hand-kept facts that rot in Backstage, and link maintenance is the main cost of traceability in the research ([Tian et al., arXiv 2108.02133](https://arxiv.org/pdf/2108.02133)). Practitioners report a lack of clear ROI ([Ruiz et al., RE 2023](https://link.springer.com/10.1007/s00766-023-00408-9)). The guards are to keep the declared layer to names, meanings and patterns, to derive everything else, and to make every gap a visible count. The decay evidence itself is mostly anecdotal or comes from vendors, so the size of this risk is not measured.

**Suspect floods** are the second risk. A content-hash trigger (Doorstop, DOORS) fires on typo edits, while a declared revision (OpenFastTrace's `type~name~revision`) is quiet but needs discipline ([OFT system requirements](https://github.com/itsallcode/openfasttrace/blob/main/doc/spec/system_requirements.md)). Foreman's notice today fires on any change to a file a task rests on, even when the named heading did not change. Comparing the heading's text, and later honouring a binding role, would cut the noise (inference).

**Distorted derivations** come from generated and shared files, oversized merges and a short history. The first two are fixed by exclusion rules; the third only by time. **Wrong proposals** are documented for every LLM wiki surveyed, and the "no digests" rule plus acceptance by a person contain them. Agent-written code weakens **ownership signals**: "who last changed this" names a role, so the useful version is "which reviews and which people covered this area". **Dashboard sprawl** is a real risk given the owner's recorded preference for dense, restrained pages and the note that new page elements need a design pass. The map should start as entity pages and one ranked list, not as the full set in the table above.

### Open questions for the owner

The owner needs to settle several points before a design pass.

**Words.** Should the permanent "what for" be called capability, function or feature in the interface? This report uses "capability" because "feature" means a temporary container in Azure DevOps and an epic child in most trackers.

**Goals.** Must every task have a goal, or is ungoaled work, placed by area and surfaced by the chowder alarm, acceptable as this report recommends? Should a goal always rest on a document, or may a maintenance goal stand on its statement alone?

**Authority.** Who may create and rename capabilities and areas: the owner only, the project's manager agent under a policy, or any agent whose proposal a person accepts?

**Areas.** Should path groups be promoted to areas, or kept as routing facts beside a separate area table? Should `foreman init`'s multi-stack layout (FOR-147) seed starter areas per kind of project, as Assay seeds entity types from starter lists?

**Holistic qualities.** Should a quality such as backend layering or auditability be a capability of kind `quality`, or only a commitment with checks?

**Depth and timing.** Is symbol-level history needed for supervision, or are area and file enough? This report expects area and file to suffice until the code-map measurements say otherwise. When should Foreman's own project run as an Assay base, so that its ADRs and directions become commitments and its rests-on entries become bindings? Assay's pilot is the precondition already recorded. Can goals span projects once the central server and machine pool exist?

## Conclusion

The question "what is above the sprint" has no single answer, which is why the epic fails: it forces three axes into one field. Separated, two of the three cost Foreman almost nothing. The area axis follows from records it already keeps, and kind of work from the commit prefixes it already requires. Only the goal and capability axes need people, and they need only names, meanings and done conditions. The ontology work therefore shrinks to a small declared vocabulary plus queries over merges, which is the shape the surveyed systems that stay accurate share.

The finding that matters most for the product is where the value sits. Architecture models know structure but not history. Mining tools know history but not intent. Wikis know prose but not truth. Foreman alone records intent, change and verdict together at the moment of each merge, and Assay alone records why a commitment holds and propagates its changes. Joined at the binding, the two would let a supervisor open any part of a project and see what it does, what shaped it, what it rests on and whether that still holds. No product surveyed answers all four questions. Foreman's dashboard should answer them only in plain entity pages and ranked lists, never a map nobody opens twice.

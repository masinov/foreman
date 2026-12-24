# Releases and deployment through CI/CD: a proposal

- **Status: a proposal, not decided.** Nothing here is built, and nothing is
  until the owner has answered the questions in section 11. An ADR follows the
  answers.
- Date: 2026-12-24. Claude's (FOR-376), for the owner to correct.
- The owner's directions:
  `docs/directions/releases-and-deployment-through-ci-cd.md` (2026-11-18) and
  `docs/directions/workflows-above-the-task.md`.
- It rests on ADR-0017 (what only the server's operator may set), ADR-0026 (a
  branch is current before it is merged), ADR-0036 (a finished sprint is
  tagged), ADR-0047 (only the server talks to the forge), ADR-0050 (people),
  ADR-0051 decision 9 (resources) and ADR-0053 (workflows on record).
- GitHub's and GitLab's documentation was read on 2026-12-24. No call was made
  to either API, so the build tasks must confirm what is said about them.

## 1. In short

Foreman decides that a version is released, and a person approves it. Foreman
tags the commit, starts the project's own pipeline on that tag, follows it, and
records what came out and where it went. It builds and deploys nothing itself.
When the pipeline fails to build, the failure becomes a fix task in the sprint.
When a deployment fails, a person decides what happens next.

The same connection to GitHub or GitLab reads the CI checks on a task's branch.
That part only reads results, so it is proposed first.

Some words used below:

| Word | Meaning here |
|---|---|
| **The forge** | GitHub or GitLab: where the repository is hosted and its CI runs |
| **Pipeline** | One run of CI: a workflow run on GitHub Actions, a pipeline on GitLab CI |
| **Target** | A place a version is deployed to: staging, production, a model registry |

## 2. What the direction says, and what this adds

| The direction (2026-11-18) | Here |
|---|---|
| Foreman does not build or deploy | Kept. Every build and deployment is a job of the project's own CI |
| It decides when a version is cut, under a policy gate such as merge approval | Section 4 |
| It starts the pipeline and follows it | Section 5 |
| It shows stages, artifacts and environments on the sprint | Sections 5 and 7: the sprint's tab "Checks and releases" |
| It reacts to a failure | Section 6 |
| The same connector reads CI checks on a task's branch | Section 8 |
| A release can be code, an image or a trained model; Foreman records where it came from | Section 3 |

**What this adds, which the direction does not say:**

- how a version gets its number, and that a number is never used twice;
- that approving a version and approving its deployment to a target are two
  decisions;
- that a failed build becomes a task by itself, and a failed deployment waits
  for a person;
- that a target is a resource, held by one deployment at a time;
- a small file the pipeline may write to say what it made;
- one more word for who established a fact: "CI said so";
- that a task's branch is pushed for its checks only after its review, and
  under a name of its own.

## 3. What a release is

**A release is one version of one project: a name, one commit, and the record of
what it holds and where it went.** It is a record in Foreman's database that is
kept for good, like the ledger of moves and facts.

| It records | Example | Where it comes from |
|---|---|---|
| Its version | `v1.4.0` | Proposed by Foreman, confirmed by who approves |
| Its commit, and the tag that marks it | `9f31c02` | Foreman |
| What is in it | the tasks merged since the last release, by key and title | Foreman's merge records |
| What it rests on | the tests that passed on that commit | the ledger |
| Who approved it, and when | Ana, 14:02 | the gate's decision |
| What was made | an image and its digest | the pipeline's word |
| Where it went | staging, 14:20, succeeded | the pipeline's word |

**It is not a sprint's checkpoint.** A finished sprint is still tagged
`checkpoint-...` (ADR-0036). That tag says "the sprint ended here". A release
tag says "this is a version somebody may run". A sprint can end with no release.

**Code, an image or a trained model** are the same record with different things
made. A commit is enough to say where code came from, but not a model: the
record then also needs the data it was trained on, the training job and the
evaluation result. The ledger's facts can already be about an artefact, a
dataset and a job as well as a commit (ADR-0053 decision 3), so this needs no
new idea.

**How Foreman learns what was made.** GitHub lists a run's artifacts, with a
digest where it has one ([GitHub, artifacts](https://docs.github.com/en/rest/actions/artifacts)).
GitLab lists the files in a job's artifacts
([GitLab, job artifacts](https://docs.gitlab.com/api/job_artifacts/)). Neither
list says that an image was pushed to a registry, or which data trained a
model. So the pipeline may write one small file, `foreman-release.json`, and
keep it as an artifact:

```json
{"made": [
  {"kind": "image", "name": "shop-api", "where": "registry.example/shop-api",
   "digest": "sha256:..."},
  {"kind": "model", "name": "demand", "where": "models.example/demand/14",
   "digest": "sha256:...", "dataset": "sales-2026-12-01", "job": "train-881"}
]}
```

Without the file the release still works. Its page then lists the artifacts
the forge names, and says that nothing else was stated.

## 4. When a version is cut, and who approves it

**When: at the end of a sprint whose workflow says so.** After the tasks and
the check on the default branch, the workflow asks whether to release. This is
the order the owner described: checks on the integrated `main`, a release gate,
the release pipeline, its observation. A new shipped sprint workflow,
`sprint_released`, has these steps. The two that exist today are unchanged, so
a project that chooses nothing sees no difference.

| Step | What it does | Where it goes next |
|---|---|---|
| tasks | runs the sprint's tasks | check |
| check | the tests on the default branch | release?; on failure, fix |
| fix | makes a fix task from a failure, under a cap | tasks; at the cap, a person |
| **release?** | a person approves the version, or says "no release this time" | cut; or finish |
| **cut** | pushes the default branch, tags the commit and pushes the tag | build |
| **build** | starts the release pipeline and follows it | staging?; on failure, fix |
| **staging?** | the target's own approval | deploy; or finish |
| **deploy** | starts the target's pipeline and follows it | finish; on failure, a person |
| finish, close | as today | |

**The version is the commit that was checked.** The approval names that commit.
If the default branch has moved since, the sprint goes back to the check. The
sprint's changelog is committed when the sprint closes, so it lands *after* the
release's commit. The release does not depend on it: its notes come from the
same change files, through the record.

**The number.** Foreman proposes the next one from the last release: the middle
number goes up when a feature was merged, the last when only fixes were. The
person who approves can change it, and only a person raises the first number.
Foreman does not write the version into a file of the repository. The tag
carries it and the pipeline is given it. A project that keeps its version in a
file changes it in a task, like any other change.

**A number is used once.** A tag is never moved. If the build of `v1.4.0`
fails, that release is recorded as failed, and the fixed one is `v1.4.1`.

**Who approves.** An owner of the project or an administrator. A release
carries everybody's work, and today a member may approve only the merge of
their own task (ADR-0050). The setting `release_approval` is `human` by default;
`auto` lets Foreman approve, and the record then names the setting. An agent
never approves; the manager may propose a release, which a person confirms.

**Deploying later.** A person can deploy a release that exists to another
target at any time, with no sprint: `foreman release deploy v1.4.0 production`.
Going back to an earlier version is the same command with the earlier version.
A project has one active sprint, so a sprint that waits for a pipeline or an
approval holds the next one. For that reason `sprint_released` goes no further
than staging, and production is a later act of a person.

**Cutting by hand.** An owner can also cut a version with no sprint, from a
commit of the default branch whose tests passed (question 2).

## 5. How a pipeline is started and followed

**One way for both forges: Foreman pushes the tag, then asks the forge to run a
named pipeline on that tag.** The answer carries the pipeline's id, and Foreman
follows that id. It never has to guess which pipeline is its own.

### Starting

| | GitHub Actions | GitLab CI |
|---|---|---|
| The call | `POST /repos/{owner}/{repo}/actions/workflows/{file}/dispatches`, with the tag as `ref` and the inputs ([workflows](https://docs.github.com/en/rest/actions/workflows)) | `POST /projects/:id/pipeline`, with the tag as `ref` and the inputs ([pipelines](https://docs.gitlab.com/api/pipelines/)) |
| What the project prepares | A workflow with `on: workflow_dispatch`, whose file is on the default branch ([events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)) | Jobs with a rule for `$CI_PIPELINE_SOURCE == "api"` ([job rules](https://docs.gitlab.com/ci/jobs/job_rules/)), and the inputs declared in `spec:inputs` ([inputs](https://docs.gitlab.com/ci/inputs/)) |
| What comes back | The run's id and addresses. Before API version 2026-03-10 it answers an empty `204` unless asked for the details ([breaking changes](https://docs.github.com/en/rest/about-the-rest-api/breaking-changes)) | The pipeline, with its id and address |
| Limits | 25 inputs and 65,535 characters ([events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)) | Inputs in this call need GitLab 17.10, and are generally available from 18.1 ([pipelines](https://docs.gitlab.com/api/pipelines/)). An older server takes variables |
| The credential | A fine-grained token with "Actions: write" ([permissions](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens)) | A project access token; with the scope `api`; reading alone needs `read_api` ([scopes](https://docs.gitlab.com/security/tokens/access_token_scopes/)). On GitLab.com project tokens need Premium or Ultimate ([project access tokens](https://docs.gitlab.com/user/project/settings/project_access_tokens/)) |

Foreman sends the version, the commit, the target if there is one, and its own
id for this start.

- **Pushing the tag can start a pipeline too.** GitLab runs a pipeline for
  every new tag by default ([pipeline types](https://docs.gitlab.com/ci/pipelines/pipeline_types/)).
  On GitHub this happens where a workflow listens to pushed tags. The release
  jobs must therefore run only for the start Foreman asked for, or a version
  would be built twice. The guide will show the few lines needed.
- **GitLab's trigger token is not proposed.** It starts a pipeline
  ([triggers](https://docs.gitlab.com/ci/triggers/)), but following and
  cancelling need an API token anyway (ADR-0047 §4).
- **Never started twice.** Foreman writes down that it is about to start, then
  starts. If the server stops in between, it looks for a pipeline on that tag
  carrying its id: on GitHub in the run's name, which a workflow can build from
  its inputs ([`run-name`](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)).
  How to find it on GitLab was not settled here; task 9 settles it. If Foreman
  cannot tell, it asks a person. It does not start again, because a deployment
  done twice can do harm.

### Following

Foreman asks the forge for the pipeline's state at intervals, every 15 to 30
seconds. The sprint waits at its step without keeping a process busy, as it
does today for a resource, and a restarted server goes on from the recorded id.

| What Foreman reads | GitHub Actions | GitLab CI |
|---|---|---|
| The state | `GET .../actions/runs/{run_id}`: a `status` and, at the end, a `conclusion` ([runs](https://docs.github.com/en/rest/actions/workflow-runs)) | `GET /projects/:id/pipelines/:pipeline_id`: one `status` ([pipelines](https://docs.gitlab.com/api/pipelines/)) |
| The parts | `GET .../runs/{run_id}/jobs`: jobs and their steps ([jobs](https://docs.github.com/en/rest/actions/workflow-jobs)) | `GET .../pipelines/:pipeline_id/jobs`: jobs, each with its `stage` ([jobs](https://docs.gitlab.com/api/jobs/)) |
| A failed job's log | a link that lasts one minute ([jobs](https://docs.github.com/en/rest/actions/workflow-jobs)) | `GET .../jobs/:job_id/trace` ([jobs](https://docs.gitlab.com/api/jobs/)) |
| Where it was deployed | the deployments of the repository ([deployments](https://docs.github.com/en/rest/deployments/deployments)) | the deployments of the project ([deployments](https://docs.gitlab.com/api/deployments/)) |
| Cancelling | `POST .../runs/{run_id}/cancel` ([runs](https://docs.github.com/en/rest/actions/workflow-runs)) | `POST .../pipelines/:pipeline_id/cancel` ([pipelines](https://docs.gitlab.com/api/pipelines/)) |

GitHub has jobs but no stages. The sprint page shows GitLab's stages, and for
GitHub the jobs in their place.

Foreman turns both into five words:

| Foreman says | GitHub | GitLab |
|---|---|---|
| waiting to run | `queued`, `requested`, `pending` | `created`, `pending`, `preparing`, `scheduled`, `waiting_for_resource`, `waiting_for_callback` |
| running | `in_progress` | `running`, `canceling` |
| held at the forge (an approval, a timer, a manual job) | `waiting`; or ended `action_required` | `manual` |
| passed | `success` | `success` |
| did not pass, with the forge's own word | `failure`, `timed_out`, `cancelled`, `skipped`, `stale`, `neutral` | `failed`, `canceled`, `skipped` |

A word not in this table is never read as passed.

**Why asking and not being told.** GitHub advises webhooks over polling
([best practices](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)).
A webhook needs an address the forge can reach, and a company's Foreman server
may sit behind a firewall. A missed webhook also has to be found by asking. So
asking comes first and works everywhere, and webhooks can later make it
quicker. The cost is small: GitHub allows 5,000 requests an hour for a person's
token ([rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)),
and three requests every 30 seconds are 360 an hour.

**When it takes too long.** The step has a time limit. When it passes, Foreman
tells a person and does not cancel the pipeline: stopping half a deployment can
be worse than waiting. A person can cancel it from Foreman.

### Where the credential lives

The connection to the forge (its address, the repository, and a reference to
its token, such as `env:SHOP_FORGE_TOKEN`) is set at the server's terminal, as
`merge_push_remote` is (ADR-0017). The token stays on the server. No agent and
no worker sees it (ADR-0047 §6). Such tokens end: a GitLab project token lasts
365 days unless another date is set
([project access tokens](https://docs.gitlab.com/user/project/settings/project_access_tokens/)).
A refused token is reported as that, never as a failed pipeline.

## 6. How a failure comes back as work

The step that failed decides what happens, not a model's reading of the log.

| What happened | What Foreman does |
|---|---|
| **The release pipeline did not build** | Makes a fix task in the same sprint, under the workflow's cap, then the tasks, the check and a new version. It carries the failed jobs, the end of their logs, the commit, the pipeline's address, and the merges since the last release |
| **A deployment failed** | Stops and tells the owners. A person chooses: run the failed jobs again, make a fix task, deploy the earlier version, or go on without it |
| **The pipeline was cancelled, or ran out of time at the forge** | As a failed deployment: a person decides |
| **Foreman could not start it, or cannot read it** (no network, a refused token, the forge down) | Tries again for a while, then blocks the sprint with the reason. Nothing is recorded as failed, because nothing is known to have failed |

**Why a failed build and a failed deployment differ.** A build fails mostly for
something in the repository, which a task can fix. A deployment also fails for
a full disk, an expired key or a machine that is down, which no commit fixes,
and the target may be left half changed. That needs a person first.

The fix uses what exists: a step that creates tasks from a recorded failure
under a cap (`_builtin:create_tasks`, ADR-0053 decision 5), which today reads a
failed test or command. Foreman does not say which task caused the failure.
Whoever diagnoses it does, on a finding.

Running failed jobs again exists on both sides
([GitHub](https://docs.github.com/en/rest/actions/workflow-runs),
[GitLab](https://docs.gitlab.com/api/pipelines/)). Foreman does it only when a
person asks, and keeps the earlier attempt on record.

## 7. Deployment targets are resources

A target goes in the registry that already holds test environments and devices
(`docs/guide/resources.md`), which names a deployment target as one of its
cases. It keeps what every resource has, and gains three fields:

| | Example | |
|---|---|---|
| Name, and where it lives | `staging`, of the project or shared by the server | exists |
| Where it is | `https://staging.example` | exists |
| How many may use it at once | 1 | exists |
| Who made it, how to remove it | | exists |
| **The environment's name at the forge** | `staging` | new |
| **The pipeline that deploys to it** | `deploy.yml` | new |
| **Who approves a deployment** | `human` or `auto` | new |

- **One deployment at a time.** The deploy step holds the target while it runs,
  so two projects never deploy to a shared staging together, and a task's test
  that needs `staging` waits its turn. Whoever waits sees for what.
- **Its secrets stay at the forge.** Foreman records no deployment password
  and passes none on. The pipeline has them already.
- **What is there now.** The target's page says which version was deployed
  last, when, and by whose approval, read from Foreman's record. A deployment
  made outside Foreman is not in that record, and the page says so.
- **Who may change one.** A project's target: an owner of the project. A shared
  one: the server's operator. A resource an agent reported becomes a target
  only when an owner makes it one.

**Approval at the forge as well.** Both forges can hold a deployment for an
approval of their own, on some plans: on GitHub Free, Pro and Team, required
reviewers work only for public repositories
([environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)),
and GitLab's need Premium or Ultimate
([deployment approvals](https://docs.gitlab.com/ci/environments/deployment_approvals/)).
Foreman does not answer those. It shows "held at the forge" with the address. If its token could approve there, the second approval would mean
nothing.

What is worth setting at the forge is *what may be deployed*. GitHub can limit
an environment to chosen tags
([environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)),
and GitLab gives its protected variables only to protected branches and tags
([pipeline types](https://docs.gitlab.com/ci/pipelines/pipeline_types/)), so
release tags should be protected there. A task's branch then cannot reach a deployment secret, whatever its code says.

## 8. Reading CI checks on a task's branch

**Today CI never sees a task's branch.** Foreman pushes the default branch
after a merge, and a sprint's tag. It never pushes a task's branch. So there is
nothing to read until it does.

**The proposal: a new step, `_builtin:ci_checks`, after the review and before
the merge.** A project adds it to its workflow if it wants it. The step:

1. pushes the task's commit to the forge as `ci/<task key>`, for example
   `ci/SHOP-42`;
2. waits until the checks the project named have ended on that exact commit;
3. records each check with its result and address;
4. goes on when all passed, and sends the task back to develop, with the end of
   the failed log, when one did not;
5. deletes the `ci/` branch when the task has merged or is cancelled.

**What is read:**

| | GitHub | GitLab |
|---|---|---|
| CI's own runs on the commit | workflow runs filtered by `head_sha`, then their jobs ([runs](https://docs.github.com/en/rest/actions/workflow-runs)) | pipelines filtered by `sha`, then their jobs ([pipelines](https://docs.gitlab.com/api/pipelines/)) |
| What other services reported | the commit's statuses ([statuses](https://docs.github.com/en/rest/commits/statuses)) | the commit's statuses; name the branch, since the default is the default branch ([commits](https://docs.gitlab.com/api/commits/)) |
| What starts them | a workflow that listens to a push of `ci/**` ([events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)) | every pushed branch, by default ([pipeline types](https://docs.gitlab.com/ci/pipelines/pipeline_types/)) |

- **One gap on GitHub.** Checks made by other GitHub Apps are read through the
  Checks API, which a fine-grained token cannot call
  ([personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)).
  Actions' own runs and commit statuses do not need it. A project that needs
  the rest gives a classic token, which reaches more, or waits for a GitHub App.
- **Silence is not a pass.** The project names the checks it requires. One that
  never appears is waited for until the time limit, then a person is told. A
  skipped one does not count as passed, although GitHub reports a skipped job
  as "Success" ([status checks](https://docs.github.com/en/pull-requests/reference/status-checks)).
- **It is the commit that merges.** The branch is brought up to date before its
  tests and again at the merge (ADR-0026). When that moves it, the checks are
  read again for the new commit, as the tests are run again.

**Why after the review.** Pushing a branch runs its code on the company's
runners, and an agent wrote that code. It may even have changed the pipeline's
own file: GitHub runs the workflow as it is on the pushed branch, merged or not
([events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)),
and says that anybody who can write to a repository can read all its secrets
([secure use](https://docs.github.com/en/actions/reference/security/secure-use)).
So the branch is reviewed first, and one that changes the CI files waits for a
person before it is pushed. The cost is that a CI failure comes later, and the
task is then reviewed again.

**What it counts for.** The ledger says who established each fact. Foreman did
not run these checks, and saw no command. So the proposal adds a level,
`ci_said`: CI's word, stronger than an agent's and weaker than what the engine
ran. A merge step may then require `ci_passed`. It never takes the place of
`tests_passed`, which every merge requires from the engine's own run. The
results of release and deployment pipelines have the same level.

**No pull request is opened.** The direction calls this the pull-request
integration, but reading checks does not need one, and Foreman makes the merge
itself. A project whose CI runs only for pull requests adds `ci/**` to its
triggers. Foreman's own CI already has it.

## 9. What Foreman will not do

- Build, package, upload or deploy anything itself, or hold a target's secrets.
- Write a project's pipeline files, except in a task somebody asks for.
- Answer an approval at the forge, or go around one.
- Go back to an earlier version by itself.
- Make GitHub's or GitLab's own "release" page. The project's pipeline can.
- Support other CI systems at first. The connection has one small set of calls
  (start, read, cancel, read a log), so another can be added behind it.

## 10. The build tasks, in order

Each is one task. "After" names the tasks it needs. Tasks 1 to 6 read only,
apart from pushing a branch, so the connection is proven before Foreman starts
anything with it.

| | Task | What a person can do then | After |
|---|---|---|---|
| 0 | The ADR from the owner's answers, and the drawings of the sprint's tab, the release and the target in the design reference | Correct the pages before they are built | the answers |
| | **Checks on a task's branch** | | |
| 1 | The connection to a forge: its settings at the terminal, the token by reference, and `foreman ci test` | Point a project at its GitHub or GitLab, and be told what the token can and cannot do | 0 |
| 2 | Read GitHub: runs, jobs, statuses and a log for a commit | See a commit's checks with `foreman ci show <commit>` | 1 |
| 3 | Read GitLab: the same | The same on GitLab | 1 |
| 4 | The step `_builtin:ci_checks`: the push as `ci/<key>`, the wait, the facts at `ci_said`, a person asked when CI files changed | Have a task wait for its CI, and see the result on its timeline | 2 or 3 |
| 5 | A failed check goes back to develop with its log, and a merge may require `ci_passed` | Trust that nothing merges with a red check | 4 |
| 6 | The checks on the task's Checks tab | Read them in the browser, with a link to each | 0, 4 |
| | **Releases** | | |
| 7 | The release record: proposed number, contents, approval, tag; `foreman release propose`, `approve`, `list`, `show` | Cut a version by hand, and see what is in it and who approved it | 0 |
| 8 | Start, follow and cancel a pipeline on GitHub, never twice | Start the release pipeline from Foreman and watch it | 2, 7 |
| 9 | The same on GitLab | The same on GitLab | 3, 8 |
| 10 | What was made: the forge's artifacts and `foreman-release.json` | See which image or model a version is, and what it came from | 8 |
| 11 | The sprint's steps: the release gate, the cut, the build; the workflow `sprint_released` | Have a sprint end with a version, by approving it | 8 |
| 12 | A failed release pipeline makes a fix task | Leave a broken build to the sprint | 11 |
| | **Deployment** | | |
| 13 | A resource can be a deployment target, with its three fields | Record staging and production, and who approves each | 0 |
| 14 | `foreman release deploy`: the approval, the hold on the target, the pipeline, the result; a person's choices when it fails | Deploy a version, or go back to an earlier one | 8, 13 |
| 15 | The deploy step in a sprint's workflow | Have a sprint reach staging by itself | 11, 14 |
| | **Seeing it** | | |
| 16 | The sprint's tab "Checks and releases": the release, its stages, artifacts and environments | Follow a release in the browser, and approve it there | 10, 15 |
| 17 | The pages of a release and of a target | See what runs where, and since when | 14, 16 |
| 18 | The guide, with a pipeline file for each forge to copy, and one real release of Foreman itself | Set up a project without help | 15 |

**Later, not planned here:** webhooks, so that a result arrives at once; a
GitHub App in place of a token; opening pull requests; noticing deployments
made outside Foreman.

## 11. Questions for the owner

Each has a proposed answer. "As proposed" to all of them is enough to start.

1. **What is built first: checks on a task's branch, or releases?**
   *Proposed: checks.* They need the same connection, and a mistake there
   deploys nothing.
2. **Is a version cut only at the end of a sprint, or also at any time?**
   *Proposed: both.* A sprint's workflow offers it, and an owner can cut one by
   hand from a commit whose tests passed. An urgent fix should not wait for a
   sprint to end.
3. **Who approves a version?** *Proposed: an owner or an administrator, with
   `release_approval = human` by default.* It carries the work of several
   people, and approving another person's merge is already an owner's.
4. **Is approving a version enough to deploy it?** *Proposed: no, each target
   has its own approval, `human` unless set to `auto`.* A project can then let
   staging go by itself and keep production for a person.
5. **How are versions numbered?** *Proposed: `v1.4.0`, the next number
   suggested by Foreman from what was merged, and changed freely by who
   approves.* It is the common form, and it costs the approver nothing.
6. **May a number be used again after a failed build?** *Proposed: no.* A tag
   that moves means two different things under one name. The cost is a gap in
   the numbers.
7. **Does a failed deployment make a fix task by itself?** *Proposed: no, a
   person chooses.* Many such failures are not in the code, and the target may
   be half changed.
8. **When is a task's branch pushed for its checks: after the review, or before
   it?** *Proposed: after, and a change to the CI files waits for a person.*
   The code runs on the company's runners, near its secrets. Before the review
   would find a CI failure sooner.
9. **Does Foreman open a pull request for each task?** *Proposed: no.* Reading
   checks does not need one, and it would put a second place to approve beside
   Foreman's. If colleagues want to read changes on the forge, it becomes a
   task of its own.
10. **Is CI's word a level of its own in the ledger (`ci_said`)?** *Proposed:
    yes.* Calling it `engine_ran` would say that Foreman ran something it did
    not. This amends ADR-0053.
11. **May a pipeline be asked to write `foreman-release.json`?** *Proposed:
    yes, and it stays optional.* Without it Foreman cannot say which image or
    model a version is, or what data a model came from.
12. **Which forge comes first, and which GitLab is it?** *Proposed: GitHub,
    then GitLab at once.* This repository is on GitHub, so it can be tried
    here. For GitLab, the version decides whether inputs can be used (17.10 or
    later), and on GitLab.com the plan decides whether a project token exists.

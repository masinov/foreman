import React, { useEffect, useMemo, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { ApiError, errorSentence } from "../../api/client";
import { getProjectSettings, updateProjectSettings } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";
import { useNotice } from "../../ui/Toast";
import { Select } from "../../ui/Select";
import { UnitInput } from "../../ui/UnitInput";
import { PolicyRules } from "./PolicyRules";
import { PathGroups, ProjectLabels } from "./RoutingVocabulary";
import { Page } from "../../ui/Page";
import { ReadOnlyRow, SettingRow, SettingsColumns, SettingsSection } from "./SettingRow";
import { changedKeys, changesOf, sourceOf, toDraft } from "./settingsForm";
import { WorkingCopies } from "./WorkingCopies";
import { OWNERS_ONLY, useCanChangeProject } from "./useCanChangeProject";
import { DECIDERS, machineRows, NOTIFICATIONS } from "./settingsWords";

function Choice({ options, value, onChange, ...controlProps }) {
  return (
    <Select value={value} onChange={(event) => onChange(event.target.value)} {...controlProps}>
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.word}
        </option>
      ))}
    </Select>
  );
}

// The widths a field may have: of a number, of a model's or a branch's name, of a path or a command.
const SIZES = { number: "setting-row__input--narrow", name: "setting-row__input--name", wide: "setting-row__input--wide" };

function Text({ value, onChange, size = "number", code = false, unit = null, ...controlProps }) {
  const props = {
    className: [SIZES[size], code ? "field__input--code" : ""].filter(Boolean).join(" "),
    value,
    onChange: (event) => onChange(event.target.value),
    ...controlProps,
  };
  if (unit) return <UnitInput unit={unit} {...props} />;
  return <input type="text" {...props} className={`field__input ${props.className}`} />;
}

// Who lets Foreman start a request: a person accepting it first, or nobody.
const REQUESTS = [
  { value: "human", word: "A user accepts them" },
  { value: "auto", word: "Foreman may start them" },
];

const TASK_PICKING = [
  { value: "directed", word: "Never started" },
  { value: "autonomous", word: "Started by Foreman" },
];

// Foreman does more than finish it, and the choice says so.
const FINISHERS = [
  { value: "human", word: "A user" },
  { value: "auto", word: "Foreman, which starts the next" },
];

const AT_THE_END = [
  { value: "on", word: "When a sprint finishes" },
  { value: "off", word: "Never" },
];

const READING_CI = [
  { value: "on", word: "Read, and a failure is told" },
  { value: "off", word: "Not read" },
];

const AT_BOTH_ENDS = [
  { value: "on", word: "When a sprint starts and finishes" },
  { value: "off", word: "Never" },
];

function MachineValue({ value, empty, code }) {
  return value ? code ? <Mono>{value}</Mono> : value : <span className="quiet">{empty}</span>;
}

/**
 * The form. `initial` is what was read; the draft is what is typed. Save sends
 * only the settings that changed; a refusal from the API is shown beside the
 * setting it names, and what could not be tied to one shows beside Save.
 *
 * `readOnly` is for a member of the project, who reads its settings and
 * changes none (ADR-0050): every control is off and there is no Save.
 */
function GeneralForm({ projectId, settings, onSaved, onDirtyChange, readOnly = false }) {
  const client = useApiClient();
  // The page reads its data again whenever the project changes (app/useLiveData).
  // The draft starts over only when the values read are different, never
  // because the same values arrived again, so typing is not wiped.
  const read = JSON.stringify(toDraft(sourceOf(settings)));
  const initial = useMemo(() => JSON.parse(read), [read]);
  const [draft, setDraft] = useState(initial);
  const [baseline, setBaseline] = useState(initial);
  const [dirtyKeys, setDirtyKeys] = useState(() => new Set());
  const [conflicts, setConflicts] = useState(() => new Set());
  const [errors, setErrors] = useState({});
  const [notice, setNotice] = useNotice();
  const [saving, setSaving] = useState(false);

  // Merge background refreshes per field: untouched fields always pick up
  // fresh server values so Save never overwrites edits made elsewhere; fields
  // edited in both places are flagged before saving.
  const [shown, setShown] = useState(read);
  const [shownProject, setShownProject] = useState(projectId);
  const [justSaved, setJustSaved] = useState(false);
  const dirty = changedKeys(initial, draft).length > 0;

  useEffect(() => {
    onDirtyChange?.(dirty);
    return () => onDirtyChange?.(false);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  if (shownProject !== projectId || (shown !== read && (dirtyKeys.size === 0 || justSaved))) {
    setShownProject(projectId);
    setShown(read);
    setJustSaved(false);
    setBaseline(initial);
    setDraft(initial);
    setDirtyKeys(new Set());
    setConflicts(new Set());
    setErrors({});
  } else if (shown !== read) {
    const nextDraft = { ...draft };
    const nextConflicts = new Set(conflicts);
    for (const key of Object.keys(initial)) {
      if (!dirtyKeys.has(key)) {
        nextDraft[key] = initial[key];
      } else if (
        JSON.stringify(initial[key]) !== JSON.stringify(baseline[key]) &&
        JSON.stringify(initial[key]) !== JSON.stringify(draft[key])
      ) {
        nextConflicts.add(key);
      }
    }
    setShown(read);
    setBaseline(initial);
    setDraft(nextDraft);
    setConflicts(nextConflicts);
  }

  function set(key, value) {
    setDraft((all) => ({ ...all, [key]: value }));
    setDirtyKeys((prev) => {
      const next = new Set(prev);
      if (JSON.stringify(value) === JSON.stringify(initial[key])) next.delete(key);
      else next.add(key);
      return next;
    });
    setConflicts((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
    setErrors(({ [key]: _cleared, ...rest }) => rest);
    setNotice(null);
  }

  function discard() {
    setShown(read);
    setBaseline(initial);
    setDraft(initial);
    setDirtyKeys(new Set());
    setConflicts(new Set());
    setErrors({});
    setNotice(null);
  }

  async function save(event) {
    event.preventDefault();
    if (readOnly) return;
    if (conflicts.size > 0) {
      const names = [...conflicts].join(", ");
      setConflicts(new Set());
      setNotice({
        error: true,
        text: `Changed elsewhere while you were editing (${names}). Review and click Save changes again to overwrite, or Discard.`,
      });
      return;
    }
    // Do not submit hidden `triage` edits if task_selection_mode was switched back to directed.
    const effectiveDraft =
      draft.task_selection_mode === "autonomous" ? draft : { ...draft, triage: initial.triage };
    const result = changesOf(initial, effectiveDraft);
    if (result.errors) {
      setErrors(result.errors);
      setNotice({ error: true, text: "Some values need another look." });
      return;
    }
    setSaving(true);
    setErrors({});
    setNotice(null);
    try {
      await updateProjectSettings(client, projectId, { settings: result.settings, project: result.project });
      setJustSaved(true);
      setDirtyKeys(new Set());
      setConflicts(new Set());
      setNotice({ error: false, text: "Saved." });
      onSaved();
    } catch (error) {
      if (error instanceof ApiError && error.field && error.field in draft) {
        setErrors({ [error.field]: error.message });
        setNotice({ error: true, text: "Nothing was saved." });
      } else {
        setNotice({ error: true, text: errorSentence(error) });
      }
    } finally {
      setSaving(false);
    }
  }

  const effective = settings.effective;
  const repository = useResource(["workspace"], getWorkspace).data?.projects.find((project) => project.id === projectId)?.repo_path;
  const host = [
    repository ? (
      <ReadOnlyRow key="repository" label="Repository">
        <Mono>{repository}</Mono>
      </ReadOnlyRow>
    ) : null,
    ...machineRows(settings.host_level_settings, effective).map((entry) => (
      <ReadOnlyRow key={entry.key} label={entry.label}>
        <MachineValue value={entry.value} empty={entry.empty} code={entry.code} />
      </ReadOnlyRow>
    )),
  ].filter(Boolean);
  const half = Math.ceil(host.length / 2);

  function row({ key, label, hint, spoken, render }) {
    return (
      <SettingRow key={key} label={label} hint={hint} spoken={spoken} error={errors[key]}>
        {(controlProps) => render(controlProps)}
      </SettingRow>
    );
  }

  function choiceRow(key, label, options, hint) {
    return row({
      key,
      label,
      hint,
      render: (controlProps) => <Choice options={options} value={draft[key]} onChange={(value) => set(key, value)} {...controlProps} />,
    });
  }

  /** `empty` is what an empty field means: its placeholder, and said with its unit to who does not see them. */
  function textRow(key, label, { hint, empty = "", unit = null, ...extra } = {}) {
    return row({
      key,
      label,
      hint,
      spoken: [unit ? `In ${unit}.` : "", empty ? `Empty: ${empty.charAt(0).toLowerCase()}${empty.slice(1)}.` : ""].filter(Boolean).join(" "),
      render: (controlProps) => (
        <Text value={draft[key]} onChange={(value) => set(key, value)} unit={unit} placeholder={empty || undefined} {...extra} {...controlProps} />
      ),
    });
  }

  return (
    <Page className="settings">
      {readOnly ? <p className="notice">{OWNERS_ONLY}</p> : null}
      <form className="page-stack" onSubmit={save} onReset={(event) => { event.preventDefault(); discard(); }} noValidate>
        <fieldset className="page-stack settings__fields" disabled={readOnly}>
          <SettingsColumns>
            <>
              <SettingsSection id="settings-approvals" title="Approvals">
                {choiceRow("plan_approval", "Plans", DECIDERS)}
                {choiceRow("merge_approval", "Merges", DECIDERS)}
                {choiceRow("sprint_completion", "Finishing a sprint", FINISHERS)}
                {choiceRow("task_selection_mode", "Unplanned backlog work", TASK_PICKING)}
                {draft.task_selection_mode === "autonomous" ? (
                  <>
                    {textRow("max_autonomous_tasks", "Unplanned tasks per sprint", { inputMode: "numeric" })}
                    {choiceRow("triage", "Requests from agents and other systems", REQUESTS)}
                  </>
                ) : null}
                <SettingRow label="Exceptions" error={errors.policy_rules} group>
                  {(controlProps) => (
                    <PolicyRules
                      rules={draft.policy_rules}
                      onChange={(rules) => set("policy_rules", rules)}
                      describedBy={controlProps["aria-describedby"]}
                    />
                  )}
                </SettingRow>
              </SettingsSection>

              <SettingsSection id="settings-limits" title="Limits">
                {textRow("cost_limit_per_task_usd", "Spend per task", { unit: "USD", empty: "No limit", inputMode: "decimal" })}
                {textRow("cost_limit_per_sprint_usd", "Spend per sprint", { unit: "USD", empty: "No limit", inputMode: "decimal" })}
                {textRow("time_limit_per_task_ms", "Time per task", { unit: "minutes", empty: "No limit", inputMode: "decimal" })}
                {textRow("max_step_visits", "Attempts at one step", { inputMode: "numeric" })}
                {textRow("review_diff_max_chars", "Cut a reviewed change after", { unit: "characters", inputMode: "numeric" })}
              </SettingsSection>

              <SettingsSection id="settings-models" title="Models">
                {textRow("default_model", "Agents", { empty: "The runner's default", size: "name" })}
                {textRow("meta_agent_model", "Manager", { empty: "The runner's default", size: "name" })}
              </SettingsSection>

              <SettingsSection id="settings-routing" title="Labels and path groups">
                <SettingRow label="Labels" error={errors.labels} group>
                  {(controlProps) => (
                    <ProjectLabels
                      labels={draft.labels}
                      onChange={(value) => set("labels", value)}
                      describedBy={controlProps["aria-describedby"]}
                    />
                  )}
                </SettingRow>
                <SettingRow label="Path groups" error={errors.path_groups} group>
                  {(controlProps) => (
                    <PathGroups
                      groups={draft.path_groups}
                      onChange={(value) => set("path_groups", value)}
                      describedBy={controlProps["aria-describedby"]}
                    />
                  )}
                </SettingRow>
              </SettingsSection>
            </>
            <>
              <SettingsSection id="settings-parallel" title="Parallel work">
                {textRow("parallel_tasks", "Tasks at once", {
                  unit: effective.max_parallel_tasks ? `at most ${effective.max_parallel_tasks}` : null,
                  inputMode: "numeric",
                })}
                {textRow("max_live_worktrees", "Unfinished working copies", { empty: "No limit", inputMode: "numeric" })}
              </SettingsSection>

              <SettingsSection
                id="settings-notify"
                title="Notifications"
                actions={<Link className="band-link" href={paths.workspaceSettings()}>Channels</Link>}
              >
                {choiceRow("notification", "Tell me", NOTIFICATIONS)}
              </SettingsSection>

              <SettingsSection id="settings-history" title="History">
                {textRow("event_retention_days", "Delete events after", { unit: "days", empty: "Never", inputMode: "numeric" })}
                {textRow("run_retention_days", "Delete runs after", { unit: "days", empty: "Never", inputMode: "numeric" })}
                {textRow("prompt_retention_days", "Delete prompts after", { unit: "days", empty: "Never", inputMode: "numeric" })}
              </SettingsSection>

              <SettingsSection id="settings-repository" title="Repository">
                {textRow("default_branch", "Merges land on", { size: "name", code: true })}
                {choiceRow("read_ci", "CI of that branch", READING_CI, settings.ci?.words)}
                {textRow("spec_path", "Specification file", { empty: "None", size: "wide", code: true })}
                {textRow("adr_dir", "Number the ADRs in", {
                  hint: "Renames its new-<slug>.md files and rewrites the index in its README.md",
                  empty: "No folder",
                  size: "wide",
                  code: true,
                })}
                {choiceRow("write_checkpoint_notes", "Commit a note to docs/checkpoints", AT_THE_END)}
                {choiceRow("generate_changelog", "Write CHANGELOG.md", AT_THE_END, "Removes the files in changes/ that it takes in")}
                {choiceRow(
                  "generate_copies",
                  "Write status and sprint copies",
                  AT_BOTH_ENDS,
                  "Overwrites docs/STATUS.md, docs/sprints/current.md and docs/sprints/backlog.md",
                )}
              </SettingsSection>
            </>
          </SettingsColumns>

          <SettingsSection
            id="settings-tests"
            title="Tests"
            columns={[
              <React.Fragment key="commands">
                {textRow("test_command", "Command", { hint: "Write its JUnit XML reports to $FOREMAN_TEST_REPORT_DIR", size: "wide", code: true })}
                {textRow("chosen_tests_command", "Command for chosen tests", {
                  hint: "{tests} stands for the test files; write its reports there too",
                  size: "wide",
                  code: true,
                  empty: "None: a plan's checks are not run first",
                })}
              </React.Fragment>,
              textRow("test_timeout_seconds", "Time limit", { unit: "minutes", empty: "No limit", inputMode: "decimal" }),
            ]}
          />
        </fieldset>

        {readOnly ? null : (
          <div className="settings__actions">
            <Button type="submit" variant="ordinary" disabled={!dirty || saving}>
              {saving ? "Saving…" : "Save changes"}
            </Button>
            <Button type="reset" variant="ghost" disabled={!dirty || saving}>
              Discard
            </Button>
            {notice ? (
              <span className="notice notice--error" role="alert">
                {notice.text}
              </span>
            ) : null}
          </div>
        )}
      </form>

      <WorkingCopies projectId={projectId} />

      <SettingsSection
        id="settings-machine"
        title="This machine"
        actions={readOnly ? null : <Mono>foreman config {projectId} --set key=value</Mono>}
        columns={[host.slice(0, half), host.slice(half)]}
      />
    </Page>
  );
}

/** /dashboard/projects/{id}/settings: the General tab. */
export function GeneralTab({ projectId, onDirtyChange }) {
  const settings = useResource(["project-settings", projectId], (client, options) =>
    getProjectSettings(client, projectId, options),
  );
  const canChange = useCanChangeProject(projectId);
  if (settings.error && !settings.data) {
    return (
      <p className="notice notice--error" role="alert">
        {settings.error}
      </p>
    );
  }
  if (!settings.data) return <p className="notice">Loading settings…</p>;
  return <GeneralForm projectId={projectId} settings={settings.data} onSaved={settings.reload} onDirtyChange={onDirtyChange} readOnly={!canChange} />;
}

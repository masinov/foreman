import React, { useEffect, useMemo, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { ApiError, errorSentence } from "../../api/client";
import { getProjectSettings, updateProjectSettings } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";
import { useNotice } from "../../ui/Toast";
import { Select } from "../../ui/Select";
import { UnitInput } from "../../ui/UnitInput";
import { PolicyRules } from "./PolicyRules";
import { PathGroups, ProjectLabels } from "./RoutingVocabulary";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { ReadOnlyRow, SettingRow, SettingsSection } from "./SettingRow";
import { changedKeys, changesOf, sourceOf, toDraft } from "./settingsForm";
import { WorkingCopies } from "./WorkingCopies";
import { OWNERS_ONLY, useCanChangeProject } from "./useCanChangeProject";
import { DECIDERS, machineRows, NOTE_CHOICES, NOTIFICATIONS, ON_OFF_CHOICES } from "./settingsWords";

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
  { value: "directed", word: "Off" },
  { value: "autonomous", word: "On" },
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
  const machine = machineRows(settings.host_level_settings, effective);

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
  function textRow(key, label, hint, { empty = "", unit = null, ...extra } = {}) {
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
          <SettingsSection
            id="settings-who"
            title="Who decides"
            note="Whether Foreman goes on by itself or waits for a user."
          >
            {choiceRow("plan_approval", "Approve plans", DECIDERS, "A plan the manager proposes")}
            {choiceRow("merge_approval", "Approve merges", DECIDERS, "After tests and review")}
            {choiceRow("sprint_completion", "Finish sprints", DECIDERS, draft.sprint_completion === "auto"
              ? "When no task is left. Foreman then starts the next sprint"
              : "When no task is left. The next sprint then waits until a user starts it")}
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

          <SettingsSection id="settings-pick" title="Task picking" note="Whether Foreman takes work you did not plan.">
            {choiceRow(
              "task_selection_mode",
              "Foreman starts backlog work",
              TASK_PICKING,
              draft.task_selection_mode === "autonomous"
                ? "After what you planned, it takes the next task from the backlog"
                : "It runs only what is planned into the active sprint",
            )}
            {draft.task_selection_mode === "autonomous" ? (
              <>
                {textRow("max_autonomous_tasks", "At most, per sprint", "Backlog tasks it may start on its own")}
                {choiceRow("triage", "Requests from agents and other systems", REQUESTS, "Before Foreman may start one")}
              </>
            ) : null}
          </SettingsSection>

          <SettingsSection id="settings-limits" title="Limits" note="A task that reaches one stops and appears in Needs you.">
            {textRow("cost_limit_per_task_usd", "Spend per task", null, { unit: "USD", empty: "No limit", inputMode: "decimal" })}
            {textRow("cost_limit_per_sprint_usd", "Spend per sprint", null, { unit: "USD", empty: "No limit", inputMode: "decimal" })}
            {textRow("time_limit_per_task_ms", "Time per task", null, { unit: "minutes", empty: "No limit", inputMode: "decimal" })}
            {textRow("max_step_visits", "Attempts at one step", "Then the task is parked", { inputMode: "numeric" })}
            {textRow("max_live_worktrees", "Tasks in progress at once", "Each has its own working copy", { empty: "No limit", inputMode: "numeric" })}
          </SettingsSection>

          <SettingsSection id="settings-models" title="Models" note="A role can name its own.">
            {textRow("default_model", "Default model", null, { empty: "The runner's default", size: "name" })}
            {textRow("meta_agent_model", "Manager model", null, { empty: "The runner's default", size: "name" })}
          </SettingsSection>

          <SettingsSection id="settings-tests" title="Tests" note="Run in the task's working copy at the test step.">
            {textRow(
              "test_command",
              "Test command",
              "JUnit XML reports it writes to $FOREMAN_TEST_REPORT_DIR say how many tests ran",
              { size: "wide", code: true },
            )}
            {textRow(
              "chosen_tests_command",
              "Command for chosen tests",
              "Shows that a planner's checks fail before the work. {tests} stands for the test files, and it writes reports too",
              { size: "wide", code: true, empty: "Not set: the checks are not run first" },
            )}
            {textRow("test_timeout_seconds", "Give up after", null, { unit: "minutes", empty: "Never", inputMode: "decimal" })}
          </SettingsSection>

          <SettingsSection id="settings-notify" title="Notifications and history" note="When Foreman tells you, and how long it keeps its records.">
            {choiceRow("notification", "Tell me", NOTIFICATIONS, "Channels are set up in workspace settings")}
            {textRow("event_retention_days", "Keep events", null, { unit: "days", empty: "Forever", inputMode: "numeric" })}
            {textRow("run_retention_days", "Keep runs", null, { unit: "days", empty: "Forever", inputMode: "numeric" })}
            {textRow("prompt_retention_days", "Keep prompts", null, { unit: "days", empty: "Forever", inputMode: "numeric" })}
          </SettingsSection>

          <SettingsSection
            id="settings-routing"
            title="Labels and path groups"
            note="Used by workflow routes (such as Task has label or Changed files in)."
          >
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

          <SettingsSection
            id="settings-advanced"
            title="Advanced"
            note="Rarely changed. Each has a default that suits most projects."
          >
            {textRow("default_branch", "Merges land on", "The branch finished tasks are merged into", { size: "name", code: true })}
            {textRow("spec_path", "Specification", "A file in the repository that agents are pointed to", { empty: "None", size: "wide", code: true })}
            {textRow("review_diff_max_chars", "Reviewer reads at most", "A longer change is cut, and the reviewer is told", { unit: "characters", size: "name", inputMode: "numeric" })}
            {choiceRow(
              "write_checkpoint_notes",
              "Checkpoint note",
              NOTE_CHOICES,
              "When a sprint is finished, a note of its tasks is committed to docs/checkpoints/ before the sprint is tagged",
            )}
            {textRow("adr_dir", "Decisions folder", "ADRs written as new-<slug>.md in this folder are numbered when a task merges, and its README.md index is generated", { empty: "None", size: "wide", code: true })}
            {choiceRow(
              "generate_changelog",
              "Changelog",
              ON_OFF_CHOICES,
              "When a sprint is finished, CHANGELOG.md gets a section built from the files in changes/, which are removed, in the same commit",
            )}
            {choiceRow(
              "generate_copies",
              "Status and sprint copies",
              ON_OFF_CHOICES,
              "Foreman writes docs/STATUS.md and docs/sprints/current.md from its database when a sprint starts and when it finishes, with the finished sprint's copy in docs/sprints/archive/ and a copy of the backlog in docs/sprints/backlog.md",
            )}
          </SettingsSection>
        </fieldset>

        {readOnly ? null : (
          <Section beside>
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
          </Section>
        )}
      </form>

      <WorkingCopies projectId={projectId} />

      <SettingsSection
        id="settings-machine"
        title="This machine"
        note={
          readOnly ? (
            "What Foreman uses on the machine it runs on."
          ) : (
            <>
              Changed on the machine Foreman runs on, with <Mono>foreman config {projectId} --set key=value</Mono>
            </>
          )
        }
      >
        {machine.map((entry) => (
          <ReadOnlyRow key={entry.key} label={entry.label}>
            <MachineValue value={entry.value} empty={entry.empty} code={entry.code} />
          </ReadOnlyRow>
        ))}
      </SettingsSection>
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

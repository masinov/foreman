# Harden definition editors and add Codex backend support in RoleEditor

- Guard unsaved edits in `DefinitionDialog` when closing via `Cancel`/`Escape`/backdrop or toggling between form and TOML text, and catch name collisions for new definitions before submitting (`frontend/src/pages/settings/DefinitionDialog.jsx`).
- Add a `"Runs on"` backend selector (`claude_code`, `codex`) across `RoleEditor` and `definition_forms.py`, handle backends without per-tool checklists cleanly in `RoleEditor`, and clear stale Claude-only disallowed tool entries when switching backends (`foreman/services/definition_forms.py`, `frontend/src/pages/settings/RoleEditor.jsx`, `frontend/src/pages/settings/RolesTab.jsx`).
- Keep `"the task is done"` selectable on non-last workflow steps and clear stale gate policy when switching a step away from `A user` (`frontend/src/pages/settings/WorkflowEditor.jsx`, `frontend/src/pages/settings/WorkflowTab.jsx`).

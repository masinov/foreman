`foreman config --set workflow_id=...` sets the project's workflow

- `foreman config <project> --set` with `workflow_id`, `default_branch`, `spec_path` or `autonomy_level` now changes the project itself. Before, it stored a setting of that name, which was shown and never used, so the MANUAL's way of turning on `development_planned` left the project on its old workflow.
- The workflow is checked as the dashboard checks it: one that does not exist, or whose routes name a label the project does not name, is refused.
- A project field stored as a setting by the old command is dropped by the project's next change.

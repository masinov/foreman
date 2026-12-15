# An agy developer's edits are allowed outright, and recorded as file changes

- A role that may edit now has agy's writes allowed for the run: left to agy's
  default, a write was refused in headless mode and the developer's turn ended
  without its answer.
- agy's `edit_file` and `read_file` steps are recorded as an edit and a read.
- The agy ADR no longer says an agy step writes only inside its working copy:
  agy wrote outside it even with that setting off, as a Claude Code developer
  can.

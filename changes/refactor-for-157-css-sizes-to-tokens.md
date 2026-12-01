# FOR-157: Move hardcoded CSS sizes into tokens.css

- Moved all remaining hardcoded sizes from `activity.css`, `sprint.css`, `task.css`, and `ui.css` into named custom properties in `tokens.css`.
- Defined `--board-scrollbar: 0px` default in `tokens.css` so `.board-frame--cut-left::before` / `.board-frame--cut-right::after` avoid an inline `0px` fallback.
- Emptied `KNOWN_OFFENCES` in `frontend/src/styles/rules.test.js` and enforced zero exceptions with matching layouts verified via screenshots at `1440` and `390`.

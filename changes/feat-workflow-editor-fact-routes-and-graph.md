# Editable fact-routed workflows and clearer workflow graph

- Workflows with conditional `when` routes (such as Planned Development) are now fully editable in the Settings → Workflow step editor: add/remove/reorder steps, edit step names and roles, edit/add/reorder/remove conditional fact rules (`If` / `And` / `Go to`) and default `Otherwise` destinations, and save directly from the form while preserving `carry_output`, `freeze`, and `max_visits`.
- Workflow graph labels now use concise, readable fact phrasing (`no criteria`, `label: unclear & not planned`, `frozen file changed`) with full hover tooltips and wider text room so labels do not clip.
- Replaced status-colliding gold/blue graph accents with a neutral selected node, solid neutral next-step rail, solid green skip-ahead lines, and dashed quiet send-back lines, with an inline legend explaining each line kind.

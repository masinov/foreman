# Scroll the `Rests on` document viewer to the linked section by default

- Opening a `Rests on` link with a heading (`path · heading`) now locates the referenced Markdown section in the document viewer, frames it quietly, and scrolls directly to it while keeping the rest of the document scrollable above and below (`frontend/src/pages/task/RestsOn.jsx`, `frontend/src/pages/task/documentSection.js`, `frontend/src/styles/task.css`).

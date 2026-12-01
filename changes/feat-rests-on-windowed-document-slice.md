# Window oversized `Rests on` documents around the linked section

- `TaskReads.get_document` now centers its `200,000`-character slice around the referenced Markdown section (`window_start`) whenever that section would otherwise be cut off, snapping the window start to a non-fenced line boundary so headings still match cleanly (`foreman/domain/document_section.py`, `foreman/services/task_models.py`, `foreman/services/task_reads.py`).
- `DocumentDialog` in `frontend/src/pages/task/RestsOn.jsx` displays the character window range when `window_start > 0`.

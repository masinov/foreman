# Dashboard visual spot-check layout fixes

- Keep the 7-character commit SHA in Task Activity `Brought in` on one line without wrapping vertically across desktop and mobile.
- Let Task Checks `Check` and `Result` columns relax their fixed desktop widths at phone width so `Detail` no longer crushes mid-word.
- Preserve horizontal scrolling on the Workflow Settings step table at phone width instead of clipping `Otherwise` at the edge.
- Adjust phone-width `.activity-table` column widths via tokens so `Review attempt 2` and `"Approved by setting"` fit cleanly without awkward truncation.
- Hide secondary columns on Backlog and Sprint task tables at phone width so task titles wrap cleanly without right-edge clipping.
- Place `Working copies` and read-only `This machine` outside the General settings `<form>` so `Save changes` and `Discard` sit directly beneath the editable settings.

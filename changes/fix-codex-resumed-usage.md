# Count Codex tokens once across resumed runs

- Each run now reports the tokens used in its own turn, including model calls after tools run.
- Earlier usage replayed during resume no longer inflates the new run. Historical records are unchanged.

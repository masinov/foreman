A review's cited command matches when it ran under `timeout` or `env`

- A command run as `timeout 600 npx vitest run …`, `env -u X pytest …`, `CI=1 pytest …`, `time`, `nice` or `nohup` now counts as the command a review cites without the wrapper, and the other way round. A reviewer was refused in sprint 70 for citing its tests without the `timeout 600` it ran them under.
